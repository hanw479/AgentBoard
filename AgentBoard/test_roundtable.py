"""Offline multi-member conversations with real storage and a scripted model."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
import json
import sqlite3
import unittest

from board import Board, encode
import room_turns
from server import Workspace


class RoundtableTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.members = ["Alpha", "Beta", "C", "D", "E", "F"]
        self.profiles = Path(tmp.name) / "profiles.json"
        team = {k: dict(name=name, task_tools=[]) for k, name in zip(self.members, "甲乙丙丁戊己")}
        team["off"] = dict(name="停用", task_tools=[], enabled=False)
        self.profiles.write_text(encode(team), encoding="utf8")
        self.ws = Workspace(Path(tmp.name) / "test.db", self.profiles)
        self.calls = []
        self.done, self.next = set(), {}
        self.wait = 0
        self.started, self.release = Event(), Event()

        def model(board):
            def decide(messages, tools):
                self.calls.append((board.me, json.loads(messages[1]["content"]), tools))
                n = len(self.calls)
                if n == self.wait:
                    self.started.set()
                    self.release.wait(5)
                args = dict(text=f"回答{n}", done=n in self.done)
                if n in self.next:
                    args["next_speaker"] = self.next[n]
                return dict(name="speak", arguments=args)
            return decide

        stub = patch("discussion.model_for", model)
        stub.start()
        self.addCleanup(stub.stop)
        self.addCleanup(self.finish)

    def finish(self):
        self.release.set()
        worker = self.ws.room.worker
        if worker:
            worker.join(6)
            self.assertFalse(worker.is_alive())
        return self.ws.state("Alpha", 0, "room")

    def test_six_speakers_context_and_round_limits(self):
        Board(self.ws.db, "F", self.profiles).remember("交流", "不应传给群聊", "私聊")
        topic = self.ws.room.change("send", text="@戊 来聊聊", members=self.members, rounds=2)["topic"]
        state = self.finish()
        self.assertTrue(state["multi"])
        room = state["room"]
        self.assertEqual((room["members"], room["mode"], room["budget"]), (self.members, "round", 12))
        self.assertEqual([k for k, _, _ in self.calls], (self.members[4:] + self.members[:4]) * 2)
        self.assertEqual((room["count"], room["reason"]), (12, "已达发言上限"))
        self.assertNotIn("不应传给群聊", encode(self.calls))
        for i, (k, payload, tools) in enumerate(self.calls):
            self.assertEqual(payload["speaker"], k)
            self.assertEqual(list(payload["members"]), self.members)
            self.assertEqual([t["name"] for t in tools], ["speak"])
            self.assertEqual([r["id"] for r in payload["history"]],
                             [r["id"] for r in state["items"][:i + 1]])
        self.ws.room.change("resume", topic, rounds=1)
        self.assertEqual(self.finish()["room"]["count"], 6)
        self.assertEqual(len(self.calls[-1][1]["history"]), 12)

    def test_invalid_creation_and_topic_changes_are_atomic(self):
        for members in ([], ["C"], self.members + ["G"], ["C", "D", "off"], ["C", "D", "C"],
                        ["C", "D", []], ["C", "unknown"], "CD", {"C": 1, "D": 1}):
            self.assertRaises(ValueError, self.ws.room.change, "auto", members=members)
        for mode in ("", "invalid", False, []):
            self.assertRaises(ValueError, self.ws.room.change, "auto", members=self.members, mode=mode)
        self.assertRaises(ValueError, self.ws.room.change, "auto", members=self.members, rounds=2**51)
        self.assertIsNone(self.ws.room.worker)
        topic = self.ws.room.change("auto", members=self.members[:3], budget=1)["topic"]
        self.assertEqual(topic, 1)
        self.finish()
        for options in (dict(members=["C", "D"]), dict(mode="free")):
            self.assertRaises(ValueError, self.ws.room.change, "resume", topic, **options)
        self.assertEqual(len(self.calls), 1)
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER ignore_roster BEFORE INSERT ON discussion_rosters
                         BEGIN SELECT RAISE(IGNORE); END""")
        self.assertRaises(sqlite3.IntegrityError, self.ws.room.change, "auto", members=self.members)
        self.assertEqual(self.finish()["room"]["id"], topic)

    def test_handoff_cannot_starve_a_member_or_end_on_repeat(self):
        self.next = {1: "D", 2: "Alpha", 3: ["C"], 4: "D", 5: "Beta", 6: "C"}
        self.done = set(range(2, 9))
        self.ws.room.change("auto", members=self.members[:4], mode="handoff", rounds=2)
        room = self.finish()["room"]
        speakers = [k for k, _, _ in self.calls]
        self.assertEqual(speakers[:4], ["Alpha", "D", "Beta", "C"])
        # Four consecutive positive replies include D twice and omit Alpha.
        self.assertEqual(speakers[4:], ["D", "Beta", "C", "Alpha"])
        self.assertEqual((room["ready_count"], room["reason"]), (4, "所有成员都已聊完"))
        props = self.calls[0][2][0]["parameters"]["properties"]
        self.assertIn("next_speaker", props)
        self.assertEqual(props["next_speaker"]["type"], "string")
        self.assertNotIn("enum", props["next_speaker"])
        self.assertEqual(self.calls[0][2][0]["parameters"]["required"], ["text", "done"])
        self.assertEqual(next(iter(props)), "text")
        self.assertTrue({"impression_of", "impression"} <= props.keys())
        self.assertEqual(self.calls[1][1]["candidates"], ["Beta", "C"])
        self.assertEqual(self.calls[2][1]["candidates"], ["C"])

    def test_unlimited_waits_for_every_member_beyond_default_budget(self):
        self.done = {7, 8, 9}
        self.ws.room.change("auto", members=self.members[:3], unlimited=True)
        room = self.finish()["room"]
        self.assertEqual((room["budget"], room["count"], room["ready_count"]), (0, 9, 3))
        self.assertEqual(room["reason"], "所有成员都已聊完")
        self.assertTrue(all(payload["remaining"] is None for _, payload, _ in self.calls))

    def test_renamed_members_keep_ids_and_duplicate_nicknames_require_an_id(self):
        members = ["C", "D", "Alpha"]
        topic = self.ws.room.change("auto", members=members, budget=1)["topic"]
        self.finish()
        for k in members[:2]:
            base = self.ws.state(k, 0, "card")["card"]
            self.ws.save_card(k, dict(base, name="同名"), base)
        with self.assertRaisesRegex(ValueError, "固定 ID"):
            self.ws.room.change("send", topic, "@同名 先说")
        self.ws.room.change("send", topic, "@D 先说", rounds=1)
        data = self.finish()
        self.assertEqual(data["room"]["members"], members)
        self.assertEqual([m["author"] for m in data["items"]], ["C", "我", "D", "Alpha", "C"])
        self.assertNotIn("@同名", encode(data["items"]))
        self.assertEqual(self.calls[-1][1]["members"]["D"], "同名")

    @patch.object(room_turns, "DEFAULT_PAIR", ("Alpha", "Beta"))
    def test_legacy_ready_does_not_supply_a_missing_vote(self):
        with self.ws.conn() as c:
            c.execute("""INSERT INTO discussions(title,status,speaker,budget,count,ready)
                         VALUES('旧话题','paused','Beta',8,1,1)""")
            c.execute("INSERT INTO discussion_lines(topic,author,body) VALUES(1,'Beta','上一次发言')")
        self.done = {1, 2}
        self.ws.room.change("resume", 1)
        self.assertEqual(self.finish()["room"]["reason"], "双方都已聊完")
        self.assertEqual([k for k, _, _ in self.calls], ["Beta", "Alpha"])

    def test_pause_and_restart_preserve_partial_agreement(self):
        self.wait = 3
        self.done = {1, 2, 3, 4}
        topic = self.ws.room.change("auto", members=self.members[:3], rounds=3)["topic"]
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        self.assertEqual(self.finish()["room"]["ready_count"], 2)
        # Simulate restart after the last committed line, before the third reply.
        with self.ws.conn() as c:
            c.execute("UPDATE discussions SET status='active' WHERE id=?", (topic,))
        self.ws = Workspace(self.ws.db, self.profiles)
        self.assertEqual(self.ws.state("C", topic, "room")["room"]["status"], "paused")
        self.assertIsNone(self.ws.room.worker)
        self.ws.room.change("resume", topic)
        data = self.finish()
        self.assertEqual([m["body"] for m in data["items"]], ["回答1", "回答2", "回答4"])
        self.assertEqual((data["room"]["ready_count"], data["room"]["status"]), (3, "ended"))

    def test_interruption_and_disagreement_reset_all_votes(self):
        self.wait = 3
        self.done = {1, 2, 3, 4, 6, 7, 8}
        topic = self.ws.room.change("auto", members=self.members[:3], rounds=4)["topic"]
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("send", topic, "@Beta 请补充")
        data = self.finish()
        self.assertEqual([m["author"] for m in data["items"]],
                         ["Alpha", "Beta", "我", "Beta", "C", "Alpha", "Beta", "C"])
        self.assertEqual(data["room"]["count"], 7)
        self.assertEqual(data["room"]["reason"], "所有成员都已聊完")
        self.assertNotIn("回答3", encode(data["items"]))

    def test_panel_and_debate_positions(self):
        members = self.members[:3]
        panel = self.ws.room.change("auto", members=members, mode="panel", rounds=1)["topic"]
        self.finish()
        for index, cue in enumerate(("议题", "证据", "共识")):
            self.assertIn(cue, self.calls[index][1]["request"])
        self.ws.room.change("send", text="@乙 先说", members=members, mode="debate", rounds=2)
        self.assertEqual(self.finish()["room"]["mode"], "debate")
        self.assertEqual(self.ws.state("C", panel, "room")["room"]["mode"], "panel")
        for speaker, payload, _ in self.calls[3:]:
            self.assertIn("反方" if speaker == "Beta" else "正方", payload["request"])

    def test_old_and_new_archive_validation(self):
        team = self.ws.config()
        topic = self.ws.room.change("auto", members=self.members[:3], rounds=1)["topic"]
        self.finish()
        with self.ws.conn() as c:
            room_turns.validate_archive(c, team)
            self.assertEqual(room_turns.members_for(c, topic), self.members[:3])
            self.assertRaises(ValueError, room_turns.members_for, c, topic + 1)
            c.execute("INSERT INTO discussion_pairs VALUES(?, 'Alpha','Beta')", (topic,))
            self.assertRaises(ValueError, room_turns.validate_archive, c, team)
            c.execute("DELETE FROM discussion_pairs")
            for raw in ("[]", "{", '["C","C"]', '["C","off","missing"]'):
                c.execute("UPDATE discussion_rosters SET members=? WHERE topic=?", (raw, topic))
                self.assertRaises(ValueError, room_turns.validate_archive, c, team)
            c.execute("UPDATE discussion_rosters SET members=? WHERE topic=?", (encode(self.members[1:]), topic))
            self.assertRaises(ValueError, room_turns.validate_archive, c, team)
        self.assertRaises(ValueError, self.ws.room.change, "resume", topic)
        with self.ws.conn() as c:
            c.execute("DROP TABLE discussion_rosters")
            c.execute("DROP TABLE discussion_pairs")
            self.assertRaises(ValueError, room_turns.validate_archive, c, team)
            self.assertRaises(ValueError, room_turns.members_for, c, topic)
            c.execute("DELETE FROM discussion_lines WHERE author='C'")
            self.assertRaises(ValueError, room_turns.validate_archive, c, team)
            # A genuinely pre-selector topic has no modern marker or roster.
            c.execute("UPDATE discussions SET roster_kind='',count=2")
            with patch.object(room_turns, "DEFAULT_PAIR", ("C", "D")):
                self.assertRaises(ValueError, room_turns.validate_archive, c, team)
            with patch.object(room_turns, "DEFAULT_PAIR", tuple(self.members[:2])):
                room_turns.validate_archive(c, team)
                self.assertEqual(room_turns.members_for(c, topic), self.members[:2])
