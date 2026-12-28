"""Synthetic archives matching the old seat, queue and notebook formats."""
from copy import deepcopy
from hashlib import sha256
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from game_archive import (ArchiveError, MissingTableExtension, dump_table, load_table,
                          unresolved_seats)
from game_registry import GAMES
import legacy_tables
import wolf_memory
from public_rounds import options, personal_options, review_options


PREFIX = {"wolf": "", "millions": "m_", "beacon": "b_"}
SIZES = {"wolf": 9, "millions": 3, "beacon": 2}
TEAM = {"Alpha": {}, "Beta": {}}
ADDON = SimpleNamespace(legacy_pair=("Former", "Other"),
                        legacy_table_members=tuple(f"Extra{i}" for i in range(7)))
MARKER = "旧档里的私有内容"


def sample_key(kind, agent, number=1):
    family = {"Alpha": "dragon", "Beta": "fish"}[agent]
    return f"{PREFIX[kind]}{family}{number:02d}_{sha256(agent.encode()).hexdigest()}"


def historical(table, *, version=1, with_instances=True):
    """Adapt a fresh synthetic deal without consulting the compatibility reader."""
    data = deepcopy(vars(table))
    kind = data.get("game_type", "wolf")
    data.pop("social", None)
    if version is None:
        data.pop("snapshot_version", None)
    else:
        data.update(snapshot_version=version, game_type=kind)
    for p in data["players"]:
        agent, number = p["agent"], p["id"]
        p["instance"] = sample_key(kind, agent, number) if agent and with_instances else ""
        data["minds"][str(number)].update(persona={"style": MARKER}, lessons=[MARKER], lesson="")
    return data


def old_deal(kind, *, agent="Alpha", version=1):
    """An entire historical AI table could belong to a single member."""
    seats = [dict(name=f"合成{i}", agent=f"Seat{i}") for i in range(SIZES[kind])]
    table = GAMES[kind].create(seats, {})
    for p in table.players:
        p["agent"] = agent
    return historical(table, version=version)


def advance_to_scoring(table):
    if getattr(table, "game_type", "wolf") == "wolf":
        table.finish(GAMES["wolf"].early_end)
    for _ in range(250):
        if table.status == "scoring":
            return
        op, seat = table.queue[0]
        if op == "talk":
            table.act(seat, "say", "一起来协作")
        else:
            table.act(seat, {"contribute": "power", "seal": "领航:0"}.get(op, "stay"))
    raise AssertionError("合成牌局未进入计分")


def complete_review(table):
    while table.queue:
        op, seat = table.queue[0]
        if op == "award":
            table.act(seat, str(seat), second=str(seat))
        else:
            table.act(seat, "review")


def insert_room(c, table):
    return c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                        VALUES(?,?,?,?,?)""", (len(table.players), table.status, table.result,
                                               json.dumps(vars(table)), table.game_type)).lastrowid


def seed_notebook(c, kind, *, versions=True):
    """Add two old settlements, with one strategy linked only to the first."""
    c.execute("""CREATE TABLE IF NOT EXISTS wolf_lessons(
        id INTEGER PRIMARY KEY AUTOINCREMENT, instance TEXT NOT NULL, body TEXT NOT NULL,
        source TEXT NOT NULL, room INTEGER, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        edited TEXT, UNIQUE(instance,body))""")
    c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS wolf_lesson_auto ON wolf_lessons(room,instance)
                 WHERE source='agent'""")
    if versions:
        c.execute("""CREATE TABLE IF NOT EXISTS wolf_lesson_versions(
          lesson INTEGER NOT NULL REFERENCES wolf_lessons(id) ON DELETE CASCADE,
          version INTEGER NOT NULL, body TEXT NOT NULL, changed TEXT NOT NULL, restored_from INTEGER,
          PRIMARY KEY(lesson,version)) WITHOUT ROWID""")
    table = load_table(old_deal(kind))
    advance_to_scoring(table)
    complete_review(table)
    key = table.players[0]["instance"]
    mind = table.minds["1"]
    mind.update(lesson=MARKER, lesson_status="saved")
    first = insert_room(c, table)
    mind["lesson"] = "另一个原文"
    second = insert_room(c, table)
    text = "手工修订" if versions else MARKER
    note = c.execute("""INSERT INTO wolf_lessons(instance,body,source,room,created,edited)
                        VALUES(?,?,'agent',?,'t1',?)""",
                     (key, text, first, "t2" if versions else None)).lastrowid
    if versions:
        c.executemany("""INSERT INTO wolf_lesson_versions(lesson,version,body,changed)
                         VALUES(?,?,?,?)""", [(note, 1, MARKER, "t1"), (note, 2, text, "t2")])
    return first, second, key


