"""Offline workspaces may choose their own IDs without inheriting someone else's history."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import backup
from board import Board, encode, first_agent
from server import Workspace


class MemberDefaults(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profiles = self.root / "profiles.json"
        self.team = {"disabled": dict(name="停用", enabled=False, task_tools=[]),
                     "member-b": dict(name="甲", task_tools=[]),
                     "自定义": dict(name="乙", task_tools=[])}
        self.profiles.write_text(encode(self.team), "utf8")
        self.ws = Workspace(self.root / "project.db", self.profiles)

    def test_default_is_explicit_in_the_response_and_skips_disabled_profiles(self):
        self.assertEqual(first_agent(self.team), "member-b")
        for view in ("chat", "room", "card", "games"):
            self.assertEqual(self.ws.state(None, 0, view)["agent"], "member-b")
        self.assertEqual(self.ws.state("自定义", 0, "chat")["agent"], "自定义")
        with self.assertRaisesRegex(ValueError, "未知成员"):
            self.ws.state("unlisted", 0, "chat")

    def test_new_group_uses_enabled_members_and_persists_that_choice(self):
        with patch("threading.Thread.start"):
            self.ws.room.change("send", text="离线样例")
        self.assertEqual(self.ws.state(None, 0, "room")["room"]["members"], ["member-b", "自定义"])
        self.profiles.write_text(encode(dict(reversed(self.team.items()))), "utf8")
        reopened = Workspace(self.ws.db, self.profiles)
        state = reopened.state(None, 0, "room")
        self.assertEqual(state["agent"], "自定义")
        self.assertEqual(state["room"]["members"], ["member-b", "自定义"])

    def test_custom_ids_survive_a_backup_and_require_one_enabled_profile(self):
        saved = self.ws.backup(dict(action="create", agent="member-b"))
        self.assertTrue(saved["verified"])
        self.assertTrue(self.ws.backup(dict(action="trial", agent="自定义", id=saved["id"]))["verified"])
        self.profiles.write_text(encode({"a": dict(task_tools=[], enabled=False)}), "utf8")
        with self.assertRaises(ValueError):
            Workspace(self.root / "never.db", self.profiles)
        self.assertFalse((self.root / "never.db").exists())
        with self.assertRaises(backup.BackupError):
            backup._profiles(self.profiles)

    def test_settings_only_save_leaves_custom_card_and_other_members_untouched(self):
        for extra in ({}, {"instructions": "手写卡片"}):
            self.team["自定义"] = dict(name="乙", task_tools=[], provider="openai",
                                    connection="demo", model="demo", steps=5, timeout=60, **extra)
            self.profiles.write_text(encode(self.team), "utf8")
            self.ws.save("自定义", dict(model="demo", task_tools=[], steps=5, timeout=90))
            self.team["自定义"]["timeout"] = 90
            self.assertEqual(self.ws.config(), self.team)

    def test_invalid_explicit_first_never_selects_the_default(self):
        with patch("threading.Thread.start") as start:
            for value in (False, 0, None, [], {}, " "):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    self.ws.room.change("send", text="离线样例", first=value)
            start.assert_not_called()
            self.ws.room.change("send", text="离线样例", first="")
        self.assertEqual(self.ws.state(None, 0, "room")["room"]["members"], ["member-b", "自定义"])

    def test_ambiguous_profiles_cannot_be_saved_or_used_by_a_different_entry_point(self):
        for data in ('{"a":{"name":"旧名","name":"新名","task_tools":[]}}',
                     '{"a":{"name":"旧名"},"a":{"name":"新名","task_tools":[]}}',
                     '{"我":{"name":"保留名","task_tools":[]}}'):
            with self.subTest(data=data):
                self.profiles.write_bytes(data.encode())
                with self.assertRaises(ValueError):
                    self.ws.config()
                with self.assertRaises(ValueError):
                    self.ws.save("a", dict(model="demo", task_tools=[], steps=5, timeout=90))
                with self.assertRaises(ValueError):
                    Board(self.ws.db, "a", self.profiles)
                with self.assertRaises(backup.BackupError):
                    backup._profiles(self.profiles)
                self.assertEqual(self.profiles.read_bytes(), data.encode())

    def test_empty_and_ambiguous_ids_do_not_route_by_accident(self):
        for data in ({}, [], {"": {}}, {"我": {}}, {" x ": {}}, {"x": {"enabled": 1}}, {"a": None}, {"a": {}, "b": []}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                first_agent(data)

    def test_missing_legacy_roster_never_labels_unrelated_speakers_as_example_members(self):
        with self.ws.conn() as c:
            topic = c.execute("INSERT INTO discussions(title,status,speaker,budget,count) "
                              "VALUES('原话题','paused','member-b',4,2)").lastrowid
            c.executemany("INSERT INTO discussion_lines(topic,author,body) VALUES(?,?,?)",
                          [(topic, "member-b", "前一句"), (topic, "自定义", "后一句")])
        for speaker in ("member-b", "Alpha"):
            with self.ws.conn() as c:
                c.execute("UPDATE discussions SET speaker=? WHERE id=?", (speaker, topic))
            data = self.ws.state(None, topic, "room")
            self.assertTrue(data["room"]["invalid_roster"])
            self.assertEqual(data["room"]["members"], [])
            self.assertEqual([m["body"] for m in data["items"]], ["前一句", "后一句"])
        with self.ws.conn() as c:
            c.execute("UPDATE discussions SET speaker='member-b' WHERE id=?", (topic,))
        with patch("room_turns.DEFAULT_PAIR", ("member-b", "自定义")):
            room = self.ws.state(None, topic, "room")["room"]
            self.assertFalse(room.get("invalid_roster"))
            self.assertEqual(room["members"], ["member-b", "自定义"])
