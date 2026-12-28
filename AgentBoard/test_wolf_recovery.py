"""Recover failed Werewolf writes using a private SQLite fixture and synchronous moves."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from board import encode
from server import Workspace
from game_review import transferable
from test_game_catalog import team_of


STRATEGY = "投票前回查原始发言，避免把多人转述当成独立证据。"


class WolfRecovery(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        profiles = root / "profiles.json"
        profiles.write_text(encode(team_of()), "utf8")
        self.ws = Workspace(root / "test.db", profiles)
        self.g = self.ws.games
        for blocker in (patch.object(self.g, "start"), patch("werewolf.RNG.shuffle", lambda deck: None)):
            blocker.start()
            self.addCleanup(blocker.stop)

    def fail_update(self, status):
        # Each Workspace.conn() uses a fresh connection. Only this test file's DB sees the trigger.
        with self.ws.conn() as c:
            c.execute(f"""CREATE TRIGGER fail_write BEFORE UPDATE ON wolf_rooms
                          WHEN NEW.status='{status}' BEGIN SELECT RAISE(ABORT, 'fixture'); END""")

    def allow_update(self):
        with self.ws.conn() as c:
            c.execute("DROP TRIGGER fail_write")

    def saved(self, room):
        with self.ws.conn() as c:
            return json.loads(c.execute("SELECT data FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0])

    def test_final_ballot_retries_in_same_room_without_duplicate_votes(self):
        self.g.change(dict(action="new", seats=list(team_of())[:9]))
        room = self.g.id
        self.g.change(dict(action="finish", room=room))
        self.fail_update("ended")
        ballot = dict(choice="1", second="2")
        with patch("game_service.play", return_value=ballot) as play:
            self.g.loop()
            t = self.g.table
            self.assertEqual(t.status, "scoring")
            self.assertTrue(t.paused)
            self.assertEqual(t.queue[0], ["award", 9])
            self.assertEqual(len(t.ratings), 8)
            self.assertEqual(t.ratings, self.saved(room)["ratings"])
            self.assertTrue(all(set(m) == {"day", "period", "note", "reads"} for m in t.minds.values()))
            self.assertEqual(self.g.state()["reviews"], [])
            self.allow_update()
            self.g.change(dict(action="resume", room=room))
            self.g.loop()
            self.assertEqual([call.args[2]["seat"] for call in play.call_args_list], list(range(1, 10)) + [9])
        self.assertEqual(self.g.id, room)
        self.assertEqual(self.g.table.status, "ended")
        self.assertEqual(len(self.saved(room)["ratings"]), 9)
        self.assertEqual({r[0] for r in self.saved(room)["ratings"]}, set(range(1,10)))
        self.assertEqual(self.g.state()["reviews"], [])
        with self.ws.conn() as c:
            self.assertFalse(c.execute("SELECT 1 FROM notes").fetchone())
            self.assertFalse(c.execute("SELECT 1 FROM game_review_candidates").fetchone())

    def test_human_move_retries_with_original_revision_and_no_ghost_notes(self):
        self.g.change(dict(action="new", seats=[None] + list(team_of())[:8]))
        room = self.g.id
        before = self.saved(room)
        move = dict(action="move", room=room, rev=before["rev"], choice="say", text="先听听大家的计划",
                    note="先核对发言", reads=[dict(target=2, suspicion=50, judgment="待观察")])
        self.fail_update("playing")
        with self.assertRaises((sqlite3.Error, ValueError, RuntimeError)):
            self.g.change(move)
        self.assertEqual(self.saved(room), before)
        for field in ("rev", "queue", "log", "minds"):
            self.assertEqual(getattr(self.g.table, field), before[field])
        self.allow_update()
        self.g.change(move)
        self.assertEqual(self.g.id, room)
        saved = self.saved(room)
        self.assertEqual(saved["rev"], before["rev"] + 1)
        self.assertEqual(saved["minds"]["1"]["note"], move["note"])
        self.assertEqual(saved["minds"]["1"]["reads"], move["reads"])
        self.assertEqual(sum(row["text"] == move["text"] for row in saved["log"]), 1)
        with patch("game_service.play", return_value=dict(choice="skip")):
            self.g.loop()
        self.assertEqual(self.g.table.queue[0], ["kill", 1])
        self.assertFalse(self.g.table.paused)


class WolfReviewGuard(unittest.TestCase):
    def test_only_transferable_strategy_survives(self):
        from types import SimpleNamespace
        table = SimpleNamespace(players=[dict(name="测试席")])
        for text in ("本局我拿的是狼人，保护队友。", "玩家三是狼人", "2、5、8全是狼"):
            with self.subTest(text=text):
                self.assertEqual(transferable(text, table), "")
        self.assertEqual(transferable(STRATEGY, table), STRATEGY)