class FrozenMapping(unittest.TestCase):
    def test_every_old_fixed_key_needs_its_original_owner_game_and_range(self):
        with patch.object(legacy_tables, "local", ADDON):
            count = 0
            for kind, size in (("wolf", 12), ("millions", 8), ("beacon", 6)):
                for agent in ADDON.legacy_pair + ADDON.legacy_table_members:
                    family = {"Former": "dragon", "Other": "fish"}.get(agent, "oc_" + agent.lower())
                    for number in range(size + 2):
                        key = f"{PREFIX[kind]}{family}{number:02d}"
                        valid = 1 <= number <= size
                        count += valid
                        self.assertEqual(legacy_tables.owns_instance(kind, key, agent), valid)
                        self.assertEqual(legacy_tables.known_instance(key, {agent: {}}), valid)
                        self.assertFalse(legacy_tables.owns_instance(kind, key, "Alpha"))
                        for other in set(SIZES) - {kind}:
                            self.assertFalse(legacy_tables.owns_instance(other, key, agent))
            self.assertEqual(count, 234)

    def test_portable_keys_do_not_change_when_extension_appears(self):
        for extension in (None, ADDON):
            with patch.object(legacy_tables, "local", extension):
                for kind in SIZES:
                    for agent in TEAM:
                        key = sample_key(kind, agent)
                        self.assertTrue(legacy_tables.owns_instance(kind, key, agent))
                        self.assertFalse(legacy_tables.owns_instance(kind, key[:-1], agent))
                        self.assertFalse(legacy_tables.owns_instance(kind, key.split("01_")[0] + "01", agent))
                    for agent in ("Custom", "自定义成员", "guest:1"):
                        digest = sha256(agent.encode()).hexdigest()
                        families = ("dragon", "fish")
                        family = int(digest[0], 16) % 2
                        key = f"{PREFIX[kind]}{families[family]}01_{digest}"
                        self.assertTrue(legacy_tables.owns_instance(kind, key, agent))
                        self.assertTrue(legacy_tables.known_instance(key, {agent: {}}))
                        self.assertFalse(legacy_tables.owns_instance(kind, key, agent + "x"))
                        self.assertFalse(legacy_tables.known_instance(key, TEAM))
                        self.assertFalse(legacy_tables.owns_instance(
                            kind, key.replace(families[family], families[1-family]), agent))

    def test_reinstalling_the_missing_mapping_resumes_the_exact_seats(self):
        for kind in SIZES:
            data = old_deal(kind)
            for p in data["players"]:
                p.update(agent="Former", instance=f"{PREFIX[kind]}dragon{p['id']:02d}")
            with patch.object(legacy_tables, "local", None):
                with self.assertRaisesRegex(MissingTableExtension, "1"):
                    load_table(data)
            with patch.object(legacy_tables, "local", ADDON):
                table = load_table(data)
                self.assertEqual(table.players, data["players"])
                self.assertEqual(table.queue, data["queue"])
                self.assertFalse(unresolved_seats(table, {"Former": {}}))
                self.assertEqual(unresolved_seats(table, TEAM), tuple(range(1, SIZES[kind] + 1)))

    def test_old_duplicate_agents_are_preserved_but_keys_cannot_be_shared(self):
        for kind in SIZES:
            data = old_deal(kind)
            table = load_table(data)
            self.assertEqual(table.players, data["players"])
            self.assertEqual(unresolved_seats(table, TEAM), ())
            self.assertEqual(unresolved_seats(table, {"Alpha": {"enabled": False}}),
                             tuple(range(1, SIZES[kind] + 1)))
            data["players"][1]["instance"] = data["players"][0]["instance"]
            self.assertRaises(ArchiveError, load_table, data)

    def test_no_guessing_from_the_display_name_or_other_seats(self):
        table = load_table(old_deal("beacon"))
        table.players[1]["instance"] = ""
        self.assertEqual(unresolved_seats(table, TEAM), (2,))
        table.players[0]["instance"] = ""
        self.assertEqual(unresolved_seats(table, TEAM), ())
        table.players[0].update(agent="Unknown", name="Alpha")
        self.assertIn(1, unresolved_seats(table, dict(TEAM, Unknown={})))

    def test_unversioned_and_v1_recover_before_and_during_scoring(self):
        for version in (None, 1):
            for kind in SIZES:
                with self.subTest(version=version, kind=kind):
                    data = old_deal(kind, version=version)
                    original = deepcopy(data)
                    table = load_table(data)
                    self.assertEqual(data, original)
                    self.assertEqual(getattr(table, "snapshot_version", None), version)
                    advance_to_scoring(table)
                    raw = json.loads(dump_table(table))
                    self.assertEqual(raw["snapshot_version"], 1)
                    restored = load_table(raw)
                    self.assertEqual(restored.queue, table.queue)
                    self.assertEqual(restored.players, table.players)
                    self.assertEqual(restored.minds, table.minds)
                    if kind != "wolf":
                        skipped = deepcopy(restored)
                        skipped.skip_review()
                        self.assertEqual(load_table(vars(skipped)).status, "ended")
                    complete_review(restored)
                    self.assertEqual(load_table(vars(restored)).status, "ended")


