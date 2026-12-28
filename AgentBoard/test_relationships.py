"""AP1 metadata reads over real memories and synthetic tables. No model calls."""
import json
import sqlite3
import unittest

import bonds
import experiences
import public_rounds
import room_presence
from game_archive import dump_table
from game_registry import GAMES
from test_public_rounds import deal, play_round


class RelationPageTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.row_factory = sqlite3.Row
        self.c.executescript("""
            CREATE TABLE wolf_rooms(id INTEGER PRIMARY KEY,created TEXT,size INTEGER,status TEXT,
                                    result TEXT,data TEXT,game_type TEXT);
            CREATE TABLE discussions(id INTEGER PRIMARY KEY, speaker TEXT);
            CREATE TABLE discussion_lines(id INTEGER PRIMARY KEY,topic INTEGER,author TEXT,body TEXT);
            CREATE TABLE discussion_pairs(topic INTEGER,first TEXT,second TEXT);
        """)
        bonds.initialize(self.c)
        self.profiles = {m: dict(name="同名", enabled=True) for m in ("Alpha", "Beta", "Gamma", "beta")}

    def game(self, members=("Alpha", "Beta"), *, game="beacon", rounds=2, start=20):
        table = deal(game, list(members))
        for _ in range(rounds):
            play_round(table)
        table.finish(GAMES[game].early_end)
        room = self.c.execute("""INSERT INTO wolf_rooms(created,size,status,result,data,game_type)
            VALUES(datetime(?,'unixepoch'),?,?,?,?,?)""", (start, len(table.players), table.status, table.result,
                                                              dump_table(table), game)).lastrowid
        choices = experiences.preview(self.c, self.profiles, dict(agent=members[0], room=room))["options"]
        results = []
        for option in choices:
            event = self.change(kind="event", source="game", agent=members[0], body=option["body"],
                                origin=dict(room=room, round=option["round"]))
            self.date(event, start + 10)
            results.append(event)
        return results

    def date(self, record, at):
        self.c.execute("UPDATE bond_memories SET created=datetime(?,'unixepoch') WHERE id=?", (at, record["id"]))

    def change(self, **kwargs):
        return experiences.change(self.c, self.profiles, dict(action="save", **kwargs))

    def note(self, at, tags, event=None, owner="Alpha", peer="Beta"):
        if event:
            origin = dict(source="game", origin=event["origin"],
                          ref=dict(memory_id=event["id"], rev=event["rev"]))
        else:
            topic = self.c.execute("INSERT INTO discussions(speaker) VALUES(?)", (owner,)).lastrowid
            self.c.execute("INSERT INTO discussion_pairs VALUES(?,?,?)", (topic, owner, peer))
            line = self.c.execute("INSERT INTO discussion_lines(topic,author,body) VALUES(?,?,'原文')",
                                  (topic, owner)).lastrowid
            origin = dict(source="room", origin=dict(topic=topic, line=line))
        saved = self.change(agent=owner, peer=peer, kind="impression", body="私人信息，不能交给投影", tags=tags,
                            **origin)
        self.date(saved, at)
        return saved

    def page(self, kind="pairs", audience=("Alpha",), *, before=None, limit=51, private=None,
             resolve=None, owner_history=False, **filters):
        rows = experiences.relation_page(self.c, self.profiles, audience, kind=kind, filters=filters,
                                        before=before, limit=limit, private_owner=private,
                                        resolve=resolve, owner_history=owner_history)
        self.assertNotIn("私人信息", json.dumps(rows, ensure_ascii=False))
        self.assertLessEqual(len(rows), limit)
        return rows

    def resolve(self, ref, audience):
        event = bonds.get(self.c, ref["memory_id"])
        room = event["origin"]["room"]
        if not set(audience) <= set(event["witnesses"]):
            raise PermissionError
        options = public_rounds.options(self.c, self.profiles, room)
        fact = next((row for row in options if row["round"] == event["origin"]["round"]), None)
        if (not fact or event["body"] != fact["body"] or event["witnesses"] != fact["witnesses"]
                or ref["rev"] != event["rev"]):
            raise ValueError
        game = self.c.execute("SELECT game_type FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0]
        return dict(ref=ref, room=room, game_type=game, **fact)

    def test_overview_counts_verified_rooms_not_a_sample_of_the_group(self):
        one, = self.game(rounds=1)
        two, = self.game(rounds=1, start=50)
        self.c.commit()
        query = dict(owner="Alpha", peer="Beta", resolve=self.resolve)
        for bad, good in ((one, two), (two, one)):
            with self.subTest(bad=bad["id"]):
                self.c.execute("UPDATE wolf_rooms SET data='broken' WHERE id=?", (bad["origin"]["room"],))
                pair, = self.page(**query)
                event, = self.page("events", **query)
                album, = self.page("rooms", resolve=self.resolve)
                ref = dict(memory_id=good["id"], rev=1)
                self.assertEqual(pair["games"], [dict(game_type="beacon", count=1, ref=ref)])
                self.assertEqual(event["ref"], ref)
                self.assertEqual(album["refs"], [ref])
                self.c.rollback()
        restored, = self.page(**query)
        self.assertEqual(restored["games"][0]["count"], 2)

    def test_verify_once_per_room_for_all_directions_and_retry_another_round(self):
        first, second = self.game(("Alpha", "Beta", "Gamma"), game="millions")
        later, _ = self.game(("Alpha", "Beta", "Gamma"), game="millions")
        self.c.execute("UPDATE bond_memories SET body='invalid' WHERE id=?", (first["id"],))
        calls = []

        def check(ref, audience):
            calls.append(ref["memory_id"])
            return self.resolve(ref, audience)

        pairs = self.page(resolve=check)
        self.assertEqual(calls, [first["id"], second["id"], later["id"]])
        self.assertEqual(len(pairs), 6)
        for pair in pairs:
            self.assertEqual(pair["games"], [dict(game_type="millions", count=2,
                                                 ref=dict(memory_id=later["id"], rev=1))])
        self.assertEqual(self.page(resolve=check, before=("Alpha", "Beta"), limit=2), pairs[1:3])
        self.assertEqual(self.page(resolve=check, peer="Beta"), [p for p in pairs if p["peer"] == "Beta"])
        self.assertEqual(self.page(resolve=check, owner="Alpha", until=30), [])

    def test_stale_projection_and_wrong_audience_never_enter_a_count_or_a_page(self):
        event, = self.game(rounds=1)
        self.game(("Alpha", "Gamma"), rounds=1, start=10)
        ref = dict(memory_id=event["id"], rev=1)
        for bad in (dict(ref=dict(ref, rev=2)), dict(room=2), dict(round=2), dict(game_type="wolf"),
                    dict(body=""), dict(witnesses=["Alpha", "missing"]), dict(witnesses=["Beta", "Gamma"])):
            def check(key, audience):
                fact = self.resolve(key, audience)
                return dict(fact, **bad) if key == ref else fact

            with self.subTest(bad=bad):
                pair, = self.page(resolve=check, limit=1)
                self.assertEqual((pair["owner"], pair["peer"]), ("Alpha", "Gamma"))
                self.assertEqual(self.page("events", owner="Alpha", peer="Beta", resolve=check), [])
                self.assertEqual(self.page("rooms", member="Beta", resolve=check), [])

    def test_verified_page_keeps_only_the_smallest_keys_and_reuses_a_rating_event(self):
        self.game(("Gamma", "beta"), rounds=1)
        self.game(("Beta", "Gamma"), rounds=1)
        event, = self.game(rounds=1)
        self.note(70, {"trust": 1}, event)
        calls = []

        def check(ref, audience):
            calls.append(ref["memory_id"])
            return self.resolve(ref, audience)

        pairs = self.page(audience=(), resolve=check, limit=2)
        self.assertEqual([(r["owner"], r["peer"]) for r in pairs], [("Alpha", "Beta"), ("Beta", "Alpha")])
        calls.clear()
        edge, = self.page(private="Alpha", resolve=check)
        self.assertEqual(edge["impressions"][0]["tags"], {"trust": 1})
        self.assertEqual(calls, [event["id"]])
        self.assertNotIn("body", json.dumps(edge))

    def test_rejected_refs_do_not_hide_valid_ratings_or_fill_a_page(self):
        valid, = self.game(rounds=1)
        older = self.note(40, {"trust": -1}, valid)
        recent = self.note(45, {"trust": 1})
        stale, = self.game(rounds=1, start=50)
        self.note(70, {"trust": -1}, stale)
        query = dict(private="Alpha", owner="Alpha", peer="Beta")
        for error in (LookupError, PermissionError, ValueError):
            def check(ref, audience):
                if ref["memory_id"] == stale["id"]:
                    raise error
                return self.resolve(ref, audience)

            with self.subTest(error=error):
                pair, = self.page(resolve=check, **query)
                self.assertEqual([n["memory_ref"]["memory_id"] for n in pair["impressions"]],
                                 [recent["id"], older["id"]])
                event, = self.page("events", resolve=check, limit=1, **query)
                self.assertEqual(event["memory_ref"]["memory_id"], recent["id"])
                album, = self.page("rooms", resolve=check, limit=1)
                self.assertEqual(album["room"], valid["origin"]["room"])

    def test_disabled_members_only_in_verified_host_history(self):
        first, second = self.game()
        self.profiles["Beta"]["enabled"] = False
        query = dict(owner_history=True, resolve=self.resolve)
        album, = self.page("rooms", (), member="Beta", **query)
        self.assertEqual([r["memory_id"] for r in album["refs"]], [first["id"], second["id"]])
        self.assertEqual(self.page("rooms", (), resolve=self.resolve), [])
        self.assertEqual(self.page("pairs", (), resolve=self.resolve), [])
        self.assertEqual(self.page("events", owner="Alpha", peer="Beta", resolve=self.resolve), [])
        self.assertRaises(PermissionError, self.page, "rooms", ("Alpha",), **query)
        self.assertRaises(PermissionError, self.page, "rooms", (), private="Beta", **query)
        self.assertRaises(PermissionError, self.page, "pairs", (), **query)
        self.assertRaises(PermissionError, self.page, "events", (), owner="Alpha", peer="Beta", **query)
        self.assertRaises(PermissionError, self.page, "rooms", (), owner_history=True)
        del self.profiles["Beta"]
        self.assertEqual(self.page("rooms", (), **query), [])

    def test_directional_private_tags_do_not_change_the_number_of_shared_games(self):
        first, second = self.game()
        self.game(game="millions", members=("Alpha", "Beta", "Gamma"))
        older = self.note(61, {"trust": -1}, first)
        newer = self.note(62, {"trust": 1, "cooperation": 1}, second)
        reverse = self.note(63, {"competition": -1}, second, owner="Beta", peer="Alpha")
        self.note(64, {}, owner="Alpha", peer="Gamma")
        a, = self.page(private="Alpha", owner="Alpha", peer="Beta")
        self.assertEqual([(g["game_type"], g["count"]) for g in a["games"]], [("beacon", 1), ("millions", 1)])
        self.assertEqual([r["memory_ref"]["memory_id"] for r in a["impressions"]], [newer["id"], older["id"]])
        self.assertEqual(a["impressions"][0]["ref"], {"memory_id": second["id"], "rev": 1})
        b, = self.page(audience=("Beta",), private="Beta", owner="Beta", peer="Alpha")
        self.assertEqual([r["memory_ref"]["memory_id"] for r in b["impressions"]], [reverse["id"]])
        for audience in ((), ("Alpha",), ("Alpha", "Beta")):
            public, = self.page(audience=audience, owner="Alpha", peer="Beta")
            self.assertNotIn("impressions", public)
            self.assertEqual(a["games"], public["games"])
        self.assertRaises(PermissionError, self.page, audience=("Alpha", "Beta"), private="Alpha")
        self.assertRaises(PermissionError, self.page, private="Beta", owner="Beta")
        self.assertRaises(PermissionError, self.page, private="Alpha", owner="Beta")
        filtered, = self.page(audience=("Gamma",), owner="Alpha", peer="Beta")
        self.assertEqual([(g["game_type"],g["count"]) for g in filtered["games"]], [("millions",1)])

    def test_album_filters_before_grouping_and_seeks_by_table_time_then_room(self):
        first = self.game(start=50)
        second = self.game(start=50)
        self.game(("Gamma", "Beta"), start=60)
        self.game(("Gamma", "Beta", "Alpha"), game="millions", start=70)
        self.profiles["Gamma"]["enabled"] = False
        newest, = self.page("rooms", limit=1, member="Beta")
        self.assertEqual((newest["at"], newest["room"], newest["game_type"]), (50, 2, "beacon"))
        self.assertEqual([r["memory_id"] for r in newest["refs"]], [e["id"] for e in second])
        self.assertEqual(self.page("rooms", until=50), [])
        self.assertEqual(self.page("rooms", since=51), [])
        self.assertEqual(self.page("rooms", room=2, game_type="beacon"), [newest])
        earlier, = self.page("rooms", since=50, until=51, before=(50,2,"beacon"), limit=1)
        self.assertEqual([r["memory_id"] for r in earlier["refs"]], [e["id"] for e in first])
        self.assertEqual(self.page("rooms", before=(50,1,"beacon")), [])
        self.assertEqual(self.page("rooms", member="beta"), [])
        self.assertEqual(self.page("rooms", game_type="millions"), [])

    def test_timeline_merges_distinct_references_without_body_or_updated_time(self):
        event, later = self.game(start=15)
        note = self.note(25, {"competition": 1}, event)
        chat = self.note(26, {"trust": -1})
        self.note(27, {})
        self.note(28, {"competition": -1}, later, owner="Beta", peer="Alpha")
        query = dict(owner="Alpha", peer="Beta", private="Alpha")
        one = self.page("events", limit=2, **query)
        self.assertEqual([i["memory_ref"]["memory_id"] for i in one], [chat["id"], note["id"]])
        self.assertNotIn("ref", one[0])
        self.assertEqual(one[1]["ref"]["memory_id"], event["id"])
        two = self.page("events", before=(25,note["id"]), **query)
        self.assertEqual([i["ref"]["memory_id"] for i in two], [later["id"],event["id"]])
        self.assertEqual(self.page("events", since=26, **query), one[:1])
        self.assertEqual(self.page("events", game_type="beacon", until=26, **query), one[1:]+two)
        self.assertFalse(self.page("events", game_type="millions", **query))
        bonds.revise(self.c, note["id"], 1, "修订", tags={"cooperation": 1})
        changed = self.page("events", before=(26,chat["id"]), limit=1, **query)[0]
        self.assertEqual((changed["at"],changed["memory_ref"]["rev"],changed["tags"]),
                         (25, 2, {"cooperation": 1}))
        bonds.forget(self.c, event["id"], 1)
        self.assertEqual(self.page("events", **query), one[:1]+two[:1])

    def test_private_edges_use_the_latest_two_for_each_axis_and_exact_binary_pair_cursor(self):
        notes = [self.note(79, {axis: sign}) for axis in ("cooperation", "trust", "competition")
                 for sign in (-1, 1, -1)]
        self.note(80, {"trust": 1}, peer="beta")
        self.note(81, {}, peer="Gamma")
        self.assertFalse(self.page(owner="Alpha"))
        first, = self.page(owner="Alpha", private="Alpha", limit=1)
        self.assertEqual((first["peer"], first["games"]), ("Beta", []))
        chosen = [n["memory_ref"]["memory_id"] for n in first["impressions"]]
        self.assertEqual(chosen, [notes[i]["id"] for i in (8,7,5,4,2,1)])
        last, = self.page(owner="Alpha", private="Alpha", before=("Alpha","Beta"), limit=1)
        self.assertEqual(last["peer"], "beta")
        self.assertFalse(self.page(owner="Alpha", private="Alpha", before=("Alpha","beta")))
        self.assertFalse(self.page(owner="Alpha", private="Alpha", game_type="beacon"))
        self.c.execute("DELETE FROM discussion_lines")
        self.assertFalse(self.page(owner="Alpha", private="Alpha"))

    def test_broken_game_links_and_disabled_or_missing_witnesses_do_not_become_private_edges(self):
        first, second = self.game()
        linked = self.note(60, {"trust": 1}, first)
        self.c.commit()
        for sql, key in (("UPDATE bond_memories SET rev=2 WHERE id=?", first["id"]),
                         ("UPDATE bond_memories SET tags='bad' WHERE id=?", linked["id"]),
                         ("DELETE FROM bond_witnesses WHERE agent='Alpha' AND memory=?", linked["id"]),
                         ("INSERT INTO bond_witnesses VALUES(?,'Gamma',2)", linked["id"]),
                         ("UPDATE wolf_rooms SET status='scoring' WHERE id=?", first["origin"]["room"])):
            with self.subTest(sql=sql):
                self.c.execute(sql, (key,))
                page = self.page("events", owner="Alpha", peer="Beta", private="Alpha")
                self.assertTrue(all("memory_ref" not in item for item in page))
                self.c.rollback()
        self.c.execute("UPDATE wolf_rooms SET status='playing' WHERE id=?", (second["origin"]["room"],))
        self.assertEqual(self.page(private="Alpha", owner="Alpha"), [])
        self.assertEqual(self.page("rooms"), [])

    def test_old_opinions_do_not_reopen_every_source_after_the_latest_two_valid_ratings(self):
        notes = [self.note(100 + i, {"trust": 1}) for i in range(80)]
        self.c.execute("ALTER TABLE discussion_lines ADD COLUMN present TEXT")
        self.c.execute("UPDATE discussion_lines SET present='[]' WHERE id=?", (notes[-1]["origin"]["line"],))
        self.c.execute("UPDATE bond_memories SET rev=1.5 WHERE id=?", (notes[-2]["id"],))
        self.c.execute("UPDATE bond_witnesses SET position=3 WHERE memory=? AND agent='Beta'", (notes[-3]["id"],))
        queries = []
        self.c.set_trace_callback(queries.append)
        pair, = self.page(private="Alpha")
        self.c.set_trace_callback(None)
        self.assertLess(len(queries), 50)
        self.assertEqual([n["memory_ref"]["memory_id"] for n in pair["impressions"]],
                         [notes[-4]["id"], notes[-5]["id"]])

    def test_free_room_uses_the_confirmed_line_audience_instead_of_the_whole_roster(self):
        self.c.executescript("""
            ALTER TABLE discussions ADD COLUMN roster_kind TEXT;
            ALTER TABLE discussions ADD COLUMN count INTEGER;
            ALTER TABLE discussions ADD COLUMN presence TEXT;
            ALTER TABLE discussion_lines ADD COLUMN present TEXT;
            ALTER TABLE discussion_lines ADD COLUMN rejoined TEXT;
            CREATE TABLE discussion_rosters(topic INTEGER,members TEXT,mode TEXT);
            INSERT INTO discussion_rosters VALUES(1,'["Alpha","Beta","Gamma"]','free');
            INSERT INTO discussion_lines VALUES(1,1,'Alpha','合成发言','["Alpha","Beta"]',NULL);
        """)
        active = room_presence.Presence(["Alpha", "Beta"])
        self.c.execute("INSERT INTO discussions VALUES(1,'Alpha','free',1,?)", (active.encode(),))
        args = dict(kind="impression", source="room", origin=dict(topic=1, line=1), agent="Alpha",
                    body="私人信息", tags={"trust": 1})
        self.assertRaises(ValueError, self.change, peer="Gamma", **args)
        self.change(peer="Beta", **args)
        self.profiles["Gamma"]["enabled"] = False
        item, = self.page(private="Alpha")
        self.assertEqual(item["peer"], "Beta")
        self.c.execute("""UPDATE discussion_lines SET present='["Alpha","Beta","Gamma"]'""")
        self.assertEqual(self.page(private="Alpha"), [])

    def test_sql_projection_is_read_only_and_never_opens_snapshots_or_opinion_text(self):
        first, _ = self.game()
        self.note(56, {"competition": 1}, first)
        self.note(57, {"cooperation": 1})
        self.c.commit()
        self.c.execute("PRAGMA query_only=ON")
        denied = {("wolf_rooms", "data"), ("bond_memories", "body"), ("discussion_lines", "body")}
        reads = set()

        def restrict(action, table, field, *unused):
            if action == sqlite3.SQLITE_READ:
                reads.add((table,field))
                if (table,field) in denied:
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        self.c.set_authorizer(restrict)
        self.assertEqual(len(self.page("rooms")), 1)
        self.assertEqual(len(self.page(owner="Alpha")), 1)
        self.assertNotIn(("bond_memories","tags"), reads)
        self.assertEqual(len(self.page("events", private="Alpha", owner="Alpha", peer="Beta")), 4)
        self.assertFalse(self.c.in_transaction)
