"""Offline integration tests for proposals, private direction and atomic turns."""
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import bonds
import room_presence
import room_turns
from board import Board, encode
from runtime import run_turn
from server import Workspace


class Conversation(unittest.TestCase):
    members = ["Alpha", "Beta", "C"]

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        path = root / "profiles.json"
        path.write_text(encode({k: dict(name=k, task_tools=[]) for k in [*self.members, "D"]}), "utf8")
        self.ws = Workspace(root / "test.db", path)
        self.calls = []
        self.tools = []
        self.callbacks = []
        self.previews = []
        self.started, self.go = Event(), Event()
        self.block = self.fail_on = 0
        self.args = {}

        def model(board):
            def reply(messages, tools):
                payload = json.loads(messages[1]["content"])
                self.tools.append(tools)
                self.callbacks.append(reply.on_text)
                self.calls.append((board.me, payload, messages[0]["content"], bool(reply.on_text)))
                n = len(self.calls)
                if reply.on_text:
                    draft = self.args.get(n, {}).get("text", f"公开{n}")
                    if isinstance(draft, str):
                        for end in range(1, len(draft)+1):
                            reply.on_text(draft[:end])
                            self.previews.extend(event["text"] for event in self.ws.live.current.values())
                if n == self.block:
                    self.started.set()
                    self.go.wait(5)
                if n == self.fail_on:
                    raise ValueError("本轮调用中断")
                if tools[0]["name"] == "rate_interest":
                    return dict(name="rate_interest", arguments=self.args.get(n, {}))
                return dict(name="speak", arguments={"text": f"公开{n}", "done": False, **self.args.get(n, {})})
            return reply
        stub = patch("discussion.model_for", model)
        stub.start()
        self.addCleanup(stub.stop)
        self.addCleanup(self.finish)

    def finish(self):
        self.go.set()
        worker = self.ws.room.worker
        if worker:
            worker.join(8)
            self.assertFalse(worker.is_alive())
        return self.ws.state("Alpha", 0, "room")

    def start(self, mode="blind", **kwargs):
        defaults = dict(members=self.members, rounds=1, text="制定行动计划")
        return self.ws.room.change("send", mode=mode, **{**defaults, **kwargs})["topic"]

    def record(self, topic=1, line=1, body="一起约定了验收标准"):
        return self.ws.bonds(dict(action="save", agent=self.members[0], kind="event", source="room",
                                  origin=dict(topic=topic, line=line), body=body), writing=True)

    def calls_of(self, method):
        return [who for (who, *_), tools in zip(self.calls, self.tools) if tools[0]["name"] == method]

    def ratings(self, first, *values):
        for n, value in enumerate(values, first):
            self.args[n] = dict(motivation=value)

    def test_free_all_above_threshold_speak_in_score_order_and_see_previous_replies(self):
        self.ratings(1, 3.5, 4.3, 4.7)
        self.args[4] = dict(card_note="成员自己的观察")
        self.args[5] = dict(impression_of="C", impression="我个人的看法", done=True)
        self.ratings(6, 2, 2)
        self.start("free", unlimited=True)
        after = self.finish()
        self.assertEqual(self.calls_of("speak"), ["C", "Beta"])
        self.assertEqual(self.calls_of("rate_interest"), [*self.members, "Alpha", "C"])
        self.assertEqual([m["body"] for m in after["items"]], ["制定行动计划", "公开4", "公开5"])
        self.assertTrue(all(call[1]["history"] == self.calls[0][1]["history"] for call in self.calls[:3]))
        self.assertEqual([m["body"] for m in self.calls[4][1]["history"]], ["制定行动计划", "公开4"])
        self.assertEqual((after["room"]["count"], after["room"]["ready_count"]), (2, 1))
        self.assertEqual(after["room"]["reason"], "暂时无人接话")
        self.assertNotIn("motivation", encode(after))
        self.assertNotIn("4.7", encode(after["items"]))
        self.assertNotIn("我个人的看法", encode(after))
        for call, tools in zip(self.calls, self.tools):
            self.assertEqual(len(tools), 1)
            schema = tools[0]["parameters"]
            if tools[0]["name"] == "rate_interest":
                self.assertFalse(call[3])
                self.assertEqual(schema["required"], ["motivation"])
                self.assertEqual(list(schema["properties"]), ["motivation", "leave"])
                self.assertEqual(schema["properties"]["leave"]["type"], "boolean")
                self.assertNotIn("review_notes", call[1])
                self.assertNotIn("threshold", call[1])
                self.assertNotIn("recent_count", call[1])
            else:
                self.assertEqual(schema["required"], ["text", "done"])
                self.assertEqual(next(iter(schema["properties"])), "text")
                self.assertNotIn("motivation", schema["properties"])
                self.assertNotIn("motivation", encode(call[1]))
        with self.ws.conn() as c:
            self.assertEqual({tuple(r) for r in c.execute("SELECT agent,turns FROM card_reviews")},
                             {("Beta", 1), ("C", 1)})
            self.assertEqual([r[0] for r in c.execute("SELECT body FROM notes WHERE key LIKE '群聊心得%'")],
                             ["成员自己的观察"])
            self.assertEqual([r[0] for r in c.execute("SELECT body FROM bond_memories")], ["我个人的看法"])

    def test_free_strict_threshold_no_drafts_no_charges_for_speech_and_can_continue(self):
        self.ratings(1, 3.49, 3.5, 1)
        self.ws.room.change("auto", members=self.members, mode="free", unlimited=True)
        after = self.finish()
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(self.calls_of("speak") or self.previews or after["items"])
        self.assertEqual((after["room"]["count"], after["room"]["status"], after["room"]["reason"]),
                         (0, "ended", "暂时无人接话"))
        with self.ws.conn() as c:
            for table in ("discussion_lines", "discussion_passes", "card_reviews", "bond_memories"):
                self.assertFalse(c.execute(f"SELECT 1 FROM {table}").fetchone())
        self.assertTrue(self.ws.backup({"action": "create", "agent": "C"})["verified"])
        self.ratings(4, 3.51, 3, 1)
        self.ws.room.change("resume", 1, budget=1)
        self.assertEqual([m["body"] for m in self.finish()["items"]], ["公开7"])

    def test_free_last_speaker_skipped_and_invitation_never_bypasses_threshold(self):
        self.ratings(1, 5, 1, 2)
        self.args[4] = dict(next_speaker="C")
        self.ratings(5, 3, 4)
        self.start("free", text="@Alpha 请回应", rounds=None, budget=2)
        after = self.finish()
        self.assertEqual(self.calls_of("rate_interest"), [*self.members, "C", "Beta"])
        self.assertEqual([m["author"] for m in after["items"]], ["我", "Alpha", "Beta"])

    def test_free_equal_scores_use_roster_tie_order_and_preserve_silent_votes(self):
        self.ratings(1, 4, 4, 4)
        self.args.update({i: dict(done=True, text="" if i == 5 else "补充" + str(i)) for i in (4, 5, 6)})
        self.start("free", rounds=3)
        after = self.finish()
        self.assertEqual(self.calls_of("speak"), self.members)
        self.assertEqual([m["author"] for m in after["items"]], ["我", "Alpha", "C"])
        self.assertEqual(len(self.calls), 6)
        self.assertEqual((after["room"]["ready_count"], after["room"]["reason"]), (3, "所有成员都已聊完"))

    def test_free_a_pass_from_every_qualified_speaker_does_not_spin_when_unlimited(self):
        self.ratings(1, 3.5, 4.4, 2)
        self.args[4] = dict(text="", done=True)
        self.start("free", unlimited=True)
        after = self.finish()
        self.assertEqual(self.calls_of("speak"), ["Beta"])
        self.assertEqual(after["room"]["reason"], "暂时无人接话")
        self.assertEqual(len(after["items"]), 1)
        self.assertFalse(self.previews)

    def test_free_limit_clips_the_queue_before_extra_speech_requests(self):
        self.ratings(1, 4.5, 4.7, 4.6)
        self.start("free", rounds=None, budget=1)
        self.assertEqual(self.finish()["room"]["reason"], "已达发言上限")
        self.assertEqual(self.calls_of("speak"), ["Beta"])
        self.assertIsNone(self.ws.room.floor)

    def test_free_custom_threshold_retained_on_reopen_and_prior_counts_reset(self):
        self.ratings(1, 4.1, 4.5, 4.51)
        self.start("free", threshold=4.5, rounds=None, budget=1)
        self.assertEqual(self.finish()["room"]["threshold"], 4.5)
        self.assertEqual(self.calls_of("speak"), ["C"])
        self.ratings(5, 3, 2, 5)
        self.ws.room.change("send", 1, "再来一轮", budget=1)
        self.assertEqual(self.finish()["room"]["count"], 1)
        self.assertEqual(self.calls_of("speak"), ["C", "C"])
        for invalid in (False, 0, -1, 5, "3.5", {}, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                self.start("free", threshold=invalid)
        self.assertRaises(ValueError, self.start, "round", threshold=3.5)
        self.assertRaises(ValueError, self.ws.room.change, "resume", 1, threshold=3.5)

    def test_free_penalty_lowers_repeated_speaker_and_reorders_the_qualifying_group(self):
        # The first answer counts. Beta speaks next. Alpha has 4.6 - .5,
        # so C's first contribution at 4.2 takes precedence over Alpha.
        self.ratings(1, 5, 4, 2)
        self.ratings(6, 4.2, 4.6)
        self.start("free", text="@Alpha 先说", rounds=None, budget=4)
        after = self.finish()
        self.assertEqual(self.calls_of("rate_interest"), [*self.members, "C", "Alpha"])
        self.assertEqual(self.calls_of("speak"), ["Alpha", "Beta", "C", "Alpha"])
        self.assertEqual(after["room"]["count"], 4)
        self.assertEqual([room_turns.willingness(5, n) for n in range(7)], [5, 4.5, 4, 3.5, 3, 2.5, 2])

    def test_free_penalty_ignores_user_interjections_and_silent_turns(self):
        with self.ws.conn() as c:
            c.execute("""INSERT INTO discussions(title,status,speaker,budget,start_line)
                         VALUES('调度','paused','Beta',20,0)""")
            presence = room_presence.Presence(self.members)
            def add(who):
                c.execute("INSERT INTO discussion_lines(topic,author,body) VALUES(1,?,'发言')", (who,))
                if who != "我":
                    presence.advance(who, True)
            for who in ["Alpha", "C", "Alpha", "Beta", "Alpha", "Beta", "Alpha"]:
                add(who)
            for _ in range(16):
                add("我")
            room_turns.pass_turn(c, 1, 8, "C")
            presence.advance("C", False)
            add("我")
            topic = dict(id=1, members=self.members, count=8, start_line=0, threshold=3.5,
                         speaker="Beta", turn_hint="", presence=presence)
            lines = [dict(author="我")]
            # C's peers have both spoken. Alpha has spoken four times without
            # hearing from everyone in between, so cannot qualify at 3.5.
            self.assertEqual(presence.frequency("Alpha"), 4)
            self.assertEqual(room_turns.contenders(c, topic, lines), {"Beta": 2, "C": 0})
            add("C")
            add("C")
            add("我")
            topic["count"] += 2
            self.assertEqual(room_turns.contenders(c, topic, lines), {"Beta": 0, "C": 2})

    def test_free_two_agents_alternating_clear_each_others_penalty(self):
        self.ratings(1, 5, 5)
        for n in range(5, 16, 2):
            self.ratings(n, 3.6)
        self.ratings(17, 3.5)
        self.start("free", members=self.members[:2], unlimited=True)
        after = self.finish()
        self.assertEqual(self.calls_of("speak"), self.members[:2] * 4)
        self.assertEqual(len(self.calls_of("rate_interest")), 9)
        self.assertEqual((after["room"]["count"], after["room"]["reason"]), (8, "暂时无人接话"))

    def test_free_exit_is_private_and_only_current_witnesses_share_the_exchange(self):
        a, b, c = self.members
        self.ratings(1, 1, 4.1, 4.2)
        self.args[1]["leave"] = True
        self.args[4] = dict(next_speaker=a, impression_of=a, impression="不在场的同伴")
        self.args[5] = dict(impression_of=c, impression="只限两人的印象")
        topic = self.start("free", rounds=1)
        first = self.finish()
        self.assertEqual(first["room"]["members"], self.members)
        self.assertEqual(first["room"]["active_members"], [b, c])
        self.assertEqual((first["room"]["budget"], first["room"]["count"]), (2, 2))
        self.assertEqual(self.calls_of("speak"), [c, b])
        self.assertEqual([r["witnesses"] for r in first["items"]], [self.members, [b, c], [b, c]])
        self.assertNotIn("leave", encode(first))
        for who, payload, *_ in self.calls[3:]:
            self.assertEqual(list(payload["members"]), [b, c])
            self.assertNotIn(a, payload["candidates"])
        self.assertEqual(self.record()["witnesses"], self.members)
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.ratings(6, 2, 1)
        self.ws.room.change("send", topic, "缺席期间的留言")
        middle = self.finish()
        self.assertEqual(middle["items"][-1]["witnesses"], [b, c])
        self.assertEqual(self.calls_of("rate_interest"), [a, b, c, c, b])
        for line in (2, 4):
            with self.assertRaises(ValueError):
                self.record(topic, line, "不该补记给缺席成员")
            with self.assertRaises(ValueError):
                self.ws.bonds(dict(agent=a, topic=str(topic), line=str(line)))
            note = dict(agent=b, action="save", source="room", kind="event",
                        origin=dict(topic=topic, line=line), body=f"只限两人的经历 {line}")
            with self.assertRaises(ValueError):
                self.ws.bonds(dict(note, kind="impression", peer=a), writing=True)
            self.assertEqual(self.ws.bonds(note, writing=True)["witnesses"], [b, c])
        self.ratings(8, 4.5, 1, 1)
        self.args[11] = dict(impression_of=b, impression="只凭缺席时的发言不应产生看法")
        self.ws.room.change("send", topic, "@" + a + " 回来聊聊", budget=1)
        after = self.finish()
        self.assertEqual(after["room"]["active_members"], self.members)
        self.assertEqual(after["items"][-1]["witnesses"], self.members)
        self.assertEqual(self.calls_of("speak"), [c, b, a])
        self.assertEqual([m["body"] for m in after["items"]], [
            "制定行动计划", "公开4", "公开5", "缺席期间的留言", "@" + a + " 回来聊聊", "公开11"])
        self.assertEqual(self.calls[7][0], a)
        for _, payload, *_ in self.calls[7:]:
            self.assertNotIn("缺席期间", encode(payload))
            self.assertNotIn("只限两人", encode(payload))
            self.assertNotIn("公开4", encode(payload))
            self.assertNotIn("公开5", encode(payload))
        with self.ws.conn() as conn:
            self.assertNotIn("只限两人", encode(bonds.context(conn, a)))
            self.assertNotIn("只限两人", encode(bonds.context(conn, b, self.members)))
            self.assertIn("只限两人", encode(bonds.context(conn, b, [b, c])))
            self.assertEqual([r[0] for r in conn.execute("SELECT body FROM bond_memories WHERE kind='impression'")],
                             ["只限两人的印象"])
        self.assertTrue(self.ws.backup({"action": "create", "agent": c})["verified"])

    def test_free_everyone_can_leave_then_be_invited_one_at_a_time(self):
        a, b, c = self.members
        self.args = {n: dict(motivation=1, leave=True) for n in range(1, 4)}
        topic = self.ws.room.change("auto", members=self.members, mode="free", rounds=1)["topic"]
        after = self.finish()
        self.assertEqual(after["room"]["active_members"], [])
        self.assertEqual(after["room"]["status"], "ended")
        self.assertFalse(after["items"] or self.previews or self.calls_of("speak"))
        self.assertTrue(self.ws.backup({"action": "create", "agent": c})["verified"])
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.assertRaisesRegex(ValueError, "邀回", self.ws.room.change, "resume", topic)
        self.assertRaisesRegex(ValueError, "邀回", self.ws.room.change, "send", topic, "讨论一下 @C")
        self.ws.room.change("send", topic, "@C 先回来", rounds=2)
        one = self.finish()
        self.assertEqual((one["room"]["active_members"], one["room"]["status"]), ([c], "ended"))
        self.assertEqual(len(self.calls), 3)
        self.assertRaises(ValueError, self.ws.bonds, dict(agent=c, topic="1", line="1"))
        self.ratings(4, 4.1, 5)
        self.ws.room.change("send", topic, "@" + a + " 也回来", budget=1)
        after = self.finish()
        self.assertEqual(self.calls_of("rate_interest"), [a, b, c, a, c])
        self.assertEqual(self.calls_of("speak"), [a])
        self.assertEqual(after["room"]["active_members"], [a, c])
        self.assertNotIn("先回来", encode(self.calls[3:]))
        self.assertEqual([r["author"] for r in after["items"]], ["我", "我", a])
        self.assertTrue(self.ws.backup({"action": "create", "agent": c})["verified"])

    def test_free_exit_unlocks_a_capped_peer_without_repeating_ratings(self):
        a, b, c = self.members
        self.ratings(1, 5, 4.9, 1)
        self.args[6] = dict(motivation=1, leave=True)
        self.ratings(7, 4.6)
        self.start("free", threshold=4.5, rounds=None, budget=3)
        after = self.finish()
        self.assertEqual(self.calls_of("rate_interest"), [a, b, c, c, a])
        self.assertEqual(self.calls_of("speak"), [a, b, a])
        self.assertEqual(self.calls[6][1]["members"], [a, b])
        self.assertEqual(after["room"]["reason"], "已达发言上限")
        self.assertEqual(after["room"]["budget"], 3)

    def test_free_exit_can_complete_existing_agreements_without_an_extra_speech(self):
        a, b, c = self.members
        self.ratings(1, 5, 2, 4.7)
        self.args[4] = self.args[5] = dict(done=True)
        self.args[6] = dict(motivation=1, leave=True)
        self.ratings(7, 5)
        self.start("free", unlimited=True)
        after = self.finish()
        self.assertEqual(self.calls_of("speak"), [a, c])
        self.assertEqual((after["room"]["ready_count"], after["room"]["reason"]), (2, "双方都已聊完"))
        self.assertEqual(after["room"]["active_members"], [a, c])
        self.assertTrue(self.ws.backup({"action": "create", "agent": c})["verified"])

    def test_free_simultaneous_departures_cannot_overfill_a_smaller_round(self):
        members = [*self.members, "D"]
        a, b, *_ = members
        for options, count, budget in ((dict(rounds=1), 3, 3), (dict(rounds=2), 4, 4),
                                         (dict(unlimited=True), 4, 0), (dict(rounds=None, budget=4), 4, 4)):
            with self.subTest(options=options):
                self.calls.clear()
                self.tools.clear()
                self.ratings(1, 5, 4.9, 1, 1)
                self.ratings(7, 1, 1, 5)
                self.args[11] = self.args[12] = dict(motivation=1, leave=True)
                self.ratings(13, 5)
                self.ratings(15, 1)
                self.start("free", members=members, **options)
                after = self.finish()
                self.assertEqual(self.calls_of("speak"), [a, b, a, b][:count])
                self.assertEqual((after["room"]["count"], after["room"]["budget"]), (count, budget))
                self.assertEqual(after["room"]["status"], "ended")
                self.assertTrue(self.ws.backup({"action": "create", "agent": a})["verified"])
                self.ws = Workspace(self.ws.db, self.ws.profiles)
                self.assertEqual(self.finish()["room"]["active_members"], [a, b])

    def test_free_after_a_full_round_only_active_slots_are_budgeted(self):
        a, b, c = self.members
        self.ratings(1, 5, 5, 5)
        self.args[7] = dict(motivation=1, leave=True)
        self.ratings(8, 5)
        self.ratings(10, 5)
        self.start("free", rounds=2)
        after = self.finish()
        self.assertEqual(self.calls_of("rate_interest"), [a, b, c, a, b, c])
        self.assertEqual(self.calls_of("speak"), [a, b, c, b, c])
        self.assertEqual((after["room"]["round_number"], after["room"]["round_limit"]), (2, 2))
        self.assertEqual((after["room"]["budget"], after["room"]["count"]), (5, 5))
        self.assertEqual([call[1]["round"] for call in self.calls if "round" in call[1]], [1, 1, 1, 2, 2])
        self.assertTrue(self.ws.backup({"action": "create", "agent": c})["verified"])

    def test_free_inflight_exit_or_invalid_signal_does_not_change_membership(self):
        self.block = 2
        self.args[1] = dict(motivation=1, leave=True)
        self.ratings(2, 5)
        topic = self.start("free")
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        self.assertEqual(self.finish()["room"]["active_members"], self.members)
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.args[3] = dict(motivation=1, leave=True)
        self.args[4] = dict(motivation=1, leave="true")
        self.ws.room.change("resume", topic)
        paused = self.finish()
        self.assertEqual(paused["room"]["status"], "paused")
        self.assertIn("退出信号", paused["room"]["reason"])
        self.assertEqual(paused["room"]["active_members"], self.members)
        self.assertEqual(len(paused["items"]), 1)

    def test_free_pause_keeps_committed_departure_and_allows_invitation_without_starting(self):
        a, b, c = self.members
        self.args[1] = dict(motivation=1, leave=True)
        self.ratings(2, 4.8, 4.9)
        self.block = 4
        topic = self.start("free", rounds=2)
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        paused = self.finish()
        self.assertEqual((paused["room"]["active_members"], paused["room"]["budget"]), ([b, c], 4))
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.ws.room.change("send", topic, "@" + a + " 你怎么看？")
        invited = self.finish()
        self.assertEqual((invited["room"]["active_members"], invited["room"]["budget"]), (self.members, 6))
        self.assertEqual(invited["room"]["status"], "paused")
        self.assertEqual(len(self.calls), 4)
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.ratings(5, 3.6, 1, 1)
        self.ratings(9, 1, 1)
        self.ws.room.change("resume", topic)
        after = self.finish()
        self.assertEqual(after["room"]["reason"], "暂时无人接话")
        self.assertEqual([m["author"] for m in after["items"]], ["我", "我", a])
        self.assertEqual(self.calls_of("speak"), [c, a])

    def test_free_disabled_absentee_does_not_block_others_or_silently_return(self):
        a, b, c = self.members
        self.args[1] = dict(motivation=1, leave=True)
        self.ratings(2, 1, 1)
        topic = self.start("free")
        self.assertEqual(self.finish()["room"]["active_members"], [b, c])
        data = self.ws.config()
        data[a]["enabled"] = False
        self.ws.profiles.write_text(encode(data), "utf8")
        self.ratings(4, 5, 1)
        self.ws.room.change("send", topic, "继续", budget=1)
        after = self.finish()
        self.assertEqual(self.calls_of("rate_interest"), [a, b, c, b, c])
        self.assertEqual(self.calls_of("speak"), [b])
        self.assertEqual(after["room"]["active_members"], [b, c])
        with self.assertRaisesRegex(ValueError, "已启用"):
            self.ws.room.change("send", topic, "@Alpha 邀回")
        self.assertEqual(self.finish()["items"], after["items"])
        data[a].update(enabled=True, name="北星")
        self.ws.profiles.write_text(encode(data), "utf8")
        self.ratings(7, 4, 1, 1)
        self.ws.room.change("send", topic, "@北星 回来聊", budget=1)
        self.assertEqual(self.finish()["room"]["active_members"], self.members)
        self.assertEqual(self.calls_of("speak"), [b, a])
        data[a]["name"] = "新昵称"
        self.ws.profiles.write_text(encode(data), "utf8")
        self.assertTrue(self.ws.backup({"action": "create", "agent": c})["verified"])

    def test_free_storage_failure_rolls_back_departure_and_failed_reinvite(self):
        a, b, c = self.members
        self.args[1] = self.args[4] = dict(motivation=1, leave=True)
        self.ratings(2, 1, 1)
        self.ratings(5, 1, 1)
        with self.ws.conn() as conn:
            conn.execute("""CREATE TRIGGER skip_membership BEFORE UPDATE OF presence ON discussions
                         WHEN old.presence IS NOT NULL BEGIN SELECT RAISE(IGNORE); END""")
        topic = self.start("free")
        paused = self.finish()
        self.assertEqual(paused["room"]["status"], "paused")
        self.assertEqual(paused["room"]["active_members"], self.members)
        with self.ws.conn() as conn:
            conn.execute("DROP TRIGGER skip_membership")
        self.ws.room.change("resume", topic)
        before = self.finish()
        self.assertEqual(before["room"]["active_members"], [b, c])
        with self.ws.conn() as conn:
            conn.execute("""CREATE TRIGGER skip_invite BEFORE UPDATE OF presence ON discussions
                         BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.ws.room.change("send", topic, "@Alpha 回来")
        after = self.finish()
        self.assertEqual(after["room"], before["room"])
        self.assertEqual(after["items"], before["items"])
        self.assertEqual(len(self.calls), 6)

    def test_free_ready_votes_survive_departure_of_a_voter_and_restart(self):
        a, b, c, d = [*self.members, "D"]
        self.ratings(1, 5, 4.8, 4.7, 1)
        self.args[5] = self.args[6] = self.args[7] = dict(done=True)
        # D has not spoken. B withdraws its vote by leaving the topic.
        self.ratings(8, 5, 1)
        self.args[10] = dict(motivation=1, leave=True)
        self.block = 11
        topic = self.start("free", members=[a, b, c, d], rounds=3)
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        paused = self.finish()
        self.assertEqual(paused["room"]["active_members"], [a, c, d])
        self.assertEqual(paused["room"]["ready_count"], 2)
        self.assertTrue(self.ws.backup({"action": "create", "agent": c})["verified"])
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.ratings(12, 4.7, 1)
        self.args[14] = dict(done=True)
        self.ws.room.change("resume", topic)
        after = self.finish()
        self.assertEqual(after["room"]["reason"], "所有成员都已聊完")
        self.assertEqual(after["room"]["ready_count"], 3)
        self.assertEqual([m["author"] for m in after["items"]], ["我", a, b, c, d])
        self.assertTrue(self.ws.backup({"action": "create", "agent": c})["verified"])

    def test_free_rating_and_exit_control_never_appear_as_messages(self):
        for tag in ("【leave=true】", "leave : false", '{"leave":true}', '["leave": false]'):
            for end in range(1, len(tag)+1):
                self.assertEqual(room_turns.public_text(tag[:end], free=True), "", tag[:end])
            self.assertEqual(room_turns.public_text(tag + "\n正文。", True, free=True), "正文。")
        self.assertEqual(room_turns.public_text("参数 leave=true 有何作用？", True, free=True),
                         "参数 leave=true 有何作用？")

    def test_free_private_rating_objects_never_stream_in_either_order_or_fences(self):
        for tag in ('{"motivation":1,"leave":true}', '{"leave":false, "motivation": 4.5}',
                    '{\n "leave": true,\n "motivation": 1\n}', 'leave=true'):
            for block in (tag, "```json\n" + tag + "\n```", "~~~\n" + tag + "\n~~~"):
                for end in range(1, len(block) + 1):
                    partial = room_turns.public_text("原话。\n" + block[:end], free=True)
                    self.assertEqual(partial, "原话。", block[:end])
                self.assertFalse(room_turns.public_text(block, True, free=True))
                self.assertEqual(room_turns.public_text(block + "\n原话。", False, free=True), "原话。")
        for message in ('评分 4.5 分，值得继续。', '我可能要先离开一下。', 'JSON 中的 leave 表示什么？',
                        '可以给出 {"motivation":1,"leave":true} 这样的 JSON 吗？',
                        '```json\n{"title":"离开","score":2}\n```'):
            self.assertEqual(room_turns.public_text(message, False, free=True), message)

    def test_free_echo_cannot_publish_or_remove_a_participant(self):
        self.ratings(1, 5, 1, 1)
        self.args[4] = dict(text='```json\n{"leave":true,"motivation":1}\n```\n公开内容。', done=True)
        self.start("free", rounds=None, budget=1)
        state = self.finish()
        self.assertEqual(state["room"]["active_members"], self.members)
        self.assertEqual([m["body"] for m in state["items"]], ["制定行动计划", "公开内容。"])
        self.assertTrue(all("公开内容。".startswith(p) for p in self.previews))

    def test_free_user_interruption_revokes_unpublished_order_and_survives_restart(self):
        self.block = 5
        self.ratings(1, 5, 4.9, 4.8)
        self.ratings(6, 3, 4, 5)
        topic = self.start("free", rounds=None, budget=3)
        self.assertTrue(self.started.wait(3))
        state = self.ws.state("C", topic, "room")
        self.assertEqual((state["room"]["speaker"], state["room"]["scheduled"]), ("Beta", True))
        self.ws.room.change("pause", topic)
        self.ws.room.change("send", topic, "@C 请回应")
        self.assertEqual(self.finish()["room"]["count"], 1)
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.ws.room.change("resume", topic)
        after = self.finish()
        self.assertEqual(self.calls_of("speak"), ["Alpha", "Beta", "C", "Alpha"])
        self.assertEqual([m["body"] for m in after["items"]], ["制定行动计划", "公开4", "@C 请回应", "公开9", "公开10"])
        self.assertEqual(after["room"]["turn_hint"], "")

    def test_free_failed_rating_pauses_with_no_partial_winner_or_automatic_charges(self):
        self.ratings(1, 5, True)
        self.start("free", unlimited=True)
        after = self.finish()
        self.assertEqual((len(self.calls), after["room"]["status"], after["room"]["count"]), (2, "paused", 0))
        self.assertFalse(self.calls_of("speak"))
        for bad in (None, False, True, "5", float("inf"), float("nan"), 0, 5.1, {}):
            with self.assertRaises(ValueError):
                room_turns.willingness(bad, 0)
        self.args[3] = dict(motivation=5, text="错误的候选")
        self.ws.room.change("resume", 1)
        after = self.finish()
        self.assertEqual(after["room"]["status"], "paused")
        self.assertNotIn("错误的候选", encode(after))

    def test_free_forgetting_mid_selection_recomputes_scores_before_publication(self):
        self.start("round")
        self.finish()
        item = self.record()
        self.go.clear()
        self.block = 6
        self.ratings(4, 5, 4, 4, 3, 4, 5)
        self.start("free", rounds=None, budget=1)
        self.assertTrue(self.started.wait(3))
        self.ws.bonds(dict(agent="C", action="forget", id=item["id"], rev=item["rev"]), writing=True)
        after = self.finish()
        self.assertEqual([m["body"] for m in after["items"]], ["制定行动计划", "公开10"])
        self.assertEqual(after["items"][-1]["author"], "C")
        self.assertNotIn(item["body"], encode(self.calls[6:]))

    def test_structured_echoes_never_enter_even_incremental_previews(self):
        message = "我们周三再核对。"
        for tag in ("【done=true】【done=true】", "【结束信号：done=true】", "【结束】",
                    "[done]", '{"done": true}', "（done=false）", "[END]"):
            for text in (tag + message, message + tag, tag + "\n" + message + "\n" + tag):
                for end in range(1, len(text)+1):
                    self.assertTrue(message.startswith(room_turns.public_text(text[:end])), text[:end])
                for done in (True, False):
                    self.assertEqual(room_turns.public_text(text, done), message)
        for ordinary in ("按钮上应写 “结束”。", "字段的值是 done。", "票呢，没了。", "我说完了第一点。",
                         "参数 done=true 表示什么？", "电影结束了。", "就聊到这里也行吗？"):
            for done in (True, False):
                self.assertEqual(room_turns.public_text(ordinary, done), ordinary)

    def test_free_restart_keeps_penalty_and_committed_lines_but_rechecks_waiting_members(self):
        self.ratings(1, 5, 4.8, 4.7)
        self.block = 5
        self.ratings(6, 3.9, 4.3)
        self.ratings(10, 3, 4.0)
        topic = self.start("free", rounds=2)
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        paused = self.finish()
        self.assertEqual([m["body"] for m in paused["items"]], ["制定行动计划", "公开4"])
        self.assertTrue(self.ws.backup({"action": "create", "agent": "C"})["verified"])
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.ws.room.change("resume", topic)
        after = self.finish()
        self.assertEqual([k for k, *_ in self.calls[5:8]], ["Beta", "C", "C"])
        self.assertEqual([m["body"] for m in after["items"]], ["制定行动计划", "公开4", "公开8", "公开9"])
        self.assertEqual(after["room"]["reason"], "暂时无人接话")

    def test_free_score_echoes_in_text_never_preview_partial_values(self):
        for tag in ("【motivation=4.7】", "motivation: 4.7", '{"motivation":4.7}'):
            for end in range(1, len(tag)+1):
                self.assertEqual(room_turns.public_text(tag[:end], free=True), "", tag[:end])
            self.assertEqual(room_turns.public_text(tag + "\n建议。", True, free=True), "建议。")
        text = "分两步做。\n  1. 提案\n  2. 表决"
        self.assertEqual(room_turns.public_text(text, True), text)

    def test_free_role_change_discards_ratings_even_if_only_the_loser_changed(self):
        self.block = 3
        self.ratings(1, 5, 4, 1, 4, 4, 5)
        self.start("free", rounds=None, budget=1)
        self.assertTrue(self.started.wait(3))
        base = self.ws.state("C", 0, "card")["card"]
        self.ws.save_card("C", dict(base, name="新名字"), base)
        after = self.finish()
        self.assertEqual([m["body"] for m in after["items"]], ["制定行动计划", "公开7"])
        self.assertTrue(all("新名字" in rules for _, _, rules, _ in self.calls[3:]))

    def test_free_pending_mention_survives_restart_but_cannot_bypass_the_threshold(self):
        self.block = 2
        self.ratings(1, 5, 5, 4, 4.4, 3.5)
        topic = self.start("free", text="@C 请说", rounds=None, budget=1)
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        self.assertEqual(self.finish()["room"]["turn_hint"], "direct")
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.ws.room.change("resume", topic)
        after = self.finish()
        self.assertEqual([m["body"] for m in after["items"]], ["@C 请说", "公开6"])
        self.assertEqual(self.calls_of("speak"), ["Beta"])
        self.assertNotIn("用户点名请你回应", self.calls[-1][1]["request"])

    def test_free_direct_request_first_if_qualified_and_no_repeated_speaker_on_resume(self):
        self.ratings(1, 5, 3.5, 3.6)
        self.start("free", text="@C 请补充", rounds=None, budget=2)
        after = self.finish()
        self.assertEqual(self.calls_of("speak"), ["C", "Alpha"])
        self.assertIn("用户点名请你回应", self.calls[3][1]["request"])
        self.assertEqual([m["body"] for m in after["items"]], ["@C 请补充", "公开4", "公开5"])
        self.ratings(6, 3, 3)
        self.ws.room.change("resume", 1, budget=1)
        self.assertEqual(self.finish()["room"]["reason"], "暂时无人接话")
        self.assertEqual([a for a, *_ in self.calls[5:]], ["Beta", "C"])

    def test_free_decimal_threshold_comparison_and_order(self):
        self.ratings(1, 5, 4.6, 2)
        self.ratings(6, 3.901, 4.4)
        self.ratings(9, 3, 3)
        self.start("free", threshold=3.9, unlimited=True)
        after = self.finish()
        self.assertEqual(self.calls_of("speak"), ["Alpha", "Beta", "C"])
        self.assertEqual(after["room"]["reason"], "暂时无人接话")
        self.assertEqual(room_turns.willingness(4.4, 1), room_turns.willingness(3.9, 0))

    def test_free_control_score_echoes_and_ambiguous_mention_prefixes(self):
        team = {"C": {"name": "小明"}, "Beta": {"name": "小明 老师"}, "Alpha": {"name": "C 老师"}}
        for text in ("@Cathy 大家聊聊", "@Alpha0", "@Beta-2"):
            self.assertIsNone(room_turns.mention(text, self.members, team))
        for text, member in (("@C 老师能参加吗", "C"), ("@C，请说", "C"), ("@小明说说", "C"),
                             ("@小明 老师 请说", "Beta"), ("@Alpha 继续", "Alpha")):
            self.assertEqual(room_turns.mention(text, self.members, team), member)
        self.ratings(1, 4.2, 4.7, 1)
        self.args[4] = dict(text="具体建议。\nmotivation: 4.7", done=True)
        self.start("free", text="@Cathy 大家聊聊", rounds=None, budget=1)
        self.assertEqual([m["body"] for m in self.finish()["items"]], ["@Cathy 大家聊聊", "具体建议。"])
        self.assertTrue(all("具体建议。".startswith(p) for p in self.previews))

    def test_signal_only_turns_skip_public_messages_sse_reviews_and_observations(self):
        self.args = {n: dict(text=text, done=True, card_note="不能保留的心得",
                             impression="未公开的看法", impression_of="Alpha")
                     for n, text in enumerate(("", "  ", "【done=true】"), 1)}
        self.ws.room.change("auto", members=self.members, mode="handoff", rounds=3)
        data = self.finish()
        self.assertEqual(data["items"], [])
        self.assertFalse(data["more"])
        self.assertEqual(self.previews, [])
        self.assertEqual(data["room"]["count"], 3)
        self.assertEqual(data["room"]["reason"], "所有成员都已聊完")
        self.assertTrue(all(not payload["history"] for _, payload, *_ in self.calls))
        self.assertTrue(all("单独发给系统" in system for _, _, system, _ in self.calls))
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM discussion_passes").fetchone()[0], 3)
            for table in ("discussion_lines", "card_reviews", "card_events", "bond_memories"):
                self.assertFalse(c.execute(f"SELECT 1 FROM {table}").fetchone())
        self.assertTrue(self.ws.backup({"action": "create", "agent": "C"})["verified"])
        self.ws.room.change("resume", 1, rounds=1)
        self.assertEqual(len(self.finish()["items"]), 3)
        with self.ws.conn() as c:
            self.assertFalse(c.execute("SELECT 1 FROM discussion_passes").fetchone())

    def test_only_the_last_substantive_sentence_goes_to_the_stream_and_the_next_speaker(self):
        self.args = {1: dict(text="我们周三再核对。\n【done=true】", done=True),
                     2: dict(text="我说完了。", done=True), 3: dict(text="DONE = true", done=True)}
        self.start("round", text="用户的原话 done=true")
        after = self.finish()
        self.assertEqual([m["body"] for m in after["items"]], ["用户的原话 done=true", "我们周三再核对。"])
        self.assertTrue(self.previews)
        self.assertTrue(all("我们周三再核对。".startswith(p) for p in self.previews), self.previews)
        self.assertEqual([m["body"] for m in self.calls[-1][1]["history"]],
                         ["用户的原话 done=true", "我们周三再核对。"])
        self.assertNotIn("done", encode(after["items"][1]))
        self.assertFalse(self.ws.live.current)
        self.assertEqual(room_turns.public_text("有个方案。 我说完了。", True), "有个方案。")
        for original in ("我说完了第一点，还有第二点", "参数 done=true 表示什么？", "第一段\n\n第二段"):
            self.assertEqual(room_turns.public_text(original, True), original)

    def test_missing_or_contradictory_done_signal_cannot_cast_a_vote(self):
        self.args = {1: dict(text="", done=False)}
        self.start("round")
        after = self.finish()
        self.assertEqual((after["room"]["status"], after["room"]["count"]), ("paused", 0))
        self.assertEqual(len(after["items"]), 1)
        for text in (None, 1, {}, "done=true"):
            self.assertRaises(ValueError, room_turns.public_text, text, False)

    def test_silent_handoff_is_fair_and_a_repeated_vote_cannot_end_the_room(self):
        self.args = {1: dict(text="", done=True, next_speaker="C"),
                     2: dict(text="", done=True, next_speaker="Alpha"),
                     3: dict(text="还有个问题", done=False, next_speaker="C"),
                     4: dict(text="", done=True, next_speaker="Beta"),
                     5: dict(text="", done=True), 6: dict(text="", done=True)}
        self.start("handoff", rounds=3)
        data = self.finish()
        self.assertEqual([k for k, *_ in self.calls], ["Alpha", "C", "Beta", "C", "Beta", "Alpha"])
        self.assertEqual([m["body"] for m in data["items"]], ["制定行动计划", "还有个问题"])
        self.assertEqual(data["room"]["count"], 6)
        self.assertEqual(data["room"]["reason"], "所有成员都已聊完")

    def test_sealed_silent_votes_survive_pause_and_do_not_reach_the_transcript(self):
        self.args = {i: dict(text="", done=True) for i in (2, 3, 4, 5)}
        self.block = 4
        topic = self.start(rounds=3)
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        paused = self.finish()
        self.assertEqual((paused["room"]["count"], paused["room"]["ready_count"]), (3, 2))
        self.assertTrue(self.ws.backup({"action": "create", "agent": "C"})["verified"])
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.ws.room.change("resume", topic)
        after = self.finish()
        self.assertEqual([m["body"] for m in after["items"]], ["制定行动计划", "公开1"])
        self.assertEqual((after["room"]["count"], after["room"]["ready_count"]), (4, 3))
        self.assertEqual([m["body"] for m in self.calls[-1][1]["history"]], ["制定行动计划", "公开1"])

    def test_interjecting_clears_silent_votes_without_restoring_spent_turns(self):
        self.args = {i: dict(text="", done=True) for i in (1, 2, 3, 4, 5)}
        self.block = 2
        topic = self.start("handoff", rounds=1)
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        self.assertEqual(self.finish()["room"]["ready_count"], 1)
        self.ws.room.change("send", topic, "@C 还有一条")
        self.assertEqual(self.finish()["room"]["ready_count"], 0)
        self.ws.room.change("resume", topic)
        after = self.finish()
        self.assertEqual([m["author"] for m in after["items"]], ["我", "我"])
        self.assertEqual([k for k, *_ in self.calls[2:]], ["C", "Beta"])
        self.assertEqual((after["room"]["count"], after["room"]["ready_count"]), (3, 2))
        self.assertEqual(after["room"]["reason"], "已达发言上限")

    def test_blind_proposals_share_only_prior_history_then_discuss_the_reveal(self):
        self.block = 3
        self.args[1] = dict(card_note="我的首次心得")
        topic = self.start(rounds=2, text="@Beta 开题")
        self.assertTrue(self.started.wait(3))
        before = self.ws.state("C", topic, "room")
        self.assertEqual([m["body"] for m in before["items"]], ["@Beta 开题"])
        self.assertNotIn(("room", topic, ""), self.ws.live.current)
        with self.ws.conn() as c:
            for table in ("card_events", "card_reviews", "bond_memories"):
                self.assertFalse(c.execute("SELECT 1 FROM " + table).fetchone())
        after = self.finish()
        self.assertEqual([m["author"] for m in after["items"]], ["我"] + ["Beta", "C", "Alpha"] * 2)
        for _, payload, _, live in self.calls[:3]:
            self.assertFalse(live)
            self.assertEqual(payload["history"], self.calls[0][1]["history"])
            self.assertEqual(payload["round"], 1)
        self.assertTrue(self.calls[3][3])
        self.assertEqual([x["body"] for x in self.calls[3][1]["history"][1:]], ["公开1", "公开2", "公开3"])
        self.assertEqual(after["room"]["count"], 6)
        self.assertEqual(after["room"]["reason"], "已达发言上限")

    def test_interruption_discards_every_proposal_and_does_not_count_them(self):
        self.block = 2
        self.args[1] = dict(card_note="过时提案自记")
        topic = self.start()
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("send", topic, "@C 换个方向")
        after = self.finish()
        self.assertEqual([m["body"] for m in after["items"]][2:], ["公开3", "公开4", "公开5"])
        self.assertEqual([k for k, *_ in self.calls[2:]], ["C", "Alpha", "Beta"])
        self.assertNotIn("过时提案自记", encode(self.ws.state("Alpha", 0, "card")))
        self.assertEqual(after["room"]["count"], 3)

    def test_proposal_tail_votes_carry_into_open_discussion(self):
        self.args = {n: dict(done=True) for n in (2, 3, 4)}
        self.start(rounds=3)
        after = self.finish()["room"]
        self.assertEqual((after["count"], after["ready_count"], after["status"]), (4, 3, "ended"))
        self.assertEqual(len(self.calls), 4)

    def test_pausing_after_reveal_preserves_the_tail_even_across_a_restart(self):
        self.block = 4
        self.args = {n: dict(done=True) for n in (2, 3, 4, 5)}
        topic = self.start(rounds=2)
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        self.assertEqual(self.finish()["room"]["ready_count"], 2)
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.ws.room.change("resume", topic)
        after = self.finish()
        self.assertEqual([m["body"] for m in after["items"]][1:], ["公开1", "公开2", "公开3", "公开5"])
        self.assertEqual(after["room"]["reason"], "所有成员都已聊完")

    def test_failure_or_storage_error_never_reveals_half_a_round(self):
        self.fail_on = 3
        topic = self.start()
        after = self.finish()
        self.assertEqual(after["room"]["status"], "paused")
        self.assertEqual(len(after["items"]), 1)
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER skip_line BEFORE INSERT ON discussion_lines
                         WHEN NEW.author='C' BEGIN SELECT RAISE(IGNORE); END""")
        self.ws.room.change("resume", topic)
        self.assertEqual(len(self.finish()["items"]), 1)
        with self.ws.conn() as c:
            self.assertFalse(c.execute("SELECT 1 FROM card_reviews").fetchone())
            c.execute("DROP TRIGGER skip_line")
        self.args.update({i: dict(done=True) for i in (7, 8, 9)})
        self.ws.room.change("resume", topic)
        self.assertEqual(self.finish()["room"]["reason"], "所有成员都已聊完")

    def test_pause_restart_and_invalid_budget(self):
        with self.assertRaises(ValueError):
            self.start(rounds=None, budget=2)
        self.block = 2
        topic = self.start()
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        self.assertEqual(self.finish()["room"]["count"], 0)
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.assertIsNone(self.ws.room.worker)
        self.ws.room.change("resume", topic)
        self.assertEqual([m["body"] for m in self.finish()["items"]][1:], ["公开3", "公开4", "公开5"])

    def test_only_committed_speaker_can_record_an_observation_of_a_prior_author(self):
        self.args = {
            1: dict(impression_of="Beta", impression="对方还没说过话"),
            2: dict(impression_of="Alpha", impression="只给乙的看法", owner="C"),
            3: dict(impression_of="D", impression="不在场"),
            4: dict(impression_of="Alpha", impression="自我观察"),
            5: dict(impression_of="C", impression="\0"),
            6: dict(impression_of="Beta", impression="过长" * 130),
        }
        self.start("round", rounds=2)
        after = self.finish()
        self.assertEqual(after["room"]["count"], 6)
        self.assertNotIn("只给乙的看法", encode(after))
        self.assertEqual(after["bond_lines"], {"3": dict(impressions=1, event=False)})
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM bond_memories").fetchone()[0], 1)
            item = bonds.history(c, "Beta")["items"][0]
            self.assertEqual((item["owner"], item["peer"], item["writer"]), ("Beta", "Alpha", "agent"))
            self.assertEqual(item["origin"], dict(topic=1, line=3))
        self.assertNotIn("只给乙的看法", encode([self.calls[i] for i in (0, 1, 2, 3, 5)]))
        self.assertEqual(self.calls[4][1]["shared_history"][0]["body"], "只给乙的看法")
        self.assertNotIn("只给乙的看法", self.calls[4][2])

    def test_room_recall_requires_witnesses_and_presence_of_peer(self):
        self.args[2] = dict(impression_of="Alpha", impression="属于乙的观察")
        self.start("round")
        self.finish()
        self.record()
        for group, event, opinion in ((["Beta", "C"], True, False), (["Beta", "Alpha"], True, True),
                                      (["Beta", "Alpha", "D"], False, False)):
            old = len(self.calls)
            self.start("round", members=group)
            self.finish()
            last = self.calls[old:]
            self.assertEqual("一起约定了验收标准" in encode(last), event)
            self.assertEqual("属于乙的观察" in encode(last), opinion)
            self.assertNotIn("属于乙的观察", encode(last[1:]))

    def test_revocation_during_generation_invalidates_the_entire_blind_batch(self):
        self.start("round")
        self.finish()
        item = self.record()
        self.go.clear()
        self.block = 6
        self.start()
        self.assertTrue(self.started.wait(3))
        self.ws.bonds(dict(agent="Beta", action="forget", id=item["id"], rev=item["rev"]), writing=True)
        after = self.finish()
        self.assertEqual([m["body"] for m in after["items"]][1:], ["公开7", "公开8", "公开9"])
        self.assertNotIn(item["body"], encode(self.calls[6:]))
        self.assertIn(item["body"], encode(self.calls[3:6]))

    def test_revising_an_event_clears_group_preview_and_rejects_late_updates(self):
        self.start("round")
        self.finish()
        item = self.record()
        self.go.clear()
        self.block = 4
        topic = self.start("round", rounds=None, budget=1)
        self.assertTrue(self.started.wait(3))
        key = ("room", topic, "")
        self.assertEqual(self.ws.live.current[key]["text"], "公开4")
        self.ws.bonds(dict(agent="Beta", action="revise", body="更新后的约定",
                           id=item["id"], rev=item["rev"]), writing=True)
        self.assertNotIn(key, self.ws.live.current)
        self.callbacks[-1]("过时的草稿")
        self.assertNotIn(key, self.ws.live.current)
        self.assertEqual([m["body"] for m in self.finish()["items"]], ["制定行动计划", "公开5"])
        self.assertFalse(self.ws._preview_sources)

    def test_forgetting_an_event_clears_private_preview_and_a_late_fragment_stays_hidden(self):
        self.start("round")
        self.finish()
        item = self.record()
        started, finish = Event(), Event()
        calls = []
        def model(messages, tools):
            calls.append(messages)
            if len(calls) == 1:
                model.on_text("私聊草稿")
                started.set()
                finish.wait(5)
            return dict(name="finish", arguments=dict(answer=f"回答{len(calls)}", progress="完成", next_step="停止"))
        with patch("server.model_for", return_value=model):
            try:
                self.ws.send("Beta", 0, "回想一下", "unique")
                self.assertTrue(started.wait(3))
                key = ("chat", 1, "Beta")
                self.assertEqual(self.ws.live.current[key]["text"], "私聊草稿")
                self.ws.bonds(dict(agent="C", action="forget", id=item["id"], rev=item["rev"]), writing=True)
                model.on_text("过期补充")
                self.assertNotIn(key, self.ws.live.current)
            finally:
                finish.set()
                for _ in range(500):
                    with self.ws.lock:
                        if not self.ws.running:
                            break
                    Event().wait(.01)
        self.assertFalse(self.ws.running)
        self.assertFalse(self.ws._preview_sources)
        self.assertEqual(self.ws.state("Beta", 1, "chat")["items"][-1]["body"], "回答2")

    def test_personal_impression_cannot_be_pasted_into_a_group_note_or_public_post(self):
        private = "对方常常选错备选项"
        self.args[2] = dict(impression_of="Alpha", impression=private, card_note="我的观察：" + private)
        self.start("round")
        self.finish()
        self.assertEqual(self.ws.bonds({"agent": "Beta"})["items"][0]["body"], private)
        self.args[4] = dict(card_note=private)
        self.start("round", members=["Beta", "Alpha"], rounds=None, budget=1)
        self.finish()
        self.assertNotIn("公开4", self.previews)
        with self.ws.conn() as c:
            self.assertFalse(c.execute("SELECT 1 FROM notes WHERE body LIKE ?", ("%"+private+"%",)).fetchone())
        posted = iter([dict(name="post", arguments=dict(body="复制：" + private)),
                       dict(name="finish", arguments=dict(answer="仅自己保留", progress="完成", next_step="停止"))])
        board = Board(self.ws.db, "Beta", self.ws.profiles)
        self.assertEqual(run_turn(board, "检查看法", lambda *_: next(posted)), "仅自己保留")
        with self.ws.conn() as c:
            self.assertFalse(c.execute("SELECT 1 FROM posts").fetchone())

    def test_personal_impression_echo_is_not_broadcast_as_speech(self):
        private = "这只是我个人的印象"
        self.args[2] = dict(impression_of="Alpha", impression=private)
        self.start("round")
        self.finish()
        self.args[4] = dict(text=private)
        self.start("round", members=["Beta", "Alpha"], rounds=None, budget=1)
        after = self.finish()
        self.assertEqual(after["room"]["status"], "paused")
        self.assertNotIn(private, encode(after))
        self.assertNotIn(private, encode(self.previews))

    def test_private_finish_rechecks_a_removed_event_before_publication(self):
        self.start("round")
        self.finish()
        item = self.record()
        calls = []
        def decide(messages, tools):
            calls.append(messages)
            if len(calls) == 1:
                self.ws.bonds(dict(agent="C", action="forget", id=item["id"], rev=item["rev"]), writing=True)
            return dict(name="finish", arguments=dict(answer=f"回答{len(calls)}", progress="完成", next_step="停止"))
        board = Board(self.ws.db, "Beta", self.ws.profiles)
        self.assertEqual(run_turn(board, "回想一下", decide), "回答2")
        self.assertNotIn(item["body"], calls[0][0]["content"])
        self.assertIn(item["body"], calls[0][1]["content"])
        self.assertNotIn(item["body"], encode(calls[1]))
