"""Campaign capabilities are registered alongside tables, with no table fallback."""
from dataclasses import replace
import unittest

from game_registry import CAMPAIGNS, GAMES, REGISTRY, campaign_spec, game_spec, register


class EntryTests(unittest.TestCase):
    def test_each_mode_is_explicit_and_campaign_has_no_table_or_profile(self):
        entry = campaign_spec("trpg")
        self.assertEqual(entry.sizes, (1, 2, 3, 4, 5, 6))
        self.assertEqual(entry.default, 3)
        self.assertEqual(entry.page, "/trpg")
        self.assertEqual(entry.endpoint, "/api/campaign")
        self.assertIs(REGISTRY["trpg"], entry)
        self.assertNotIn("factory", entry.public())
        self.assertNotIn("players", entry.public())
        self.assertFalse(set(GAMES) & set(CAMPAIGNS))
        self.assertEqual(set(REGISTRY), set(GAMES) | set(CAMPAIGNS))
        self.assertFalse(hasattr(entry, "create"))
        self.assertFalse(hasattr(entry, "cards"))
        self.assertRaises(ValueError, game_spec, "trpg")
        for key in (*GAMES, "", None, [], {}):
            self.assertRaises(ValueError, campaign_spec, key)

    def test_campaign_does_not_enter_the_table_deserializer(self):
        from game_archive import load_table
        self.assertRaises(ValueError, load_table, {"game_type": "trpg"})

    def test_table_registration_uses_rules_without_any_game_character_directory(self):
        for key, rule in GAMES.items():
            with self.subTest(key=key):
                self.assertNotIn("cards", vars(rule))
                self.assertEqual(set(rule.public()), {"key", "name", "sizes", "default", "review", "skippable"})
                self.assertIn(rule.name, rule.rules)
                self.assertIn(rule.review, rule.rules)
                self.assertEqual(rule.skippable, key != "wolf")
                for size in rule.sizes:
                    seats = [dict(agent=f"member-{i}", name=f"玩家{i}") for i in range(size)]
                    table = rule.create(seats, {})
                    self.assertIsInstance(table, rule.engine)
                    self.assertEqual([p["agent"] for p in table.players], [s["agent"] for s in seats])
                    self.assertEqual(table.view(), rule.restore(vars(table)).view())
                with self.assertRaises(ValueError):
                    rule.create([], {})

    def test_new_declarations_reject_duplicate_keys_and_routes(self):
        entry = campaign_spec("trpg")
        extra = replace(entry, key="sample", endpoint="/api/campaign/sample")
        self.assertEqual(register(*REGISTRY.values(), extra)["sample"].page, "/sample")
        for change in (dict(key="wolf"), dict(key="trpg"), dict(key="../bad"), dict(default=0),
                       dict(key=None), dict(sizes=None), dict(name=None), dict(genre=" "), dict(endpoint=1),
                       dict(endpoint="/api/campaign"), dict(endpoint="/api/game"), dict(factory=None),
                       dict(sizes=(1, 3, 3)), dict(sizes=(1, True, 3))):
            with self.assertRaises(ValueError):
                register(*REGISTRY.values(), replace(extra, **change))

    def test_asset_registration_never_shadows_board_routes(self):
        from server import campaign_files, FILES
        entry = campaign_spec("trpg")
        extra = replace(entry, key="sample", endpoint="/api/campaign/sample")
        self.assertEqual(set(campaign_files([extra], FILES)),
                         {"/sample", "/sample.js", "/sample.css", "/sample.svg"})
        for key in ("app", "games", "trpg", "style"):
            self.assertRaises(ValueError, campaign_files, [replace(extra, key=key)], FILES)
