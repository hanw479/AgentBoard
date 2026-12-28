"""Old strategy notebooks are sealed. Only backup verification still reads them."""
from email.message import Message
from io import BytesIO
import json
import sqlite3
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from game_archive import MissingTableExtension, read_room, ROOM_COLUMNS
from game_registry import GAMES
from online import PlayerHandler
from test_legacy_tables import (MARKER, SIZES, TEAM, insert_room, old_deal,
                                sample_key, seed_notebook)
import wolf_memory


class LessonVersions(unittest.TestCase):
    def database(self):
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        c.execute("""CREATE TABLE wolf_rooms(id INTEGER PRIMARY KEY, created TEXT,
            size INTEGER, status TEXT, result TEXT, data TEXT, game_type TEXT)""")
        return c

    def verify(self, c, profiles=TEAM):
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return wolf_memory.verify_rooms(c, tables, profiles)

    def test_fresh_database_never_queries_or_installs_a_notebook(self):
        c = self.database()
        statements = []
        c.set_trace_callback(statements.append)
        c.execute("PRAGMA query_only=ON")
        self.assertEqual(self.verify(c), (0, []))
        self.assertNotIn("wolf_lesson", "".join(statements))
        for name in ("SCHEMA", "recall", "settle", "edit", "notebook"):
            self.assertFalse(hasattr(wolf_memory, name))

    def test_read_only_verification_keeps_legacy_and_versioned_text_verbatim(self):
        for versions in (False, True):
            c = self.database()
            for kind in SIZES:
                seed_notebook(c, kind, versions=versions)
            c.commit()
            before = list(c.iterdump())
            c.execute("PRAGMA query_only=ON")
            for _ in range(2):
                self.assertEqual(self.verify(c), (6, []))
                self.assertEqual(list(c.iterdump()), before)
            self.assertFalse(c.in_transaction)

    def test_only_the_original_seat_and_first_revision_prove_a_settled_strategy(self):
        for kind in SIZES:
            with self.subTest(kind=kind):
                c = self.database()
                first, second, key = seed_notebook(c, kind)
                self.assertEqual(self.verify(c), (2, []))
                for room, owner in ((second, key), (first, sample_key(kind, "Alpha", 2)),
                                    (first, sample_key(kind, "Beta")), (first, key[:-1]), (77, key)):
                    c.execute("UPDATE wolf_lessons SET room=?,instance=?", (room, owner))
                    with self.assertRaises(ValueError) as exc:
                        self.verify(c)
                    self.assertNotIn(key, str(exc.exception))
                    self.assertNotIn(MARKER, str(exc.exception))
                c.execute("UPDATE wolf_lessons SET room=?,instance=?", (first, key))
                c.execute("UPDATE wolf_lesson_versions SET body='伪造原文' WHERE version=1")
                self.assertRaises(ValueError, self.verify, c)
                c.execute("DELETE FROM wolf_lesson_versions WHERE version=1")
                self.assertRaises(ValueError, self.verify, c)

    def test_edited_pre_version_baseline_is_preserved_without_guessing_its_old_text(self):
        c = self.database()
        seed_notebook(c, "beacon", versions=False)
        c.execute("UPDATE wolf_lessons SET body='迁移前修订', edited='t2'")
        self.assertEqual(self.verify(c), (2, []))
        c.execute("UPDATE wolf_lessons SET source='host'")
        self.assertRaises(ValueError, self.verify, c)
        c.execute("UPDATE wolf_lessons SET room=NULL")
        self.assertEqual(self.verify(c), (2, []))
        c.execute("UPDATE wolf_lessons SET source='unexpected'")
        self.assertRaises(ValueError, self.verify, c)

    def test_a_broken_room_is_isolated_without_activating_its_notebook(self):
        c = self.database()
        first, _, _ = seed_notebook(c, "wolf")
        c.execute("UPDATE wolf_rooms SET data=? WHERE id=?", (MARKER, first))
        self.assertEqual(self.verify(c), (2, [first]))
        self.assertEqual(c.execute("SELECT count(*) FROM wolf_lessons").fetchone()[0], 1)
        c.execute("DELETE FROM wolf_rooms WHERE id=?", (first,))
        self.assertRaises(ValueError, self.verify, c)

    def test_missing_extension_is_a_recoverable_dependency_not_a_damaged_room(self):
        c = self.database()
        data = old_deal("beacon")
        for p in data["players"]:
            p.update(agent="Former", instance=f"b_dragon{p['id']:02d}")
        c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                     VALUES(2,'playing','',?,'beacon')""", (json.dumps(data),))
        with patch("legacy_tables.local", None), self.assertRaises(MissingTableExtension) as exc:
            self.verify(c)
        self.assertIn("本机扩展", str(exc.exception))
        self.assertNotIn("Former", str(exc.exception))
        self.assertNotIn(MARKER, str(exc.exception))

    def test_mixed_database_keeps_old_notes_out_of_new_games_and_guest_views(self):
        c = self.database()
        first, _, _ = seed_notebook(c, "beacon")
        before = [tuple(r) for r in c.execute("SELECT * FROM wolf_lesson_versions")]
        old = read_room(c.execute(f"SELECT {ROOM_COLUMNS} FROM wolf_rooms WHERE id=?", (first,)).fetchone())
        for god in (False, True):
            self.assertNotIn(MARKER, json.dumps(old.view(god), ensure_ascii=False))
        table = GAMES["beacon"].create([dict(name="甲", agent="Alpha"), dict(name="乙", agent=None, peer="p")], {})
        table_id = insert_room(c, table)
        self.assertEqual(self.verify(c), (3, []))
        self.assertNotIn(MARKER, json.dumps(table.prompt(), ensure_ascii=False))
        self.assertNotIn(MARKER, json.dumps(table.view(peer="p"), ensure_ascii=False))
        self.assertEqual([tuple(r) for r in c.execute("SELECT * FROM wolf_lesson_versions")], before)
        c.execute("UPDATE wolf_lessons SET room=?", (table_id,))
        self.assertRaises(ValueError, self.verify, c)

    def test_legacy_column_set_requires_no_schema_changes(self):
        c = self.database()
        seed_notebook(c, "wolf")
        c.execute("ALTER TABLE wolf_rooms DROP COLUMN game_type")
        c.execute("PRAGMA query_only=ON")
        self.assertEqual(self.verify(c), (2, []))
        self.assertRaises(ValueError, self.verify, c, {"Beta": {}})

    def test_guest_http_route_cannot_read_or_rewrite_version_history(self):
        c = self.database()
        _, _, key = seed_notebook(c, "wolf")
        before = list(c.iterdump())
        guest = object.__new__(PlayerHandler)
        gateway = SimpleNamespace(phase="ready", origin="https://guest.example",
                                  ws=SimpleNamespace(lock=threading.RLock()))
        guest.server = gateway.http = SimpleNamespace(gateway=gateway, network=False)
        guest.headers = Message()
        guest.headers["Host"] = "guest.example"
        guest.headers["Origin"] = gateway.origin
        guest.headers["Content-Type"] = "application/json"
        guest.path = "/api/cast"
        guest.reply = lambda data, status: (data, status)
        for action in ("history", "undo", "source", "forget", "edit", "add"):
            body = json.dumps(dict(action=action, instance=key, id=1, version=2, target_version=1)).encode()
            guest.rfile = BytesIO(body)
            del guest.headers["Content-Length"]
            guest.headers["Content-Length"] = str(len(body))
            self.assertEqual(guest.do_POST(), ({}, 404))
        self.assertEqual(list(c.iterdump()), before)

    def test_unreadable_old_text_fails_closed_with_a_safe_message(self):
        c = self.database()
        seed_notebook(c, "millions")
        c.execute("""UPDATE wolf_lesson_versions SET body=CAST(? AS TEXT) WHERE version=1""",
                  (b"synthetic-note-contents-\xff",))
        with self.assertRaises(ValueError) as exc:
            self.verify(c)
        self.assertNotIn("synthetic-note-contents", str(exc.exception))
        self.assertIn("备份", str(exc.exception))

    def test_a_versions_table_without_its_archive_is_not_a_fresh_database(self):
        c = self.database()
        c.execute("CREATE TABLE wolf_lesson_versions(lesson INTEGER,version INTEGER)")
        self.assertRaises(ValueError, self.verify, c)
