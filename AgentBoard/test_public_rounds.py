"""Use real engines and synthetic SQLite archives, with no model or user data."""
import json
import random
import sqlite3
import unittest
from unittest.mock import patch

import bonds
import experiences
from game_archive import dump_table, load_table
from game_registry import GAMES
from public_rounds import options, personal_options, review_options, summary
from test_legacy_tables import historical, old_deal, sample_key


TEAM = {"Alpha": {}, "Beta": {}, "Gamma": {}}
MARKER = "不得转存"


def deal(kind, agents=None, **rules):
    agents = agents or ["Beta", "Alpha", None, None, None]
    if kind == "wolf":
        agents = agents + [None] * (9 - len(agents))
    seats = []
    for i, agent in enumerate(agents):
        seat = dict(name=f"{MARKER}昵称{i}", agent=agent)
        if agent is None and i != agents.index(None):
            seat["peer"] = f"{MARKER}访客{i}"
        seats.append(seat)
    table = GAMES[kind].create(seats, rules)
    table.minds["1"]["note"] = MARKER
    return table


def play_round(table):
    number = table.round
    while table.status == "playing" and table.round == number:
        op, actor = table.queue[0]
        if op == "talk":
            table.act(actor, "say", MARKER)
        elif op == "contribute":
            table.act(actor, "power")
        elif op == "seal":
            table.act(actor, "鉴宝:0" if actor == 1 and number == 1 else "领航:0")
        else:
            table.act(actor, "stay", MARKER if op == "negotiate" else "")


def finish_wolf(table):
    rng = random.Random(1211)
    for _ in range(600):
        if table.status == "ended":
            return
        table.paused = False
        op, actor = table.queue[0]
        choices = list(table.options())
        table.act(actor, rng.choice(choices), MARKER, choices[0] if op == "award" else "")
    raise AssertionError("狼人杀未按预期结束")


