"""AP1 projections with only temporary profiles, public lines and synthetic seats."""
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bonds
import experiences
import growth
import member_context as context
import room_presence
import room_turns
from board import Board, encode
from server import Workspace


class MemberContextTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "profiles.json"
        self.profiles = {
            k: dict(name="同伴" if k in "AB" else "旁人", model="same-model", task_tools=["claim"],
                    personality=f"性格{k}", style=f"语气{k}", role=f"定位{k}", enabled=k != "D",
                    connection="本机连接", instructions="私聊指令", mission="私聊目标", limits="私聊边界")
            for k in "ABCD"}
        path.write_text(encode(self.profiles), encoding="utf8")
        self.ws = Workspace(path.with_suffix(".db"), path)
        self.board = Board(self.ws.db, "A", path)
        self.c = sqlite3.connect(self.ws.db)
        self.addCleanup(self.c.close)
        self.c.row_factory = sqlite3.Row
        self.c.execute("BEGIN IMMEDIATE")

    def prepare(self, members="AB", agent="A", scene="game", restricted=False, impressions=False, **kwargs):
        return context.prepare(self.c, self.profiles, agent, list(members), scene=scene,
                               restricted=restricted, impressions=impressions, **kwargs)

    def current(self, prepared, members="AB", restricted=False, impressions=False, **kwargs):
        return context.current(self.c, self.profiles, prepared, list(members),
                               restricted=restricted, impressions=impressions, **kwargs)

    def note(self, key, body, scope="shared", agent="A", writer="user"):
        self.c.execute("INSERT INTO notes VALUES(?,?,?,?,1,CURRENT_TIMESTAMP)",
                       (agent, key, body, "来源不应发送"))
        self.c.execute("INSERT INTO card_meta VALUES(?,?,?,?)", (agent, key, scope, writer))

    def topic(self, members, *, active=None):
        topic = self.c.execute("""INSERT INTO discussions(title,status,speaker,budget)
                                  VALUES('话题','ended','A',6)""").lastrowid
        room_turns.save(self.c, topic, list(members), "free" if active else "round")
        if active:
            room_presence.Presence(list(active)).save(self.c, topic)
        return topic

    def reflect(self, body, *targets, members="AB", active=None, field="memory"):
        topic = self.topic(members, active=active)
        present = room_presence.snapshot(list(active) if active else None)
        line = self.c.execute("""INSERT INTO discussion_lines(topic,author,body,present)
                                 VALUES(?,'A','公开发言',?)""", (topic, present)).lastrowid
        editable = dict(self.c.execute("SELECT key,rev FROM notes WHERE agent='A' AND body IS NOT NULL"))
        growth.apply(self.board, self.c, dict(id=topic, targets=list(targets), card_note=body,
                                             editable=editable, card_field=field), line)
        return growth.history(self.c, agent="A")["items"][0]

    def test_directory_and_identity_do_not_disclose_profiles_or_uploaded_images(self):
        self.c.execute("INSERT INTO avatars VALUES('A','v2',?)", (b"owner-only",))
        self.c.execute("INSERT INTO avatars VALUES('D','v3',?)", (b"disabled",))
        self.assertEqual(context.directory(self.c, self.profiles), [
            {"id": "A", "name": "同伴", "avatar": "v2", "enabled": True},
            {"id": "B", "name": "同伴", "avatar": "", "enabled": True},
            {"id": "C", "name": "旁人", "avatar": "", "enabled": True}])
        self.note("甲", "甲的公开设定")
        self.note("乙", "乙的公开设定", agent="B")
        for agent, own, other in (("A", "甲", "乙"), ("B", "乙", "甲")):
            p = self.prepare(agent=agent)
            self.assertIsInstance(p.identity, str)
            for field in ("name", "role", "personality", "style"):
                self.assertIn(self.profiles[agent][field], p.identity)
            self.assertIn(own + "的公开设定", encode(p.data))
            self.assertNotIn(own + "的公开设定", p.identity)
            for excluded in (other + "的公开设定", "来源不应发送", "私聊", "claim", "same-model",
                             "本机连接", "旁人", "owner-only", "性格" + ("A" if agent == "B" else "B")):
                self.assertNotIn(excluded, p.identity + encode(p.data))
        self.profiles["A"]["name"] = "改名"
        self.assertIn("改名", self.prepare().identity)
        self.assertIn("甲的公开设定", encode(self.prepare().data))

    def test_invalid_members_and_options_never_fall_back_to_another_person(self):
        for members in ("", "ABX", "AD", "BC", "AAB"):
            with self.subTest(members=members), self.assertRaises(ValueError):
                self.prepare(members)
        for kwargs in (dict(scene="private"), dict(restricted=0), dict(impressions="false")):
            with self.assertRaises(ValueError):
                self.prepare(**kwargs)

    def test_only_authorized_fields_cross_scenes_and_filters_precede_limits(self):
        self.note("公开", "共享设定")
        for i, (scope, writer) in enumerate((("private", "user"), ("recall", "agent"), ("self", "agent"),
                                             ("shared", "agent"), ("trait", "user"), ("group_self", "agent"))):
            self.note(f"禁止{i}", f"禁止{i}", scope, writer=writer)
        self.reflect("授权性格", field="personality")
        for i in range(5):
            self.reflect(f"允许经验{i}")
        for i in range(4):
            self.reflect(f"禁止经验{i}", members="AC")
        for scene in ("game", "interview"):
            data = encode(self.prepare(scene=scene).data)
            self.assertNotIn("禁止", data)
            self.assertIn("共享设定", data)
            self.assertIn("授权性格", data)
            self.assertIn("允许经验4", data)
            self.assertEqual(data.count("允许经验"), 3)

    def test_sparse_public_seat_labels_follow_the_original_table_despite_renames(self):
        owner, peer = "actor-internal", "peer-internal"
        self.profiles[owner] = dict(self.profiles["A"])
        self.profiles[peer] = dict(self.profiles["B"])
        members = [owner, peer]
        topic = self.c.execute("""INSERT INTO discussions(title,status,speaker,budget)
                                  VALUES('话题','ended',?,6)""", (owner,)).lastrowid
        room_turns.save(self.c, topic, members, "round")
        line = self.c.execute("INSERT INTO discussion_lines(topic,author,body) VALUES(?,?,?)",
                              (topic, owner, "公开发言")).lastrowid
        experiences.change(self.c, self.profiles, dict(action="save", source="room", agent=owner,
                           origin={"topic": topic, "line": line}, kind="impression", peer=peer, body="耐心听完"))
        labels = {owner: "2 号 · 同伴", peer: "12 号 · 同伴"}
        old = self.prepare(members, owner, impressions=True)
        self.assertEqual(old.data["shared_history"][0]["peer"], "同伴")
        self.assertTrue(self.current(old, members, impressions=True))
        original = self.prepare(members, owner, impressions=True, seat_labels=labels)
        self.assertEqual(original.data["shared_history"][0]["peer"], "12 号 · 同伴")
        self.profiles[peer]["name"] = "新称呼"
        self.assertFalse(self.current(original, members, impressions=True, seat_labels=labels))
        refreshed = self.prepare(members, owner, impressions=True, seat_labels=labels)
        self.assertEqual(refreshed.data, original.data)
        for private in (owner, peer, "新称呼"):
            self.assertNotIn(private, refreshed.identity + encode(refreshed.data))
        self.assertTrue(self.current(refreshed, members, impressions=True, seat_labels=labels))
        self.assertFalse(self.current(refreshed, members, impressions=True))
        changed = {**labels, peer: "4 号 · 同伴"}
        self.assertFalse(self.current(refreshed, members, impressions=True, seat_labels=changed))
        self.assertFalse(self.prepare(members, owner, seat_labels=labels).data)
        for bad in ([], {}, {owner: labels[owner]}, {**labels, "extra": "1 号 · 甲"},
                    *({**labels, peer: label} for label in ("", None, "2 号 · 另一个", "13 号 · 同伴",
                                                           "0 号 · 错误", peer, "3 号 ·  ", "1 号 · 多\n行"))):
            with self.subTest(labels=bad):
                with self.assertRaises(ValueError):
                    self.prepare(members, owner, impressions=True, seat_labels=bad)
                self.assertFalse(self.current(refreshed, members, impressions=True, seat_labels=bad))

    def test_many_hidden_origins_are_filtered_in_batches_before_card_and_interview_limits(self):
        for i in range(11):
            self.reflect(f"获准{i}")
        free = self.topic("ABC", active="AC")
        for i in range(500):
            dynamic = i % 2 == 0
            topic = free if dynamic else self.topic("AC")
            present = room_presence.snapshot(["A", "C"]) if dynamic else None
            line = self.c.execute("""INSERT INTO discussion_lines(topic,author,body,present)
                                     VALUES(?,'A','公开发言',?)""", (topic, present)).lastrowid
            growth.apply(self.board, self.c, dict(id=topic, card_note=f"受限{i}"), line)
        calls = []
        self.c.set_trace_callback(calls.append)
        try:
            game = self.prepare()
            self.assertEqual([n["body"] for n in game.data["role_card"]], ["获准10", "获准9", "获准8"])
            self.assertLess(len(calls), 100)
            calls.clear()
            turn = {"review": True}
            interview = context.interview_notes(self.c, self.profiles, "A", ["A", "B"], topic=turn)
            self.assertEqual([n["body"] for n in interview["review_notes"]], [f"获准{i}" for i in range(7,-1,-1)])
            self.assertLess(len(calls), 160)
            calls.clear()
            ordinary = context._permission(self.c, "A", ["A", "B"], ordinary=True)
            card = list(context._visible_notes(self.c, "A", ordinary))
            self.assertEqual(card, interview["role_card"])
            self.assertLess(len(calls), 100)
        finally:
            self.c.set_trace_callback(None)

    def test_only_ordinary_rooms_may_use_unlinked_legacy_notes(self):
        if "interview" not in {r[1] for r in self.c.execute("PRAGMA table_info(discussions)")}:
            self.c.execute("ALTER TABLE discussions ADD COLUMN interview INTEGER NOT NULL DEFAULT 0")
        self.note("旧自记", "尚无发言记录", "group_self", writer="agent")
        hidden = self.reflect("缺席", members="AC")
        damaged = self.reflect("损坏的采访")
        self.c.execute("UPDATE discussions SET interview=1 WHERE id=?", (damaged["topic"],))
        self.c.execute("DELETE FROM discussion_lines WHERE id=?", (damaged["line"],))
        allowed = context._permission(self.c, "A", ["A", "B"], ordinary=True)
        card = list(context._visible_notes(self.c, "A", allowed))
        self.assertEqual([n["key"] for n in card], ["旧自记"])
        self.assertTrue(allowed(card[0]))
        self.assertFalse(self.prepare().data)
        self.assertFalse(context.interview_notes(self.c, self.profiles, "A", ["A","B"])["role_card"])
        self.assertFalse(allowed(next(n for n in self.board.card_context(self.c, True) if n["key"] == hidden["key"])))

    def test_candidate_roster_cannot_bypass_whole_topic_or_legacy_pair_checks(self):
        allowed = self.reflect("保留双人旧话题")
        broken = self.reflect("在场记录不全", members="ABC", active="AB")
        self.c.execute("""INSERT INTO discussion_lines(topic,author,body,present)
                          VALUES(?,'A','未受邀回到话题',?)""",
                       (broken["topic"], room_presence.snapshot(["A", "B", "C"])))
        self.assertEqual([r["body"] for r in self.prepare().data["role_card"]], ["保留双人旧话题"])
        self.c.execute("DROP TABLE discussion_rosters")
        self.assertEqual([r["body"] for r in self.prepare().data["role_card"]], ["保留双人旧话题"])
        self.c.execute("INSERT INTO discussion_lines(topic,author,body) VALUES(?,'C','不在双人名单')",
                       (allowed["topic"],))
        self.assertFalse(self.prepare().data)

    def test_full_audience_must_have_seen_every_source_even_after_revision_and_merge(self):
        one = self.reflect("小组原文", members="ABC", active="AB")["key"]
        two = self.reflect("大组原文", members="ABC")["key"]
        self.reflect("小组修订", one, members="ABC")
        self.assertNotIn("小组修订", encode(self.prepare("ABC").data))
        merged = self.reflect("合并后只给两人", one, two, members="ABC")
        p = self.prepare()
        self.assertIn("合并后只给两人", encode(p.data))
        self.assertTrue(self.current(p))
        self.assertTrue(context.copies("转述合并后只给两人", p))
        self.assertNotIn("合并后只给两人", encode(self.prepare("ABC").data))
        self.assertNotIn("合并后只给两人", encode(self.prepare("AC").data))
        growth.undo(self.c, "A", merged["id"])
        self.assertFalse(self.current(p))
        data = encode(self.prepare("ABC").data)
        self.assertIn("大组原文", data)
        self.assertNotIn("小组修订", data)
        self.assertIn("小组修订", encode(self.prepare().data))

    def test_unverifiable_origin_fails_closed_even_when_the_live_note_is_unchanged(self):
        old = self.reflect("旧组")
        second = self.reflect("新组")
        merged = self.reflect("来源依赖", old["key"], second["key"])
        prepared = self.prepare()
        self.assertTrue(self.current(prepared))
        self.c.execute("UPDATE discussion_lines SET author='B' WHERE id=?", (old["line"],))
        self.assertFalse(self.current(prepared))
        self.assertNotIn("来源依赖", encode(self.prepare().data))
        self.c.execute("UPDATE discussion_lines SET author='A' WHERE id=?", (old["line"],))
        self.c.execute("UPDATE card_events SET previous=? WHERE id=?",
                       (encode([{"body": p["body"], "key": p["key"]} for p in merged["previous"]]),
                        merged["id"]))
        self.assertNotIn("来源依赖", encode(self.prepare().data))

    def test_confirmed_experiences_and_personal_opinions_obey_scope_and_revocation(self):
        topic = self.topic("AB")
        line = self.c.execute("""INSERT INTO discussion_lines(topic,author,body) VALUES(?,'A','公开发言')""",
                              (topic,)).lastrowid
        shared = dict(action="save", source="room", origin={"topic": topic, "line": line})
        self.assertFalse(self.prepare().data)
        event = experiences.change(self.c, self.profiles, dict(agent="A", kind="event", body="已确认共同经历", **shared))
        opinion = experiences.change(self.c, self.profiles, dict(agent="A", kind="impression", body="本人对乙的观察",
                                                                 peer="B", **shared))
        experiences.change(self.c, self.profiles, dict(agent="B", kind="impression", body="乙对本人的观察",
                                                      peer="A", **shared))
        self.note("共享", "同场可用")
        p = self.prepare(impressions=True)
        data = encode(p.data)
        self.assertIn("已确认共同经历", data)
        self.assertIn("本人对乙的观察", data)
        self.assertNotIn("乙对本人的观察", data)
        self.assertTrue(context.copies("转发本人对乙的观察", p))
        self.assertFalse(context.copies("别的文字", p))
        q = self.prepare()
        self.assertNotIn("观察", encode(q.data))
        self.assertIn("已确认共同经历", encode(q.data))
        self.assertNotIn("已确认共同经历", encode(self.prepare("ABC", impressions=True).data))
        default = context.prepare(self.c, self.profiles, "A", ["A", "B"], scene="game")
        for limited in (default, self.prepare("A", impressions=True), self.prepare("AAB", restricted=True),
                        self.prepare(scene="social", impressions=True), self.prepare(scene="review", impressions=True)):
            self.assertIn("性格A", limited.identity)
            self.assertEqual(limited.data, {})
        self.assertTrue(self.current(p, impressions=True))
        self.assertFalse(self.current(p, impressions=False))
        bonds.revise(self.c, opinion["id"], 1, "修订后观察")
        self.assertFalse(self.current(p, impressions=True))
        self.assertTrue(self.current(q))
        bonds.forget(self.c, event["id"], 1)
        self.assertFalse(self.current(q))

    def test_interview_rating_and_review_share_one_filtered_audience_and_cursor(self):
        original = self.reflect("窄受众", members="AC")["key"]
        other = self.reflect("大受众", members="ABC")["key"]
        self.reflect("受限合并", original, other, members="ABC")
        for i in range(13):
            self.reflect(f"可用{i}")
            self.reflect(f"受限{i}", members="AC")
        self.note("缺失记录", "受限无来源", "group_self", writer="agent")
        self.note("用户设定", "可用设定")
        rating = context.interview_notes(self.c, self.profiles, "A", ["A", "B"])
        self.assertEqual(rating["review_notes"], [])
        self.assertEqual([n["body"] for n in rating["role_card"]], ["可用设定", "可用12", "可用11", "可用10"])
        turn = {"members": ["A", "B"], "review": True, "cursor": None}
        first = context.interview_notes(self.c, self.profiles, "A", turn["members"], topic=turn)
        self.assertEqual(first["role_card"], rating["role_card"])
        self.assertEqual([n["body"] for n in first["review_notes"]], [f"可用{i}" for i in range(9, 1, -1)])
        second = context.interview_notes(self.c, self.profiles, "A", turn["members"], topic=turn)
        self.assertEqual([n["body"] for n in second["review_notes"]], ["可用1", "可用0"])
        turn["card_inputs"] = {n["key"]: n for n in first["role_card"] + first["review_notes"]}
        self.assertTrue(context.interview_current(self.c, "A", ["A", "B"], turn))
        self.assertFalse(context.interview_current(self.c, "A", ["A", "C"], turn))
        row = first["review_notes"][0]
        self.assertEqual(set(row), {"key", "body", "source", "rev", "writer", "scope"})
        self.c.execute("DELETE FROM card_events WHERE agent='A' AND key=?", (row["key"],))
        self.assertFalse(context.interview_current(self.c, "A", ["A", "B"], turn))
        for names in (["A"], ["A", "D"], ["B", "C"]):
            self.assertRaises(ValueError, context.interview_notes, self.c, self.profiles, "A", names)

    def test_versions_cover_profile_settings_enabled_members_and_shared_note_edits(self):
        self.note("设置", "公开资料")
        p = self.prepare()
        self.assertTrue(self.current(p))
        self.assertFalse(self.current(p, members="ABC"))
        self.assertFalse(self.current(p, restricted=True))
        for agent, changes in (("A", dict(style="新语气")), ("A", dict(model="另一个")),
                               ("B", dict(enabled=False)), ("B", dict(name="新的称呼"))):
            with patch.dict(self.profiles[agent], changes):
                self.assertFalse(self.current(p))
        self.note("私聊", "无关改动", "private")
        self.assertTrue(self.current(p))
        self.c.execute("UPDATE card_meta SET scope='private' WHERE agent='A' AND key='设置'")
        self.assertFalse(self.current(p))

    def confirm(self, **changes):
        params = dict(agent="A", source="game", origin={"room": 17, "round": 2}, body="先说明公开缺口")
        return context.confirm_review(self.c, self.profiles, **{**params, **changes})

    @patch("public_rounds.personal_options", create=True)
    def test_personal_review_has_one_owner_and_one_revisable_forgettable_card_entry(self, options):
        options.return_value = [dict(round=2, witnesses=["A"], body="核实过的公开结算")]
        first = self.confirm()
        options.assert_called_once_with(self.c, self.profiles, 17, "A")
        self.assertEqual(first, dict(key=first["key"], rev=1))
        self.assertEqual(self.c.execute("SELECT count(*) FROM bond_memories").fetchone()[0], 0)
        self.assertNotIn("先说明公开缺口", encode(self.prepare().data))
        self.assertNotIn("先说明公开缺口", encode(self.prepare(agent="B").data))
        item, = self.board.card_context(self.c)
        self.assertEqual((item["scope"], item["body"]), ("self", "先说明公开缺口"))
        self.assertIn("17", item["source"])
        self.assertIn("2", item["source"])
        self.assertRaises(ValueError, self.confirm)
        self.assertEqual(self.confirm(body="改进说明", rev=1), {"key": first["key"], "rev": 2})
        self.assertEqual(len(growth.history(self.c, "A")["items"]), 2)
        self.assertEqual(growth.history(self.c, "B")["items"], [])
        self.c.commit()
        self.ws.memory(dict(action="save", agent="A", key=first["key"], rev=2, body="手写设定"))
        self.assertRaises(ValueError, self.confirm, rev=3)
        self.ws.memory(dict(action="delete", agent="A", key=first["key"], rev=3))
        self.assertFalse(self.board.card_context(self.c))
        self.assertFalse(growth.history(self.c, "A")["items"])

    @patch("public_rounds.personal_options", create=True)
    def test_review_rechecks_source_and_rolls_back_with_its_host(self, options):
        options.return_value = [dict(round=2, witnesses=["A"], body="结算")]
        for params in (dict(agent="B"), dict(agent="D"), dict(source="room"), dict(rev=True),
                       dict(origin={"room": 17, "round": True}), dict(origin={"room": 17, "round": 1}),
                       dict(origin={"room": 17, "round": 2, "witnesses": ["A"]}),
                       dict(body=" "), dict(body="内容"*121)):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.confirm(**params)
        self.assertEqual(self.board.card_context(self.c), [])
        self.confirm()
        self.c.rollback()
        self.assertFalse(self.board.card_context(self.c))
        self.assertEqual(growth.history(self.c, "A")["items"], [])
        self.c.execute("CREATE TEMP TRIGGER ignored BEFORE INSERT ON card_events BEGIN SELECT RAISE(IGNORE); END")
        with self.assertRaises(sqlite3.IntegrityError), self.c:
            self.confirm()
        self.assertFalse(self.board.card_context(self.c))


if __name__ == "__main__":
    unittest.main()
