"""Backups must preserve the same audience, source and pacing after a restart."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import sqlite3
import unittest
from unittest.mock import patch

import backup
import bonds
from board import encode
from server import Workspace


class SocialRecovery(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        path = self.root / "profiles.json"
        self.team = ["Alpha", "Beta", "C", "D"]
        path.write_text(encode({k: dict(name=k, task_tools=[]) for k in self.team}), "utf8")
        self.ws = Workspace(self.root / "project.db", path)

    def create(self):
        return backup.create_local_backup(self.ws.db, self.ws.profiles)

    def test_external_pause_stops_the_rating_batch_and_resume_can_still_decline(self):
        other = Workspace(self.ws.db, self.ws.profiles)
        entered, release = Event(), Event()
        calls = []

        def model(board):
            def decide(messages, tools):
                calls.append((board.me, tools[0]["name"]))
                entered.set()
                release.wait(8)
                return dict(name="rate_interest", arguments=dict(motivation=1))
            return decide

        with patch("discussion.model_for", model):
            topic = self.ws.room.change("send", text="开始", members=self.team[:3], mode="free", budget=1)["topic"]
            try:
                self.assertTrue(entered.wait(4))
                other.room.change("pause", topic)
            finally:
                release.set()
                worker = self.ws.room.worker
                if worker:
                    worker.join(5)
                    self.assertFalse(worker.is_alive())
            self.assertEqual(calls, [("Alpha", "rate_interest")])
            other.room.change("resume", topic)
            worker = other.room.worker
            if worker:
                worker.join(5)
                self.assertFalse(worker.is_alive())
        self.assertEqual(calls[1:], [(member, "rate_interest") for member in self.team[:3]])
        state = other.state("Alpha", topic, "room")
        self.assertEqual((state["room"]["status"], state["room"]["count"]), ("ended", 0))
        self.assertEqual([m["body"] for m in state["items"]], ["开始"])

    def test_late_unlimited_failure_does_not_replace_an_external_pause_with_a_retry(self):
        other = Workspace(self.ws.db, self.ws.profiles)
        entered, release = Event(), Event()

        def fail(*args):
            entered.set()
            release.wait(8)
            raise RuntimeError("旧请求失败")

        with patch("discussion.model_for", return_value=fail):
            topic = self.ws.room.change("send", text="话题", unlimited=True)["topic"]
            worker = self.ws.room.worker
            try:
                self.assertTrue(entered.wait(4))
                other.room.change("pause", topic)
                release.set()
                worker.join(3)
                self.assertFalse(worker.is_alive())
                room = other.state("Alpha", topic, "room")["room"]
                self.assertEqual((room["status"], room["reason"]), ("paused", "已暂停"))
            finally:
                release.set()
                self.ws.room.cancel.set()
                worker.join(6)

    def test_silently_ignored_retry_write_pauses_instead_of_calling_again(self):
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER skip_retry BEFORE UPDATE OF reason ON discussions
                         WHEN NEW.reason LIKE '%自动重试%' BEGIN SELECT RAISE(IGNORE); END""")
        calls = []

        def reply(*args):
            calls.append(True)
            if len(calls) == 1:
                raise RuntimeError("离线中断")
            return dict(name="speak", arguments=dict(text="不应再尝试", done=True))

        with patch("discussion.model_for", return_value=reply):
            topic = self.ws.room.change("send", text="话题", unlimited=True)["topic"]
            worker = self.ws.room.worker
            if worker:
                worker.join(5)
                self.assertFalse(worker.is_alive())
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.ws.state("Alpha", topic, "room")["room"]["status"], "paused")

    def open(self, members=None, fail=False):
        def speak(board):
            def model(messages, tools):
                if fail:
                    raise ValueError("离线中断")
                args = dict(text="公开回复", done=True)
                if board.me == "C":
                    args.update(impression_of="Alpha", impression="仅个人持有")
                return dict(name="speak", arguments=args)
            return model
        with patch("discussion.model_for", speak):
            topic = self.ws.room.change("send", text="一起行动", members=members or self.team[:3], rounds=1)
            thread = self.ws.room.worker
            if thread:
                thread.join(6)
                self.assertFalse(thread.is_alive())
        return topic["topic"]

    @patch("room_turns.DEFAULT_PAIR", ("Alpha", "Beta"))
    def test_legacy_backup_has_no_roster_marker_or_bond_tables(self):
        with self.ws.conn() as c:
            for table in ("bond_witnesses", "bond_memories", "discussion_rosters", "discussion_passes"):
                c.execute(f"DROP TABLE {table}")
            c.execute("ALTER TABLE discussions DROP COLUMN roster_kind")
            c.execute("""INSERT INTO discussions(id,title,status,speaker,budget)
                         VALUES(1,'早期','ended','Alpha',2),(2,'后期','paused','C',4)""")
            c.execute("INSERT INTO discussion_pairs VALUES(2, 'C', 'D')")
        self.assertTrue(self.create()["verified"])
        after = Workspace(self.ws.db, self.ws.profiles)
        self.assertEqual(after.state("C", 1, "room")["room"]["members"], self.team[:2])
        self.assertEqual(after.state("C", 2, "room")["room"]["members"], self.team[2:])
        self.assertFalse(after.state("C", 0, "card")["bonds"]["items"])
        self.assertTrue(self.create()["verified"])

    def test_failed_pair_migration_rolls_back_the_column_and_retries_on_restart(self):
        with self.ws.conn() as c:
            c.execute("ALTER TABLE discussions DROP COLUMN roster_kind")
            c.execute("INSERT INTO discussions(title,status,speaker,budget) VALUES('旧搭档','paused','C',4)")
            c.execute("INSERT INTO discussion_pairs VALUES(1,'C','D')")
            c.execute("""CREATE TRIGGER fail_upgrade BEFORE UPDATE ON discussions
                          BEGIN SELECT RAISE(ABORT,'fail backfill'); END""")
        self.assertRaises(sqlite3.IntegrityError, Workspace, self.ws.db, self.ws.profiles)
        with self.ws.conn() as c:
            self.assertNotIn("roster_kind", [r[1] for r in c.execute("PRAGMA table_info(discussions)")])
            c.execute("DROP TRIGGER fail_upgrade")
            c.execute("""CREATE TRIGGER skip_upgrade BEFORE UPDATE ON discussions
                          BEGIN SELECT RAISE(IGNORE); END""")
        self.assertRaises(ValueError, Workspace, self.ws.db, self.ws.profiles)
        with self.ws.conn() as c:
            self.assertNotIn("roster_kind", [r[1] for r in c.execute("PRAGMA table_info(discussions)")])
            c.execute("DROP TRIGGER skip_upgrade")
        restarted = Workspace(self.ws.db, self.ws.profiles)
        self.assertEqual(restarted.state("C", 1, "room")["room"]["members"], ["C", "D"])
        with restarted.conn() as c:
            self.assertEqual(c.execute("SELECT roster_kind FROM discussions").fetchone()[0], "pair")
            c.execute("DELETE FROM discussion_pairs")
        self.assertRaises(ValueError, restarted.room.change, "resume", 1)

    def test_a_bad_latest_roster_does_not_prevent_reading_old_topics_or_starting_another(self):
        first = self.open()
        bad = self.open(fail=True)
        with self.ws.conn() as c:
            c.execute("UPDATE discussion_rosters SET members='invalid' WHERE topic=?", (bad,))
        page = self.ws.state("C", first, "room")
        self.assertEqual(page["room"]["members"], self.team[:3])
        self.assertTrue(page["latest"]["invalid_roster"])
        self.assertFalse(page["latest"]["members"])
        self.assertRaises(ValueError, self.ws.room.change, "resume", bad)
        self.ws.room.change("stop", bad)
        self.assertGreater(self.open(), bad)

    def test_a_lost_roster_before_the_first_speech_never_defaults_to_a_different_pair(self):
        topic = self.open([self.team[0], "C", "D"], fail=True)
        with self.ws.conn() as c:
            c.execute("DELETE FROM discussion_rosters")
        with self.assertRaises(ValueError):
            self.ws.room.change("resume", topic)
        with self.assertRaises(ValueError):
            self.ws.bonds(dict(agent="Beta", action="save", source="room", kind="event",
                               origin=dict(topic=topic, line=1), body="不应写入"), writing=True)
        self.assertRaises(backup.BackupError, self.create)
        with self.ws.conn() as c:
            c.execute("DROP TABLE discussion_rosters")
        self.assertRaises(backup.BackupError, self.create)
        self.assertIsNone(self.ws.room.worker)

    def test_conflicting_rows_and_without_primary_key_are_rejected(self):
        topic = self.open()
        with self.ws.conn() as c:
            c.executescript("""
              ALTER TABLE discussion_rosters RENAME TO old_rosters;
              CREATE TABLE discussion_rosters(topic INTEGER REFERENCES discussions(id), members TEXT, mode TEXT);
              INSERT INTO discussion_rosters SELECT * FROM old_rosters;
              INSERT INTO discussion_rosters SELECT * FROM old_rosters;""")
        self.assertRaises(backup.BackupError, self.create)
        self.assertRaises(ValueError, self.ws.room.change, "resume", topic)

    def test_lost_silent_turn_cannot_be_filled_by_an_older_public_line(self):
        topic = self.open()
        def silent(board):
            def speak(messages, tools):
                return dict(name="speak", arguments=dict(text="", done=True))
            return speak
        with patch("discussion.model_for", silent):
            self.ws.room.change("resume", topic, rounds=1)
            worker = self.ws.room.worker
            if worker:
                worker.join(5)
                self.assertFalse(worker.is_alive())
        self.assertTrue(self.create()["verified"])
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM discussion_passes").fetchone()[0], 3)
            c.execute("DELETE FROM discussion_passes WHERE turn=3")
        self.assertRaises(backup.BackupError, self.create)
        self.assertRaises(ValueError, self.ws.room.change, "resume", topic)
        self.assertIsNone(self.ws.room.worker)

    def test_corrupt_state_cannot_exceed_a_previously_saved_budget(self):
        topic = self.open()
        for change in ("count=4", "budget=-1", "status='invalid'", "generation=-1",
                       "status='paused',ready=0", "count=5,budget=9", "ready=4"):
            with self.subTest(change=change):
                with self.ws.conn() as c:
                    c.execute("UPDATE discussions SET count=3,budget=3,ready=3,status='ended',generation=4")
                    c.execute("UPDATE discussions SET " + change)
                self.assertRaises(backup.BackupError, self.create)
                self.assertRaises(ValueError, self.ws.room.change, "resume", topic)
                self.assertIsNone(self.ws.room.worker)

    def test_round_trip_and_tampered_origins_and_audiences(self):
        topic = self.open()
        saved = self.ws.bonds(dict(agent="C", action="save", source="room", kind="event",
                             origin=dict(topic=topic, line=1), body="三人共同经历"), writing=True)
        result = self.create()
        self.assertTrue(result["verified"])
        target = self.root / "restored"
        backup.restore_backup(self.root / "backups" / result["id"], target)
        recovered = Workspace(target / "project.db", target / "profiles.json")
        self.assertEqual(recovered.state("C", 0, "room")["room"]["members"], self.team[:3])
        with recovered.conn() as c:
            self.assertEqual(bonds.get(c, saved["id"]), saved)
            self.assertEqual([r["kind"] for r in bonds.context(c, "C")], ["event", "impression"])
            self.assertEqual([r["kind"] for r in bonds.context(c, "Beta")], ["event"])
            self.assertFalse(bonds.context(c, "D"))
        with self.ws.conn() as c:
            c.execute("UPDATE bond_witnesses SET agent='D' WHERE memory=? AND agent='C'", (saved["id"],))
        self.assertRaises(backup.BackupError, self.create)
        with self.ws.conn() as c:
            c.execute("UPDATE bond_witnesses SET agent='C' WHERE agent='D'")
            c.execute("UPDATE bond_memories SET origin_item=2 WHERE kind='impression'")
        self.assertRaises(backup.BackupError, self.create)
        with self.ws.conn() as c:
            c.execute("UPDATE bond_memories SET origin_item=4 WHERE kind='impression'")
            c.execute("DELETE FROM discussion_lines WHERE id=1")
        self.assertRaises(backup.BackupError, self.create)
