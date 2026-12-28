"""The registry describes rules and capacity. The workspace supplies the people."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from board import encode
import game_archive
from game_registry import GAMES, game_spec
from game_rules import REVIEW_RULES
from server import Workspace


class GameRegistryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        self.profiles = path/"profiles.json"
        self.db = path/"games.db"
        self.team = {k: dict(name=k, task_tools=[], provider="openai", connection="fixture", model="offline")
                     for k in ("Alpha", "Beta", *(f"成员{i}" for i in range(3, 13)))}
        self.profiles.write_text(encode(self.team), encoding="utf8")
        self.ws = Workspace(self.db,self.profiles)
        worker = patch("game_service.Games.start")
        worker.start()
        self.addCleanup(worker.stop)

    def test_games_registered_once_and_reject_unknown_kinds(self):
        self.assertEqual(set(GAMES), {"wolf","millions","beacon"})
        self.assertEqual(len({g.name for g in GAMES.values()}), len(GAMES))
        for bad in ("", "BEACON", "unknown", "__class__", 1, [], None):
            with self.assertRaises(ValueError):
                game_spec(bad)
            with self.assertRaises(ValueError):
                self.ws.games.change(dict(action="new", game_type=bad, seats=list(self.team)[:9]))

    def test_construction_roundtrip_and_seat_counts(self):
        for name, game in GAMES.items():
            with self.subTest(name=name):
                self.assertEqual(name,game.key)
                self.assertIn(game.default, game.sizes)
                self.assertFalse(hasattr(game, "cards"))
                self.assertIn(game.name,game.rules)
                if game.skippable:
                    self.assertEqual(game.review, "review")
                    self.assertIn(game.review, REVIEW_RULES)
                    self.assertIn("settlements", REVIEW_RULES)
                    self.assertNotIn("suggestion", game.rules)
                else:
                    self.assertEqual(game.review, "award")
                    self.assertIn(game.review, game.rules)
                for n in game.sizes:
                    seats = [dict(agent=k, name=f"合成{i}") for i, k in enumerate(list(self.team)[:n])]
                    t = game.create(seats,{})
                    self.assertIsInstance(t,game.engine)
                    raw = json.loads(game_archive.dump_table(t))
                    self.assertEqual(raw["snapshot_version"], 2)
                    self.assertEqual(raw["game_type"], name)
                    self.assertEqual([p["agent"] for p in raw["players"]], list(self.team)[:n])
                    self.assertFalse(any("instance" in p for p in raw["players"]))
                    self.assertFalse(any({"persona", "lessons", "lesson", "lesson_status"} & mind.keys()
                                         for mind in raw["minds"].values()))
                    copy = game_archive.load_table(raw,expected_type=name)
                    self.assertEqual(t.view(),copy.view())
                    with self.assertRaises(ValueError):
                        game_archive.load_table(raw,expected_type=name+"x")
                for n in (min(game.sizes)-1, max(game.sizes)+1):
                    with self.assertRaises(ValueError):
                        game.create([dict(agent=f"p{i}",name=f"座位{i}") for i in range(n)], {})

    def test_three_lobbies_use_the_same_cards_and_reject_the_old_seating_format(self):
        for kind, game in GAMES.items():
            with self.subTest(game=kind):
                people = self.ws.games.cast(game_type=kind)["players"]
                self.assertCountEqual([p["id"] for p in people], self.team)
                for card in people:
                    self.assertEqual(card["name"], self.team[card["id"]]["name"])
                    self.assertEqual(set(card), {"id", "name", "avatar", "enabled"})
                seats = list(self.team)[:game.default]
                for changes in (dict(seats=seats[:-1] + [seats[0]]),
                                dict(instances=[None] * game.default)):
                    with self.assertRaises(ValueError):
                        self.ws.games.change(dict(dict(action="new", game_type=kind, seats=seats), **changes))
                self.assertEqual(self.ws.games.id, 0)
                with self.ws.conn() as c:
                    self.assertEqual(c.execute("SELECT count(*) FROM wolf_rooms").fetchone()[0], 0)

    def test_manager_creates_and_restarts_all_types_and_skips_optional_reviews(self):
        for name,g in GAMES.items():
            with self.subTest(name=name):
                rooms = self.ws.games
                key = rooms.change(dict(action="new", seats=list(self.team)[:g.default], game_type=name))["room"]
                self.assertEqual(rooms.state()["game"].get("game_type","wolf"),name)
                restored = Workspace(self.db, self.profiles).games
                self.assertEqual(restored.id,key)
                self.assertIsInstance(restored.table,g.engine)
                self.assertTrue(restored.table.paused)
                rooms.change(dict(action="finish",room=key))
                if rooms.table.status=="scoring" and g.skippable:
                    rooms.change(dict(action="skip_review",room=key))
                if rooms.table.status=="scoring" and g.review=="award":
                    while rooms.table.queue:
                        i = rooms.table.queue[0][1]
                        with self.ws.lock:
                            draft = deepcopy(rooms.table)
                            draft.act(i, str(i), second=str(i))
                            rooms.commit(draft)
                self.assertEqual(rooms.table.status,"ended")
                reopened = Workspace(self.db, self.profiles).games
                self.assertEqual(reopened.id, key)
                self.assertFalse(reopened.damaged)
                self.assertEqual(reopened.table.view(True), rooms.table.view(True))

    def test_preference_survives_reopen_and_cannot_move_another_seat(self):
        rooms = self.ws.games
        room = rooms.change(dict(action="new",seats=[None,"Beta","Alpha"],game_type="millions"))["room"]
        t = rooms.table
        request = dict(action="preference",room=room,round=1,version=0,enabled=True)
        before = t.view()
        for bad in ({"room":room+1},{"round":0},{"version":1},{"enabled":"true"}):
            with self.assertRaises(ValueError):
                rooms.change({**request,**bad})
        with self.assertRaises(ValueError):
            rooms.change(request,peer="not-seated")
        self.assertEqual(before,t.view())
        rooms.change(request)
        after = t.view()
        self.assertTrue(after["preference"]["enabled"])
        for field in ("rev","action","logs","players"):
            self.assertEqual(before[field],after[field])
        with self.assertRaises(ValueError):
            rooms.change(request)
        recovered = Workspace(self.db, self.profiles).games
        self.assertEqual(recovered.table.view()["preference"],after["preference"])
        recovered.change(dict(request,version=1,enabled=False))
        self.assertFalse(recovered.table.view()["preference"]["enabled"])

    def test_invalid_preference_in_archive_is_quarantined(self):
        rooms = self.ws.games
        rooms.change(dict(action="new",seats=[None,"Beta","Alpha"],game_type="millions"))
        with self.ws.conn() as c:
            raw = json.loads(c.execute("SELECT data FROM wolf_rooms").fetchone()[0])
            raw["preferences"]["1"]["enabled"] = "unknown"
            c.execute("UPDATE wolf_rooms SET data=?",(encode(raw),))
        self.assertIn("archive_error",Workspace(self.db,self.profiles).games.state())