class HistoricalSources(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE wolf_rooms(id INTEGER PRIMARY KEY, created TEXT,
            size INTEGER, status TEXT, result TEXT, data TEXT, game_type TEXT)""")

    def test_sealed_versions_are_checked_against_the_original_not_the_edited_text(self):
        first, second, key = seed_notebook(self.db, "beacon")
        tables = {"wolf_rooms", "wolf_lessons", "wolf_lesson_versions"}
        self.assertEqual(wolf_memory.verify_rooms(self.db, tables, TEAM), (2, []))
        self.db.execute("UPDATE wolf_lessons SET room=? WHERE room=? AND instance=?", (second, first, key))
        self.assertRaises(ValueError, wolf_memory.verify_rooms, self.db, tables, TEAM)

    def test_a_single_member_can_review_but_cannot_create_a_shared_memory(self):
        for kind, count in (("wolf", 1), ("millions", 6), ("beacon", 3)):
            seats = [dict(agent="Alpha", name="甲")]
            seats += [dict(agent=None, name=f"真人{i}", peer=f"p{i}") for i in range(1, SIZES[kind])]
            table = load_table(historical(GAMES[kind].create(seats, {})))
            self.assertRaises(ValueError, review_options, table, TEAM)
            advance_to_scoring(table)
            provisional = review_options(table, TEAM)
            self.assertEqual(len(provisional), count)
            self.assertNotIn(MARKER, json.dumps(provisional, ensure_ascii=False))
            pending = insert_room(self.db, table)
            self.assertRaises(ValueError, personal_options, self.db, TEAM, pending, "Alpha")
            complete_review(table)
            room = insert_room(self.db, table)
            self.assertEqual(personal_options(self.db, TEAM, room, "Alpha"), provisional)
            self.assertRaises(ValueError, personal_options, self.db, TEAM, room, "Beta")
            self.assertRaises(ValueError, options, self.db, TEAM, room)

    def test_duplicate_members_cannot_inherit_seat_specific_suggestions(self):
        table = load_table(old_deal("millions"))
        advance_to_scoring(table)
        self.assertRaises(ValueError, review_options, table, TEAM)
        complete_review(table)
        room = insert_room(self.db, table)
        self.assertRaises(ValueError, personal_options, self.db, TEAM, room, "Alpha")

    def test_a_shared_replay_deduplicates_verified_legacy_seats(self):
        data = old_deal("millions")
        data["players"][1].update(agent="Beta", instance=sample_key("millions", "Beta"))
        table = load_table(data)
        advance_to_scoring(table)
        table.skip_review()
        room = insert_room(self.db, table)
        self.db.execute("PRAGMA query_only=ON")
        facts = options(self.db, TEAM, room)
        self.assertEqual([f["witnesses"] for f in facts], [["Alpha", "Beta"]] * 6)
        self.assertNotIn(MARKER, json.dumps(facts, ensure_ascii=False))


class VersionBoundary(unittest.TestCase):
    def setUp(self):
        # Use a literal AP1 wire shape rather than relying on constructor defaults.
        seats = [dict(name="同名", agent=f"ap{i}") for i in range(9)]
        data = vars(GAMES["wolf"].create(seats, {}))
        data.update(game_type="wolf", snapshot_version=2)
        data.pop("social", None)
        for p in data["players"]:
            p.pop("instance", None)
        data["minds"] = {str(i): dict(reads=[], note="", day=0, period="") for i in range(1, 10)}
        self.data = data

    def test_v2_uses_stable_unique_ids_and_explicit_boolean_social(self):
        self.assertIs(load_table(self.data).social, False)
        table = load_table(dict(self.data, social=True))
        self.assertTrue(load_table(json.loads(dump_table(table))).social)
        for value in (1, "false", None, []):
            self.assertRaises(ArchiveError, load_table, dict(self.data, social=value))
        for agent in ("ap1", "我", " ", "a ", ""):
            data = deepcopy(self.data)
            data["players"][0]["agent"] = agent
            self.assertRaises(ArchiveError, load_table, data)
        legacy = load_table(dict(old_deal("wolf"), social=True))
        self.assertFalse(getattr(legacy, "social", False))
        self.assertNotIn("social", json.loads(dump_table(legacy)))

    def test_writes_cannot_downgrade_a_live_room_or_embed_a_stale_seat(self):
        table = load_table(self.data)
        table.snapshot_version = 1
        self.assertRaises(ArchiveError, dump_table, table)
        for bad in (dict(name=" "), dict(name="bad\nname"), dict(agent=None, peer=" ")):
            table = load_table(self.data)
            table.players[1].update(bad)
            self.assertRaises(ArchiveError, dump_table, table)
        old = load_table(old_deal("wolf"))
        old.players[0]["instance"] = sample_key("beacon", "Alpha")
        self.assertRaises(ArchiveError, dump_table, old)

    def test_v2_cannot_smuggle_retired_fields_or_claim_legacy_validation(self):
        for key in ("persona", "lesson", "lessons", "lesson_status", "instance", "instances"):
            for target in ("seat", "mind", "table"):
                data = deepcopy(self.data)
                node = {"seat": data["players"][0], "mind": data["minds"]["1"], "table": data}[target]
                node[key] = ""
                self.assertRaises(ArchiveError, load_table, data)
        for version in (1, 0, 3, "2", 2.0, True, None):
            self.assertRaises(ArchiveError, load_table, dict(self.data, snapshot_version=version))
        self.assertRaises(ArchiveError, load_table, dict(old_deal("wolf"), snapshot_version=2))