class PublicRounds(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE wolf_rooms(id INTEGER PRIMARY KEY, created TEXT,
            size INTEGER, status TEXT, result TEXT, data TEXT, game_type TEXT)""")

    def store(self, table):
        raw = dump_table(table)
        return self.db.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
            VALUES(?,?,?,?,?)""", (len(table.players), table.status, table.result,
                                    raw, table.game_type)).lastrowid

    def memories(self, table, count):
        room = self.store(table)
        rows = options(self.db, TEAM, room)
        self.assertEqual([row["round"] for row in rows], list(range(1, count + 1)))
        for row in rows:
            self.assertEqual(set(row), {"body", "round", "witnesses"})
            self.assertEqual(row["witnesses"], ["Beta", "Alpha"])
            self.assertTrue(0 < len(row["body"]) <= 240)
        self.assertNotIn(MARKER, json.dumps(rows, ensure_ascii=False))
        return rows

    def test_beacon_returns_public_totals_only_after_review(self):
        table = deal("beacon")
        for _ in range(3):
            play_round(table)
        self.assertRaises(ValueError, options, self.db, TEAM, self.store(table))
        table.skip_review()
        rows = self.memories(table, 3)
        public = table.view(peer=MARKER + "访客4")["ledger"]
        for row, entry in zip(rows, public):
            self.assertIn(f"供能 {entry['power']}/{entry['station']['power']}", row["body"])
            self.assertIn(f"校光 0/{entry['station']['focus']}", row["body"])
            self.assertIn("未点亮", row["body"])

    def test_auction_excludes_bids_names_and_even_public_free_text(self):
        table = deal("millions")
        table.say(MARKER, to=1)
        for _ in range(6):
            play_round(table)
        table.skip_review()
        rows = self.memories(table, 6)
        self.assertIn("1 人获聘", rows[0]["body"])
        self.assertIn(f"分得 {table.ledger[0]['share']} 百万", rows[0]["body"])
        self.assertIn("无人获聘", rows[1]["body"])
        for row in rows:
            self.assertNotIn("鉴宝", row["body"])
            self.assertNotIn("号", row["body"])

    def test_wolf_only_reports_the_outcome_even_after_identities_are_revealed(self):
        for rule in ("屠边", "屠城"):
            with self.subTest(rule=rule), patch("werewolf.RNG", random.Random(0)):
                table = deal("wolf", win=rule)
                finish_wolf(table)
                body = self.memories(table, 1)[0]["body"]
                self.assertIn("9 人", body)
                self.assertIn(rule, body)
                self.assertIn(table.result, body)
                self.assertNotRegex(body, r"号|身份|MVP|预言家|女巫|猎人")
                table.sheriff = True
                self.assertNotIn("警长", self.memories(table, 1)[0]["body"])
        table = deal("wolf")
        table.finish(GAMES["wolf"].early_end)
        self.assertRaises(ValueError, options, self.db, TEAM, self.store(table))
        finish_wolf(table)
        self.assertIn("平局", self.memories(table, 1)[0]["body"])
        table.result = MARKER
        self.assertIn("对局已结束", self.memories(table, 1)[0]["body"])

    def test_wolf_requires_one_consistent_public_judge_reveal(self):
        table = deal("wolf")
        table.finish(GAMES["wolf"].early_end)
        finish_wolf(table)
        index = table.report_end - 1
        reveal = table.log[index].copy()
        result = table.result

        def check_fallback():
            body = self.memories(table, 1)[0]["body"]
            self.assertIn("对局已结束", body)
            self.assertNotRegex(body, "获胜|平局|提前|身份|号")

        table.result = "狼人阵营获胜"
        check_fallback()
        # Changing both strings cannot turn an intact starting deck into a win.
        table.log[index]["text"] = reveal["text"].replace(result, table.result)
        check_fallback()
        table.result = result
        for edit in (dict(author=1), dict(ch="audit"), dict(day=table.day + 1),
                     dict(text=MARKER), dict(text=reveal["text"] + MARKER)):
            with self.subTest(edit=tuple(edit)):
                table.log[index] = dict(reveal, **edit)
                check_fallback()
        table.log[index] = reveal
        table.log.append(reveal.copy())
        check_fallback()
        table.log.pop()
        table.report_end += 1
        check_fallback()
        del table.report_end
        check_fallback()

    def test_early_finish_uses_only_completed_rounds(self):
        for kind in ("beacon", "millions"):
            with self.subTest(kind=kind):
                table = deal(kind)
                table.finish(MARKER)
                self.assertRaises(ValueError, options, self.db, TEAM, self.store(table))
                table = deal(kind)
                play_round(table)
                table.finish(MARKER)
                item, = self.memories(table, 1)
                self.assertIn("提前结束", item["body"])

    def test_legacy_wolf_without_type_column_is_read_without_migrating(self):
        table = deal("wolf")
        table.finish(GAMES["wolf"].early_end)
        finish_wolf(table)
        data = historical(table, version=None, with_instances=False)
        del data["report_end"], data["game_type"]
        for p in data["players"]:
            p.pop("instance", None)
        raw = json.dumps(data, ensure_ascii=False)
        self.db.execute("ALTER TABLE wolf_rooms RENAME TO new_rooms")
        self.db.execute("""CREATE TABLE wolf_rooms(id INTEGER PRIMARY KEY, created TEXT,
            size INTEGER, status TEXT, result TEXT, data TEXT)""")
        self.db.execute("""INSERT INTO wolf_rooms(id, size, status, result, data)
            VALUES(1, 9, 'ended', ?, ?)""", (table.result, raw))
        self.db.execute("PRAGMA query_only=ON")
        item, = options(self.db, TEAM, 1)
        self.assertEqual(item["witnesses"], ["Beta", "Alpha"])
        self.assertIn("平局", item["body"])

    def test_witnesses_require_validated_seats_except_pre_instance_controllers(self):
        table = deal("beacon")
        play_round(table)
        table.finish(MARKER)
        table = load_table(historical(table))
        table.players[0].update(agent="Gamma", instance="")
        self.assertRaises(ValueError, options, self.db, TEAM, self.store(table))
        table.players[0]["agent"] = "Beta"
        self.assertRaises(ValueError, options, self.db, TEAM, self.store(table))
        for p in table.players:
            p["instance"] = ""
        table.players[0]["agent"] = "Gamma"
        self.assertRaises(ValueError, options, self.db, TEAM, self.store(table))
        table.players[0]["agent"] = "Beta"
        self.memories(table, 1)

    def test_missing_profiles_or_insufficient_distinct_participants(self):
        self.assertRaises(ValueError, deal, "beacon", ["Beta", "Beta"])
        for table in (load_table(old_deal("beacon", agent="Beta")), deal("beacon", [None, None]),
                      deal("beacon", ["Beta", None])):
            play_round(table)
            table.finish(MARKER)
            self.assertRaises(ValueError, options, self.db, TEAM, self.store(table))
        table = deal("beacon", ["Beta", "Alpha", "Gamma"])
        play_round(table)
        table.finish(MARKER)
        room = self.store(table)
        self.assertRaises(ValueError, options, self.db, {"Beta": {}, "Gamma": {}}, room)
        self.assertRaises(ValueError, options, self.db, dict(TEAM, Gamma=None), room)
        team = dict(TEAM, Beta={"enabled": False})
        self.assertEqual(options(self.db, team, room)[0]["witnesses"], ["Beta", "Alpha", "Gamma"])

    def test_reject_invalid_in_progress_or_damaged_room_without_writes(self):
        table = deal("beacon")
        play_round(table)
        playing = self.store(table)
        table.finish(MARKER)
        ended = self.store(table)
        bad = self.store(table)
        self.db.execute("UPDATE wolf_rooms SET data=? WHERE id=?", (MARKER, bad))
        mismatch = self.store(table)
        self.db.execute("UPDATE wolf_rooms SET game_type='wolf' WHERE id=?", (mismatch,))
        table.ledger[0]["power"] += 1
        forged = self.store(table)
        self.db.commit()
        self.db.execute("PRAGMA query_only=ON")
        for key in (True, None, 0, -1, 2**80, "2", 98765, playing, bad, mismatch, forged):
            with self.subTest(room=key), self.assertRaises(ValueError) as exc:
                options(self.db, TEAM, key)
            self.assertNotIn(MARKER, str(exc.exception))
        self.assertEqual(len(options(self.db, TEAM, ended)), 1)
        self.assertFalse(self.db.in_transaction)

    def test_solo_review_uses_validated_public_facts_before_and_after_commit(self):
        for kind in ("beacon", "millions", "wolf"):
            with self.subTest(kind=kind):
                table = deal(kind, ["Alpha", None, None])
                self.assertRaises(ValueError, review_options, table, TEAM)
                if kind == "wolf":
                    table.finish(GAMES[kind].early_end)
                else:
                    for _ in range(table.rounds):
                        play_round(table)
                self.assertEqual(table.status, "scoring")
                result = review_options(table, TEAM)
                self.assertNotIn(MARKER, json.dumps(result, ensure_ascii=False))
                self.assertEqual(result[0]["witnesses"], ["Alpha"])
                self.assertRaises(ValueError, personal_options, self.db, TEAM, self.store(table), "Alpha")
                if kind == "wolf":
                    finish_wolf(table)
                else:
                    table.skip_review()
                room = self.store(table)
                self.assertRaises(ValueError, options, self.db, TEAM, room)
                self.assertRaises(ValueError, personal_options, self.db, TEAM, room, "Beta")
                self.assertRaises(ValueError, personal_options, self.db, {"Alpha": {"enabled": False}},
                                  room, "Alpha")
                self.assertEqual(personal_options(self.db, TEAM, room, "Alpha"), result)

    def test_forged_live_or_saved_totals_never_become_review_sources(self):
        table = deal("beacon")
        for _ in range(table.rounds):
            play_round(table)
        table.ledger[0]["power"] += 1
        self.assertRaises(ValueError, review_options, table, TEAM)
        table.skip_review()
        room = self.store(table)
        self.assertRaises(ValueError, personal_options, self.db, TEAM, room, "Alpha")

    def test_old_early_end_memories_can_still_verify_against_the_exact_original_text(self):
        bonds.initialize(self.db)
        for kind in ("beacon", "millions"):
            with self.subTest(kind=kind):
                table = deal(kind)
                play_round(table)
                table.finish(GAMES[kind].early_end)
                old = load_table(historical(table))
                room = self.store(old)
                if kind == "beacon":
                    entry = table.ledger[0]
                    station = entry["station"]
                    body = (f"灯塔接力第 1 轮，团队供能 {entry['power']}/{station['power']} 点，"
                            f"校光 0/{station['focus']} 点，未点亮灯塔。")
                else:
                    pool = table.ledger[0]["contract"]["pool"]
                    body = f"百万美金第 1 轮，委托金 {pool} 百万，1 人获聘，每人分得 {pool} 百万。"
                bonds.save(self.db, source="game", origin={"room": room, "round": 1},
                           kind="event", witnesses=["Beta", "Alpha"], body=body)
                experiences.validate(self.db, TEAM, [])
                self.assertEqual(options(self.db, TEAM, room)[0]["body"], body)

    def test_summary_is_read_only_fresh_and_supports_a_skipped_review(self):
        cases = []
        for kind in GAMES:
            table = deal(kind)
            if kind == "wolf":
                finish_wolf(table)
            else:
                for _ in range(table.rounds):
                    play_round(table)
                self.assertRaises(ValueError, summary, self.db, TEAM, self.store(table))
                table.skip_review()
            cases.append((kind, self.store(table)))
        self.db.commit()
        self.db.execute("PRAGMA query_only=ON")
        for kind, room in cases:
            with self.subTest(kind=kind):
                original = options(self.db, TEAM, room)
                expected = dict(game_type=kind, early=False, automatic=True, options=original)
                rows = summary(self.db, TEAM, room)
                self.assertEqual(rows, expected)
                rows["options"][0]["witnesses"].append("Gamma")
                rows["options"].pop()
                self.assertEqual(summary(self.db, TEAM, room), expected)
                inactive = dict(TEAM, Alpha={"enabled": False})
                self.assertEqual(summary(self.db, inactive, room), dict(expected, automatic=False))
                self.assertRaises(ValueError, summary, self.db, {"Alpha": {}}, room)
        self.assertFalse(self.db.in_transaction)

    def test_summary_distinguishes_early_endings_and_manual_legacy_outcomes(self):
        for kind in GAMES:
            with self.subTest(kind=kind):
                table = deal(kind)
                if kind != "wolf":
                    play_round(table)
                table.finish(GAMES[kind].early_end)
                if kind == "wolf":
                    finish_wolf(table)
                for snapshot in (table, load_table(historical(table))):
                    room = self.store(snapshot)
                    self.assertEqual(summary(self.db, TEAM, room),
                                     dict(game_type=kind, early=True, automatic=False,
                                          options=options(self.db, TEAM, room)))
                old = load_table(historical(deal(kind)))
                if kind == "wolf":
                    finish_wolf(old)
                else:
                    for _ in range(old.rounds):
                        play_round(old)
                    old.skip_review()
                info = summary(self.db, TEAM, self.store(old))
                self.assertFalse(info["early"])
                self.assertFalse(info["automatic"])

    def test_summary_never_automates_duplicates_or_unproven_outcomes(self):
        data = old_deal("millions")
        data["players"][1].update(agent="Beta", instance=sample_key("millions", "Beta"))
        table = load_table(data)
        for _ in range(table.rounds):
            play_round(table)
        table.skip_review()
        result = summary(self.db, TEAM, self.store(table))
        self.assertEqual(result["options"][0]["witnesses"], ["Alpha", "Beta"])
        self.assertFalse(result["automatic"])
        wolf = deal("wolf")
        finish_wolf(wolf)
        for row in (wolf.log[0], wolf.log[wolf.report_end - 1]):
            previous = row["text"]
            row["text"] = MARKER
            result = summary(self.db, TEAM, self.store(wolf))
            self.assertFalse(result["automatic"])
            self.assertNotIn(MARKER, json.dumps(result, ensure_ascii=False))
            row["text"] = previous
