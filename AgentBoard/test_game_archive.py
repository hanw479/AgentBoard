"""Regression tests for isolating individual rooms. All records here are synthetic."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from board import encode
from game_archive import load_table
from game_service import Games
from millions import Table as MillionTable
from werewolf import Table
from game_registry import GAMES
from test_legacy_tables import MARKER, PREFIX, advance_to_scoring, historical, old_deal
from server import Workspace


def deal(kind):
    count = 9 if kind == "wolf" else 3
    seats = [dict(agent=None, peer=f"p{i}", name=f"玩家{i}") for i in range(1, count + 1)]
    return (Table if kind == "wolf" else MillionTable)(seats)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.db = root / "work.db"
        self.profiles = root / "roles.json"
        self.agents = ["Alpha", "Beta"] + [f"Member{i}" for i in range(10)]
        self.profiles.write_text(encode({a: dict(name=a, task_tools=[], provider="openai",
                                                connection="fixture", model="fixture")
                                         for a in self.agents}), "utf8")
        blocker = patch.object(Games, "start")
        blocker.start()
        self.addCleanup(blocker.stop)
        self.ws = Workspace(self.db, self.profiles)

    def restart(self):
        self.ws = Workspace(self.db, self.profiles)
        return self.ws.games

    def insert(self, raw, kind="wolf", size=9, status="playing", result=""):
        with self.ws.conn() as c:
            return c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                                VALUES(?,?,?,?,?)""", (size, status, result, raw, kind)).lastrowid

    def original(self, room):
        with self.ws.conn() as c:
            return c.execute("SELECT data FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0]

    def test_a_bad_latest_room_is_read_only_and_never_replaced_by_an_older_room(self):
        old = deal("millions")
        old.finish("早先的对局")
        good = self.insert(encode(vars(old)), "millions", 3, old.status, old.result)
        broken = '{"私密记录":"绝不应出现在报错中","players":['
        bad = self.insert(broken)
        games = self.restart()
        view = games.state(god=True)
        self.assertEqual((view["current"], view["room"], view["game"]), (bad, bad, None))
        self.assertEqual([r["status"] for r in view["rooms"]], ["damaged", "ended"])
        self.assertIn("备份", view["archive_error"])
        self.assertNotIn("私密", encode(view))
        self.assertIsNone(games.table)
        self.assertIn("agents", self.ws.state("Alpha", 0, "board"))
        self.assertFalse(self.ws.online.members)
        for action in ("move", "pause", "resume", "finish", "skip_review"):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "存档"):
                games.change(dict(action=action, room=bad))
        self.assertEqual(games.state(selected=good)["game"]["result"], "早先的对局")
        new = games.change(dict(action="new", game_type="millions", seats=[None, "Alpha", "Beta"]))["room"]
        self.assertGreater(new, bad)
        self.assertEqual(games.state()["rooms"][1]["status"], "damaged")
        history = self.restart().state(selected=bad)
        self.assertEqual((history["current"], history["room"], history["game"]), (new, bad, None))
        self.assertTrue(history["archive_error"])
        self.ws.games.change(dict(action="resume", room=new))
        self.assertFalse(self.ws.games.state()["game"]["paused"])
        self.assertEqual(self.original(bad), broken)

    @patch("legacy_tables.local", None)
    def test_unavailable_legacy_instances_block_new_tables_without_granting_ownership(self):
        for kind in GAMES:
            for family in ("original", "extra"):
                with self.subTest(kind=kind, family=family):
                    data = old_deal(kind)
                    for p in data["players"]:
                        stem = "dragon" if family == "original" else "oc_former"
                        p.update(agent="Former", instance=f"{PREFIX[kind]}{stem}{p['id']:02d}")
                    raw = encode(data)
                    room = self.insert(raw, kind, len(data["players"]))
                    games = self.restart()
                    state = games.state(god=True)
                    self.assertIsNone(state["game"])
                    self.assertNotIn(room, games.damaged)
                    self.assertTrue(state["rooms"][0]["requires_extension"])
                    self.assertIn("本机扩展", state["archive_error"])
                    with self.assertRaisesRegex(ValueError, "本机扩展"):
                        load_table(data)
                    for action in ("resume", "finish", "new"):
                        with self.assertRaisesRegex(ValueError, "本机扩展"):
                            games.change(dict(action=action, room=room, game_type="beacon", seats=["Alpha", "Beta"]))
                    self.assertEqual(self.original(room), raw)
                    self.assertEqual(self.restart().id, room)

    @patch("legacy_tables.local", None)
    def test_unavailable_instance_never_masks_a_corrupt_snapshot_or_header(self):
        data = old_deal("beacon")
        for p in data["players"]:
            p.update(agent="Former", instance=f"b_dragon{p['id']:02d}")
        for broken, size in [(dict(data, minds={}), 2), (data, 3),
                             (dict(data, players=[dict(p, agent="Alpha") for p in data["players"]]), 2)]:
            room = self.insert(encode(broken), "beacon", size)
            games = self.restart()
            self.assertIn(room, games.damaged)
            self.assertNotIn("requires_extension", games.state()["rooms"][0])
            self.assertGreater(games.change(dict(action="new", game_type="beacon", seats=["Alpha", "Beta"]))["room"],
                               room)

    def test_damage_remains_local_even_for_invalid_blob_and_unusable_metadata(self):
        wolf = vars(deal("wolf"))
        for raw, kind, size in [
            ("[]", "wolf", 9), ("{}", "wolf", 9), (b"\xff", "wolf", 9),
            (encode(dict(wolf, game_type="秘密类型")), "秘密类型", 9),
            (encode(wolf), "millions", 9), (encode(wolf), "wolf", 12),
            (encode(dict(wolf, snapshot_version=321)), "wolf", 9),
            (encode(dict(wolf, players=None)), "wolf", 9),
            (encode(dict(wolf, queue=[[1, 1]])), "wolf", 9),
            (json.dumps(dict(wolf, error="\ud800")), "wolf", 9),
        ]:
            with self.subTest(kind=kind, id=len(raw)):
                bad = self.insert(raw, kind, size)
                state = self.restart().state()
                self.assertIsNone(state["game"])
                self.assertTrue(state["archive_error"])
                self.assertNotIn("秘密类型", state["archive_error"])
                self.assertEqual(self.original(bad), raw)

    def test_legacy_live_rooms_pause_without_rewriting_then_upgrade_on_the_next_action(self):
        for kind in ("wolf", "millions"):
            with self.subTest(kind=kind):
                table = load_table(historical(deal(kind), version=None, with_instances=False))
                if kind == "wolf":
                    del table.minds, table.turn_key
                    table.players[1].pop("peer")
                    table.players[1].update(agent="Beta", persona={"style": "旧风格"}, lessons=["旧经验"])
                else:
                    table.act(1, "鉴宝:1")
                raw = encode(vars(table))
                room = self.insert(raw, kind, len(table.players))
                games = self.restart()
                self.assertEqual(self.original(room), raw)
                self.assertTrue(games.state()["game"]["paused"])
                self.assertEqual(games.table.queue, table.queue)
                if kind == "wolf":
                    self.assertEqual(games.table.minds["2"]["lessons"], ["旧经验"])
                    self.assertNotIn("旧风格", encode(games.state()))
                else:
                    self.assertEqual(games.table.turn_key, table.turn_key)
                    self.assertEqual(games.table.players[0]["escrow"], 1)
                games.change(dict(action="pause", room=room))
                saved = json.loads(self.original(room))
                self.assertEqual(saved["snapshot_version"], 1)
                self.assertEqual(saved["game_type"], kind)
                self.assertIsInstance(load_table(saved), type(table))

    def test_missing_member_cannot_be_replaced_by_another_with_the_same_name(self):
        data = old_deal("beacon")
        original = encode(data)
        room = self.insert(original, "beacon", 2)
        profiles = self.profiles.read_bytes()
        changed = json.loads(profiles)
        changed["Renamed"] = changed.pop("Alpha")
        self.profiles.write_text(encode(changed), "utf8")
        games = self.restart()
        self.assertTrue(games.table.paused)
        with self.assertRaises(ValueError):
            games.change(dict(action="resume", room=room))
        with self.assertRaises(ValueError):
            games.change(dict(action="new", game_type="beacon", seats=["Beta", "Renamed"]))
        self.assertEqual(self.original(room), original)
        self.profiles.write_bytes(profiles)
        games = self.restart()
        games.change(dict(action="resume", room=room))
        self.assertEqual(games.table.queue, data["queue"])
        self.assertEqual(games.table.players, data["players"])
        self.assertFalse(games.table.paused)
        self.assertNotIn(MARKER, encode(games.state(god=True)))

    def test_scoring_restart_preserves_existing_ballots_and_pending_queue(self):
        table = load_table(old_deal("wolf"))
        advance_to_scoring(table)
        seat = table.queue[0][1]
        table.act(seat, str(seat), second=str(seat))
        raw = encode(vars(table))
        room = self.insert(raw, "wolf", len(table.players), table.status, table.result)
        games = self.restart()
        self.assertTrue(games.table.paused)
        self.assertEqual(self.original(room), raw)
        self.assertNotIn(MARKER, encode(games.state(god=True)))
        games.change(dict(action="resume", room=room))
        restored = load_table(json.loads(self.original(room)))
        self.assertEqual(restored.status, "scoring")
        self.assertEqual(restored.ratings, json.loads(raw)["ratings"])
        self.assertEqual(restored.queue, json.loads(raw)["queue"])
        self.assertEqual(restored.players, table.players)
        self.assertNotIn(MARKER, encode(restored.prompt()))

    def test_new_rooms_use_a_version_and_reject_future_or_ambiguous_snapshots(self):
        for kind, count in (("wolf", 9), ("millions", 3), ("beacon", 2)):
            with self.subTest(kind=kind):
                games = self.ws.games
                room = games.change(dict(action="new", game_type=kind, seats=self.agents[:count]))["room"]
                saved = json.loads(self.original(room))
                self.assertEqual(saved.get("snapshot_version"), 2)
                self.assertEqual(saved["game_type"], kind)
                for v in (1, 3, True, "1", 0, None):
                    with self.subTest(version=v), self.assertRaises(ValueError):
                        load_table(dict(saved, snapshot_version=v))
                for key in ("players", "game_type", "rev", "status", "log", "turn_key",
                            "queue", "minds", "day" if kind == "wolf" else "deck"):
                    bad = saved.copy()
                    del bad[key]
                    with self.subTest(missing=key), self.assertRaises(ValueError):
                        load_table(bad)
                with self.ws.conn() as c:
                    c.execute("UPDATE wolf_rooms SET data='{}' WHERE id=?", (room,))
                self.restart()

    def test_a_duplicate_type_never_silently_reclassifies_the_game(self):
        raw = '{"game_type":"future","game_type":"wolf",' + encode(vars(deal("wolf")))[1:]
        room = self.insert(raw)
        self.assertIsNone(self.restart().state()["game"])
        self.assertEqual(self.original(room), raw)

    def test_unreadable_text_in_a_damaged_rooms_metadata_cannot_block_other_rooms(self):
        bad = self.insert("{}")
        with self.ws.conn() as c:
            c.execute("UPDATE wolf_rooms SET game_type=CAST(X'80' AS TEXT), result=X'20' WHERE id=?", (bad,))
        games = self.restart()
        self.assertIsNone(games.state()["game"])
        games.change(dict(action="new", game_type="millions", seats=[None, "Alpha", "Beta"]))
        self.assertEqual(games.state()["game"]["status"], "playing")
        self.assertIn("archive_error", encode(games.state(selected=bad)))

    def test_legacy_null_result_is_writable_but_not_interchangeable_with_empty_text(self):
        raw = encode(historical(deal("millions")))
        room = self.insert(raw, "millions", 3, result=None)
        games = self.restart()
        self.assertTrue(games.table.paused)
        games.change(dict(action="pause", room=room))
        self.assertNotEqual(self.original(room), raw)
        saved = self.original(room)
        with self.ws.conn() as c:
            c.execute("UPDATE wolf_rooms SET result=NULL WHERE id=?", (room,))
        with self.assertRaisesRegex(ValueError, "重新打开"):
            games.change(dict(action="pause", room=room))
        self.assertEqual(self.original(room), saved)
        with self.ws.conn() as c:
            self.assertIsNone(c.execute("SELECT result FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0])

    def test_repaired_active_room_cannot_be_superseded_by_a_stale_damaged_lobby(self):
        raw = encode(vars(deal("millions")))
        room = self.insert(raw, "millions", 3, status="ended")
        stale = self.restart()
        self.assertIn(room, stale.damaged)
        with self.ws.conn() as c:
            c.execute("UPDATE wolf_rooms SET status='playing' WHERE id=?", (room,))
        with self.assertRaisesRegex(ValueError, "重新打开"):
            stale.change(dict(action="new", game_type="beacon", seats=[None, "Beta"]))
        current = self.restart()
        self.assertEqual(current.id, room)
        self.assertTrue(current.table.paused)
        self.assertEqual(self.original(room), raw)

    def test_an_external_change_cannot_be_overwritten_by_an_in_memory_turn(self):
        games = self.ws.games
        room = games.change(dict(action="new", game_type="millions", seats=[None, "Alpha", "Beta"]))["room"]
        with self.ws.conn() as c:
            c.execute("UPDATE wolf_rooms SET data='{' WHERE id=?", (room,))
        with self.assertRaises(ValueError):
            games.change(dict(action="pause", room=room))
        self.assertEqual(self.original(room), "{")


class SnapshotValidation(unittest.TestCase):
    def test_invalid_nested_data_cannot_reach_the_view_or_interpreter(self):
        for kind in ("wolf", "millions"):
            data = vars(deal(kind))
            for damaged in (
                dict(data, status="unknown"), dict(data, rev=True), dict(data, queue=[]),
                dict(data, queue=[["bad", 1]]), dict(data, queue=[["seal", 0]]),
                dict(data, queue=[data["queue"][0], ["fake_step", 0]]),
                dict(data, players=[dict(data["players"][0], id=2), *data["players"][1:]]),
                dict(data, players=[dict(data["players"][0], peer=[]), *data["players"][1:]]),
                dict(data, minds={**data["minds"], "2": {"note": []}}), dict(data, log=[{}]),
                dict(data, act="不可执行"), dict(data, paused=0), dict(data, result="不应提前翻牌"),
            ):
                with self.subTest(game=kind, field=list(k for k in damaged if data.get(k) != damaged[k])):
                    with self.assertRaises(ValueError):
                        load_table(damaged)
        m = vars(deal("millions"))
        for bad in (dict(m, deck=[]), dict(m, round=0), dict(m, ledger=[{}]),
                    dict(m, players=[dict(m["players"][0], cash=-1), *m["players"][1:]])):
            with self.assertRaises(ValueError):
                load_table(bad)
        w = vars(deal("wolf"))
        with self.assertRaises(ValueError):
            load_table(dict(w, players=[dict(w["players"][0], role="未知"), *w["players"][1:]]))

    def test_missing_intermediate_phase_fields_are_quarantined_before_the_next_action(self):
        wolf = Table([dict(agent=f"Member{i}") for i in range(9)], sheriff=True)
        while wolf.queue[0][0] != "run":
            op, seat = wolf.queue[0]
            wolf.act(seat, {"plan": "skip", "kill": "0", "brew": "pass"}.get(op, next(iter(wolf.options()))))
        self.assertEqual(load_table(vars(wolf)).queue, wolf.queue)
        del wolf.runners
        with self.assertRaises(ValueError):
            load_table(vars(wolf))

        million = deal("millions")
        for i in (1, 2, 3):
            million.act(i, "鉴宝:1")
        million.act(1, "offer:2:1")
        restored = load_table(vars(million))
        restored.act(2, "accept")
        self.assertEqual(restored.players[0]["cash"], 4)
        self.assertEqual(restored.players[1]["cash"], 7)
        million.offer["amount"] = 99
        with self.assertRaises(ValueError):
            load_table(vars(million))

    def test_old_ledgers_need_no_new_breakdown_but_may_not_reveal_unsettled_bids(self):
        table = deal("millions")
        while table.round == 1:
            op, seat = table.queue[0]
            table.act(seat, "领航:0" if op == "seal" else "stay")
        for row in table.ledger[0]["rows"]:
            del row["details"]
        self.assertRaises(ValueError, load_table, vars(table))
        data = historical(table)
        old = load_table(data)
        self.assertEqual(old.ledger, table.ledger)
        data["round"] = 1
        with self.assertRaises(ValueError):
            load_table(data)
