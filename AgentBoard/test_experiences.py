"""The owner may attach a private opinion only to evidence the holder witnessed."""
import sqlite3
import unittest
from unittest.mock import patch

import bonds
import experiences
import public_rounds
from game_archive import dump_table
from game_registry import GAMES
from test_public_rounds import TEAM, deal, play_round


class ExperiencesTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.row_factory = sqlite3.Row
        self.c.executescript("""
            CREATE TABLE wolf_rooms(id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
                size INTEGER, status TEXT, result TEXT, data TEXT, game_type TEXT);
            CREATE TABLE discussions(id INTEGER PRIMARY KEY, speaker TEXT);
            CREATE TABLE discussion_lines(id INTEGER PRIMARY KEY, topic INTEGER, author TEXT, body TEXT);
            CREATE TABLE discussion_pairs(topic INTEGER, first TEXT, second TEXT);
            INSERT INTO discussions VALUES(5,'Beta');
            INSERT INTO discussion_pairs VALUES(5,'Beta','Alpha');
            INSERT INTO discussion_lines VALUES(6,5,'Beta','公开发言');
        """)
        bonds.initialize(self.c)

    def store(self, table):
        return self.c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
            VALUES(?,?,?,?,?)""", (len(table.players), table.status, table.result,
                                    dump_table(table), table.game_type)).lastrowid

    def finished(self, game="beacon"):
        table = deal(game)
        play_round(table)
        table.finish(GAMES[game].early_end)
        return self.store(table)

    def preview(self, room, **extra):
        return experiences.preview(self.c, TEAM, {"agent": "Beta", "room": str(room), **extra})

    def change(self, **data):
        return experiences.change(self.c, TEAM, {"action": "save", "agent": "Beta", **data})

    def confirm(self, room):
        choice, = self.preview(room)["options"]
        return self.change(source="game", origin={"room": room, "round": choice["round"]},
                           kind="event", body=choice["body"])

    @staticmethod
    def opinion(event):
        return dict(source="game", origin=event["origin"], kind="impression", peer="Alpha",
                    ref={"memory_id": event["id"], "rev": event["rev"]},
                    body="个人看法，不是公开事实", tags={"cooperation": -1})

    def test_room_tags_are_optional_directional_and_checked_against_the_speaker_list(self):
        origin = {"topic": 5, "line": 6}
        args = dict(source="room", kind="impression", origin=origin, peer="Alpha",
                    body="信任、竞争只是文字", tags={"trust": -1})
        for extra in (dict(agent="Gamma"), dict(peer="Gamma"), dict(peer="Beta"),
                      dict(owner="Alpha"), dict(writer="agent"), dict(ref={}), dict(tags={"trust": 0})):
            self.assertRaises(ValueError, self.change, **{**args, **extra})
        row = self.change(**args)
        self.assertEqual(row["tags"], {"trust": -1})
        self.assertEqual(row["owner"], "Beta")
        self.assertEqual(experiences.history(self.c, TEAM, "Beta")["items"][0]["author"], "Beta")
        self.assertFalse(experiences.history(self.c, TEAM, "Alpha")["items"])
        self.assertEqual(experiences.preview(self.c, TEAM, dict(agent="Alpha", **origin))["records"], [])
        edit = dict(action="revise", id=row["id"], rev=1, body=row["body"])
        for extra in (dict(peer="Beta"), dict(agent="Alpha"), dict(owner="Beta"), dict(tags=None)):
            self.assertRaises(ValueError, self.change, **edit, **extra)
        self.assertEqual(self.change(**edit, tags={"competition": 1})["rev"], 2)
        self.assertFalse(self.change(**dict(edit, rev=2)).get("tags"))
        event = dict(source="room", kind="event", origin=origin, body="我们讨论了协作")
        self.assertRaises(ValueError, self.change, **event, tags={})
        self.change(**event)
        experiences.validate(self.c, TEAM, set())

    def test_finalized_only_exact_results_and_explicit_early_end_without_private_rows(self):
        table = deal("beacon")
        for _ in range(3):
            self.assertRaises(ValueError, self.preview, self.store(table))
            play_round(table)
        self.assertRaises(ValueError, self.preview, self.store(table))
        table.skip_review()
        ended = self.store(table)
        self.assertFalse(self.preview(ended)["early"])
        for game in ("beacon", "millions"):
            room = self.finished(game)
            page = self.preview(room)
            self.assertEqual((page["game_type"], page["early"]), (game, True))
            self.assertFalse(page["options"][0]["saved"])
            self.assertRaises(ValueError, self.change, source="game", origin={"room": room, "round": 1},
                              kind="event", body="伪造结果")
            event = self.confirm(room)
            self.assertEqual(event["body"], page["options"][0]["body"])
            self.assertEqual((event["game_type"], event["early"]), (game, True))
            self.assertEqual(self.confirm(room), event)
            self.assertRaises(ValueError, bonds.revise, self.c, event["id"], 1, "原文不可改")
            self.change(**self.opinion(event))
            self.assertNotIn("个人看法", str(self.preview(room)))
            self.assertNotIn("cooperation", str(self.preview(room)))
            self.assertNotIn("个人看法", str(self.preview(room, agent="Alpha", round="1")))
        experiences.validate(self.c, TEAM, set())

    def test_game_opinion_checks_event_reference_origin_witnesses_and_revisions(self):
        room = self.finished()
        self.assertRaises(ValueError, self.preview, room, round="1")
        event = self.confirm(room)
        command = self.opinion(event)
        stale = self.confirm(self.finished("millions"))
        for extra in (dict(agent="Gamma"), dict(peer="Gamma"), dict(peer="Beta"),
                      dict(ref={"memory_id": True, "rev": 1}), dict(ref={"memory_id": 1, "rev": True}),
                      dict(ref={"memory_id": stale["id"], "rev": 1}), dict(ref={}),
                      dict(origin={"room": room, "round": 2}), dict(origin=stale["origin"])):
            self.assertRaises(ValueError, self.change, **{**command, **extra})
        ab = self.change(**command)
        self.assertEqual(self.preview(room, round="1")["records"][0]["id"], ab["id"])
        self.assertEqual(self.preview(room, round="1")["ref"], command["ref"])
        edit = dict(action="revise", id=ab["id"], rev=ab["rev"], body="核实后的个人意见")
        revised = self.change(**edit, tags={"trust": 1})
        self.assertEqual(revised["rev"], 2)
        self.assertRaises(ValueError, self.change, **edit)
        self.c.execute("UPDATE wolf_rooms SET status='playing' WHERE id=?", (room,))
        self.assertRaises(ValueError, self.change, **dict(edit, rev=2))
        self.assertRaises(ValueError, self.change, **command)
        self.assertRaises(ValueError, experiences.validate, self.c, TEAM, set())
        self.assertEqual(bonds.get(self.c, ab["id"])["body"], edit["body"])

    def test_preview_filters_other_holders_before_loading_their_private_fields(self):
        room = self.finished()
        event = self.confirm(room)
        other = self.change(**dict(self.opinion(event), agent="Alpha", peer="Beta"))
        self.c.execute("UPDATE bond_memories SET tags='bad' WHERE id=?", (other["id"],))
        self.assertEqual(self.preview(room, round="1")["records"], [])
        self.assertRaises(ValueError, self.preview, room, agent="Alpha", round="1")
        self.assertRaises(ValueError, experiences.validate, self.c, TEAM, set())

    def test_failed_cascade_rolls_back_the_fact_and_all_opinions(self):
        event = self.confirm(self.finished())
        opinion = self.change(**self.opinion(event))
        self.c.commit()
        self.c.execute("""CREATE TRIGGER no_delete BEFORE DELETE ON bond_memories
            WHEN old.kind='impression' BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(sqlite3.IntegrityError), self.c:
            self.change(action="forget", id=event["id"], rev=1)
        self.assertEqual(len(bonds.for_source(self.c, "game", event["origin"])), 2)
        self.assertEqual(bonds.get(self.c, opinion["id"])["tags"], opinion["tags"])
        experiences.validate(self.c, TEAM, set())

    def test_forgetting_one_round_removes_both_directions_and_never_rebinds_old_references(self):
        for fk in (0, 1):
            self.c.execute(f"PRAGMA foreign_keys={fk}")
            with self.c:
                room = self.finished()
                event = self.confirm(room)
                command = self.opinion(event)
                a = self.change(**command)
                b = self.change(**dict(command, agent="Alpha", peer="Beta", tags={"trust": 1}))
                other = self.confirm(self.finished())
                old = bonds.context(self.c, "Beta", ["Alpha", "Beta"])
                self.assertEqual({x["id"] for x in old}, {a["id"], event["id"], other["id"]})
                self.assertFalse(bonds.context(self.c, "Beta", ["Alpha", "Beta", "Gamma"]))
                self.assertNotIn("tags", str(old))
                self.assertNotIn("ref", str(old))
                experiences.validate(self.c, TEAM, set())
                forget = dict(action="forget", id=event["id"], rev=1)
                self.assertRaises(ValueError, self.change, **dict(forget, rev=2))
                self.assertEqual(bonds.get(self.c, a["id"])["tags"], a["tags"])
                self.change(**forget)
                self.assertFalse(bonds.current(self.c, old))
                for row in (a, b, event):
                    self.assertRaises(ValueError, bonds.get, self.c, row["id"])
                self.assertTrue(bonds.get(self.c, other["id"]))
                self.assertNotEqual(self.confirm(room)["id"], event["id"])
                self.assertRaises(ValueError, self.change, **command)
                experiences.validate(self.c, TEAM, set())
                self.change(action="forget", id=other["id"], rev=1)
                kept = self.confirm(room)
                self.change(action="forget", id=kept["id"], rev=1)

    def test_invalid_origins_never_displace_healthy_history_or_survive_a_pending_response(self):
        saved = []
        for _ in range(4):
            event = self.confirm(self.finished())
            opinion = self.change(**self.opinion(event))
            saved.append((event, opinion))
        previous = bonds.context(self.c, "Beta", ["Alpha", "Beta"])
        self.assertEqual(len(previous), 6)
        self.assertTrue(bonds.current(self.c, previous))
        first, note = saved[0]
        self.c.execute("UPDATE wolf_rooms SET data=x'ff' WHERE id<>?", (first["origin"]["room"],))
        self.assertFalse(bonds.current(self.c, previous))
        with patch.object(public_rounds, "recorded_options", wraps=public_rounds.recorded_options) as read:
            healthy = bonds.context(self.c, "Beta", ["Alpha", "Beta"])
            self.assertEqual(read.call_count, 4)
        self.assertEqual([r["id"] for r in healthy], [note["id"], first["id"]])
        self.assertTrue(bonds.current(self.c, healthy))
        # Even when only a private observation was used, its fact must still match the archive.
        self.c.execute("UPDATE bond_memories SET body='另一局的结算' WHERE id=?", (first["id"],))
        self.assertFalse(bonds.current(self.c, [healthy[0]]))
        self.assertEqual(bonds.context(self.c, "Beta"), [])
        self.c.execute("UPDATE bond_memories SET body=? WHERE id=?", (first["body"], first["id"]))
        self.c.execute("INSERT INTO bond_witnesses VALUES(?, 'Gamma', 2)", (first["id"],))
        self.c.execute("INSERT INTO bond_witnesses VALUES(?, 'Gamma', 2)", (note["id"],))
        self.assertEqual(bonds.context(self.c, "Beta"), [])
        self.assertEqual(bonds.context(self.c, "Gamma"), [])

    def test_replacing_a_missing_origin_stops_at_the_third_valid_event(self):
        events = [self.confirm(self.finished()) for _ in range(5)]
        # An unrelated, older invalid record is outside this projection.
        self.c.execute("UPDATE bond_memories SET rev=2 WHERE id=?", (events[0]["id"],))
        self.c.execute("DELETE FROM wolf_rooms WHERE id=?", (events[-1]["origin"]["room"],))
        history = bonds.context(self.c, "Alpha")
        self.assertEqual([r["id"] for r in history], [e["id"] for e in events[3:0:-1]])

    def test_game_orphan_and_forged_witnesses_fail_restore_and_do_not_leak_into_context(self):
        room = self.finished()
        event = self.confirm(room)
        impression = self.change(**self.opinion(event))
        self.c.commit()
        for sql, key in (("UPDATE bond_memories SET rev=2 WHERE id=?", event["id"]),
                         ("UPDATE bond_memories SET writer='agent' WHERE id=?", impression["id"]),
                         ("INSERT INTO bond_witnesses VALUES(?,'Gamma',2)", impression["id"])):
            with self.subTest(sql=sql), self.assertRaises(ValueError), self.c:
                self.c.execute(sql, (key,))
                experiences.validate(self.c, TEAM, set())
        self.c.execute("DELETE FROM bond_witnesses WHERE memory=?", (event["id"],))
        self.c.execute("DELETE FROM bond_memories WHERE id=?", (event["id"],))
        self.assertRaises(ValueError, experiences.validate, self.c, TEAM, set())
        self.assertRaises(ValueError, bonds.context, self.c, "Beta")
