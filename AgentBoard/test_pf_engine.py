"""Real pinned evidence, no providers, no live saves or uncontrolled dice."""
from copy import deepcopy
from itertools import product
import json
import unittest
from unittest.mock import Mock

import pf_engine as pf
from pf_rules import RuleResolver


class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = RuleResolver()
        cls.addClassCleanup(cls.rules.close)

    def start(self, *builds):
        return pf.new_encounter(list(builds) or ["scholar"], self.rules)

    def act(self, state, move, *rolls):
        before = deepcopy(state)
        dice = Mock(side_effect=list(rolls))
        updated, event = pf.resolve(state, {"id": move}, dice, self.rules)
        self.assertEqual(before, state)
        self.assertEqual(dice.call_count, len(rolls))
        self.assertEqual([r["value"] for r in event["rolls"]], list(rolls))
        self.assertEqual([c.args[0] for c in dice.call_args_list], [r["sides"] for r in event["rolls"]])
        self.assertEqual(pf.apply_event(state, json.loads(json.dumps(event)), self.rules), updated)
        self.assertTrue(event["rule_ids"])
        return updated, event

    def reject(self, state, key):
        dice = Mock(side_effect=AssertionError("draw before validation"))
        with self.assertRaises(ValueError):
            pf.resolve(state, {"id": key}, dice, self.rules)
        dice.assert_not_called()

    def test_all_custom_combinations_validate_and_only_discrete_fields_are_admitted(self):
        valid = [dict(zip(pf.OPTIONS, values)) for values in product(*pf.OPTIONS.values())]
        self.assertEqual(len(valid), 720)
        ids = set()
        for n in range(0, len(valid), 6):
            group = valid[n:n+6]
            state = self.start(*group)
            for i, spec in enumerate(group, 1):
                actor = state["actors"][f"p{i}"]
                ids.add(actor["build_id"])
                self.assertEqual(len(actor["skills"]), 11)
                self.assertEqual(actor["attributes"]["int"], 4)
                self.assertEqual(actor["max_hp"], 14 + actor["attributes"]["con"] +
                                 int(spec["general"] == "toughness"))
                self.assertEqual(pf.ARMOR in actor["prepared"], spec["prepared"] == "armor")
                self.assertEqual(pf.PROJECTILE == actor["attack_cantrip"], spec["attack"] == "projectile")
                self.assertEqual(pf.CLUB == actor["weapon"], spec["weapon"] == "club")
        self.assertEqual(len(ids), len(valid))
        for bad in (None, {}, [], dict(valid[0], hp=99), dict(valid[0], level=7),
                    dict(valid[0], free="int"), dict(valid[0], prepared="breathe-fire"),
                    dict(valid[0], general="flying"), dict(valid[0], training=["arcana"])):
            with self.subTest(build=bad), self.assertRaises(ValueError):
                pf.preview(bad, self.rules)

    def test_legal_builds_and_prepared_spells(self):
        options = pf.build_options()
        builds = [p["id"] for p in options]
        self.assertEqual(builds, ["scholar", "sentinel", "duelist", "warder", "slinger"])
        state = self.start(*builds)
        a, b, c = (state["actors"][p] for p in ("p1", "p2", "p3"))
        self.assertEqual([(p["hp"], p["speed"], p["ac"], p["skills"]["intimidation"]) for p in (a, b, c)],
                         [(15, 30, 15, 5), (17, 25, 15, 4), (15, 30, 16, 4)])
        self.assertIn(pf.TOUGHNESS, b["rule_ids"])
        self.assertNotIn(pf.FLEET, b["rule_ids"])
        self.assertEqual(a["spell_dc"], 17)
        self.assertEqual(len(a["skills"]), 11)
        self.assertEqual(len(set(a["spellbook"])), 18)
        self.assertEqual(len(set(a["cantrips"])), 6)
        self.assertEqual((a["slots"], a["focus"], a["bond"]), (3, 1, 1))
        self.assertEqual(a["prepared"], [pf.BARRAGE] * 3)
        self.assertEqual(a["skills"]["arcana"], 7)
        for i, card in enumerate((a, b, c)):
            self.assertEqual(card["attributes"], options[i]["attributes"])
            self.assertEqual(sum(card["attributes"].values()), 9)
            self.assertEqual(card["boosts"], options[i]["boosts"])
            self.assertEqual(card["proficiencies"]["will"], 5)
        for bad in ([], ["scholar"] * 7, [None], ["level-20"], [{"level": 1}], True, "sentinel"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pf.new_encounter(bad, self.rules)

    def test_missing_or_incompatible_facts_cannot_grant_capabilities(self):
        def misplaced(key, kind=None):
            row = deepcopy(self.rules.get(key, kind=kind))
            if key == changed:
                row.update(patch)
            return row

        for changed, patch in (
            (pf.WIZARD, dict(remaster=False)), (pf.ARC, dict(version="future")),
            (pf.ARC, dict(level=True)), (pf.NATURAL_SKILL, dict(traits=[])),
            (pf.NATURAL_SKILL, dict(level=2)), (pf.ASSURANCE, dict(prerequisites=["unknown"])),
            (pf.FLEET, dict(traits=[])), (pf.FLEET, dict(prerequisites=["expert in Athletics"])),
            (pf.BARRAGE, dict(action_cost=[0])), (pf.BARRAGE, dict(traditions=["divine"])),
            (pf.BARRAGE, dict(level=2)), (pf.ARC, dict(traits=[])),
            (pf.BOLT, dict(mechanics={})), (pf.SHIELD, dict(rarity="rare")),
            (pf.SCHOLAR, dict(links=[])), (pf.SCHOOL, dict(links=[])),
            (pf.ARCANE_THESIS, dict(links=[])), (pf.ARCANE_SCHOOL, dict(links=[])),
            (pf.WIZARD, dict(links=[])),
            (pf.STRIKE, dict(stable_id="other")), (pf.DAGGER, dict(kind="feat")),
        ):
            resolver = Mock(get=misplaced, fingerprint=self.rules.fingerprint)
            with self.subTest(key=changed, patch=patch), self.assertRaises(ValueError):
                pf.new_encounter(["scholar"], resolver)

    def test_changed_mechanics_are_not_an_implicit_rule_upgrade(self):
        def changed_rule(key, kind=None):
            row = deepcopy(self.rules.get(key, kind=kind))
            if key == changed:
                row["mechanics"][field] = value
            return row

        state = self.start()
        for changed, field, value, intent in (
            (pf.DEMORALIZE, "skill", "athletics", "demoralize"),
            (pf.FRIGHTENED, "decay_at_turn_end", 2, "demoralize"),
            (pf.BARRAGE, "shards_per_action", True, "barrage.1"),
            (pf.MAP, "agile", [0, 0, 0], "strike"),
            (pf.CHECKS, "natural_20_shift", 2, "strike"),
            (pf.START, "actions", 4, "end"),
            (pf.START, "actions", 4, "barrage.3"),
            (pf.END, "keep_reaction", False, "barrage.3"),
            (pf.END, "keep_reaction", False, "end"),
            (pf.BASIC_SAVE, "success", 1, "arc"),
            (pf.SCHOLAR, "boosts", {"0": {"value": ["wis"]}, "1": {"value": ["cha"]}}, None),
            (pf.HUMAN, "boosts", {"0": {"value": ["int"]}, "1": {"value": ["str"]}}, None),
            (pf.DAGGER, "category", "martial", "strike"),
        ):
            resolver = Mock(get=changed_rule, fingerprint=self.rules.fingerprint)
            with self.subTest(key=changed, field=field):
                self.assertRaises(ValueError, pf.new_encounter, ["scholar"], resolver)
                if intent:
                    self.assertRaises(ValueError, pf.resolve, state, {"id": intent}, self.fail, resolver)

    def test_private_card_fields_only_sent_to_authorized_view(self):
        state = self.start("scholar", "sentinel")
        state["actors"]["p2"]["private"] = "never release an unknown field"
        closed = {"spells", "slots", "prepared", "skills", "equipment", "feats", "attributes", "rule_ids"}
        for viewer in (None, "p1", "p2", "foe", "gm", "invalid"):
            view = pf.public(state, viewer)
            self.assertNotIn("never release", str(view))
            for p in ("p1", "p2"):
                shown = set(view["actors"][p])
                self.assertEqual(closed & shown, closed if viewer in (p, "gm") else set())
        gm = pf.public(state, "gm")
        gm["actors"]["p1"]["equipment"].clear()
        self.assertTrue(state["actors"]["p1"]["equipment"])

    def test_degrees_and_natural_adjustment_only_one_step(self):
        cases = [(5, 0, 15, "大失败"), (6, 0, 15, "失败"), (15, 0, 15, "成功"),
                 (15, 10, 15, "大成功"), (20, 0, 30, "失败"), (20, 0, 26, "成功"),
                 (1, 24, 15, "成功"), (1, 14, 15, "失败"), (1, 2, 15, "大失败")]
        for die, mod, dc, expected in cases:
            self.assertEqual(pf.degree(die, mod, dc), expected)
        for bad in (True, 0, 21, 10.0):
            self.assertRaises(ValueError, pf.degree, bad, 0, 15)

    def test_only_issued_ids_and_integer_rolls(self):
        st = self.start()
        old = deepcopy(st)
        for bad in ("strike", {}, {"id": "strike", "damage": 1000}, {"id": "strike", "hp": 17},
                    {"id": "strike", "target": "p1"}, {"id": "fireball"}, {"id": "strike.p1"},
                    {"id": ["arc"]}, {"id": pf.FIRE}, {"id": "bond.1"}, {"id": "barrage.4"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pf.resolve(st, bad, self.fail, self.rules)
        for bad in (True, 0, 5, 2.5, "2"):
            with self.subTest(die=bad), self.assertRaises(ValueError):
                pf.resolve(st, {"id": "barrage.1"}, lambda sides: bad, self.rules)
        self.assertEqual(st, old)
        self.reject(dict(st, fingerprint="new version"), "strike")
        self.reject(dict(st, ruleset_version="unreviewed"), "strike")
        self.reject(dict(st, actions=0), "strike")
        st["actors"]["p1"]["prepared"][0] = pf.FIRE
        self.reject(st, "barrage.1")

    def test_impossible_resources_or_invalid_target_are_rejected_before_dice(self):
        original = self.start()
        for seat, patch in (("p1", dict(shield=True, shield_spent=True)), ("p1", dict(slots=0)),
                            ("p1", dict(reaction=False)), ("p1", dict(focus=True)), ("p1", dict(bond=0)),
                            ("p1", dict(weapon=pf.CLUB)), ("foe", dict(immune=["unknown"])),
                            ("foe", dict(hp=0)), ("foe", dict(weapon=pf.BARRAGE))):
            st = deepcopy(original)
            st["actors"][seat].update(patch)
            with self.subTest(seat=seat, patch=patch):
                self.reject(st, "strike")

    def test_agile_strikes_and_cost_limits(self):
        st, e = self.act(self.start(), "strike", 10, 1)
        self.assertEqual((e["degree"], e["damage"], e["map"]), ("成功", 1, 0))
        self.assertIn(pf.MAP, e["rule_ids"])
        self.reject(st, "barrage.3")
        st, e = self.act(st, "strike", 14, 2)
        self.assertEqual((e["check"]["total"], e["map"]), (15, -4))
        self.reject(st, "arc")
        st, e = self.act(st, "strike", 18, 3)
        self.assertEqual((e["check"]["total"], e["map"]), (15, -8))
        self.assertEqual((st["actor"], st["actions"], st["attacks"]), ("foe", 3, 0))
        self.reject(st, "strike")
        self.reject(st, "strike.p2")
        st, e = self.act(st, "strike.p1", 20, 3)
        self.assertEqual((e["damage"], e["degree"]), (10, "大成功"))
        self.assertEqual(st["actors"]["p1"]["hp"], 5)

    def test_basic_reflex_saves_do_not_advance_attack_count(self):
        for die, degree, damage in [(1, "大失败", 10), (3, "失败", 5), (12, "成功", 2), (20, "大成功", 0)]:
            with self.subTest(die=die):
                st, e = self.act(self.start(), "arc", die, 2, 3)
                self.assertEqual((e["degree"], e["damage"]), (degree, damage))
                self.assertEqual((st["attacks"], st["actions"], st["actors"]["p1"]["slots"]), (0, 1, 3))
                self.assertEqual((e["check"]["actor"], e["check"]["dc"]), ("foe", 17))
                self.assertIn(pf.BASIC_SAVE, e["rule_ids"])
                st, e = self.act(st, "strike", 15, 4)
                self.assertEqual(e["map"], 0)

    def test_spell_slots_bond_and_focus_are_not_interchangeable(self):
        st = self.start("scholar", "duelist")
        for _ in range(3):
            st, e = self.act(st, "barrage.1", 1)
            self.assertEqual(e["damage"], 2)
        self.assertEqual(st["actors"]["p1"]["prepared"], [])
        self.assertEqual(st["actors"]["p2"]["slots"], 3)
        st, _ = self.act(st, "end")
        st, _ = self.act(st, "end")
        self.reject(st, "barrage.1")
        st, e = self.act(st, "bond.2", 1, 3)
        self.assertEqual((e["damage"], e["cost"]), (6, 2))
        self.assertIn(pf.DRAIN, e["rule_ids"])
        self.reject(st, "bond.1")
        st, _ = self.act(st, "bolt", 2)
        self.assertEqual([st["actors"]["p1"][k] for k in ("slots", "focus", "bond")], [0, 0, 0])
        st, _ = self.act(st, "end")
        st, _ = self.act(st, "end")
        self.reject(st, "bolt")
        self.assertIn("arc", [m["id"] for m in pf.choices(st)])
        st, e = self.act(self.start(), "barrage.3", 2, 3, 4)
        self.assertEqual((e["damage"], st["actors"]["p1"]["slots"]), (12, 2))

    def test_demoralize_per_source_immunity_and_timed_penalties(self):
        st, e = self.act(self.start("scholar", "sentinel"), "demoralize", 20)
        self.assertEqual((e["check"]["modifier"], e["degree"]), (5, "大成功"))
        self.assertEqual(pf.public(st)["actors"]["foe"]["ac"], 13)
        self.reject(st, "demoralize")
        st, e = self.act(st, "strike", 8, 1)
        self.assertEqual(e["degree"], "成功")
        st, _ = self.act(st, "end")
        st, e = self.act(st, "demoralize", 1)
        self.assertEqual((e["check"]["dc"], e["degree"]), (13, "大失败"))
        self.reject(st, "demoralize")
        st, e = self.act(st, "arc", 12, 2, 2)
        self.assertEqual((e["check"]["modifier"], e["degree"]), (3, "失败"))
        st, e = self.act(st, "strike.p1", 8)
        self.assertEqual(e["check"]["modifier"], 4)
        st, _ = self.act(st, "end")
        self.assertEqual(st["actors"]["foe"]["frightened"], 1)
        self.reject(st, "demoralize")
        for _ in range(3):
            st, _ = self.act(st, "end")
        self.assertEqual(st["actors"]["foe"]["frightened"], 0)

    def test_mystic_armor_is_a_distinct_preparation(self):
        st = self.start("warder")
        self.assertEqual(st["actors"]["p1"]["prepared"].count(pf.ARMOR), 1)
        st, _ = self.act(st, "armor")
        self.assertEqual(pf.public(st)["actors"]["p1"]["ac"], 16)
        self.assertEqual(st["actors"]["p1"]["slots"], 2)
        self.reject(st, "bond.1")
        st, _ = self.act(st, "shield")
        self.assertEqual(pf.public(st)["actors"]["p1"]["ac"], 17)
        st, e = self.act(st, "strike.p1", 10)
        self.assertIn(pf.ARMOR, e["rule_ids"])
        self.assertEqual(e["degree"], "失败")
        st, _ = self.act(st, "end")
        self.reject(st, "armor")
        self.assertEqual(pf.public(st)["actors"]["p1"]["ac"], 16)
        st, _ = self.act(st, "barrage.1", 2)
        st, _ = self.act(st, "bond.2", 1, 1)
        self.assertEqual(st["actors"]["p1"]["slots"], 1)
        st = self.start("warder")
        st, _ = self.act(st, "barrage.1", 1)
        st, _ = self.act(st, "barrage.1", 1)
        self.reject(st, "barrage.1")
        self.assertEqual(st["actors"]["p1"]["prepared"], [pf.ARMOR])

    def test_club_and_spell_attacks_share_non_agile_penalty(self):
        st = self.start("slinger")
        self.reject(st, "arc")
        self.reject(self.start(), "projectile")
        self.assertEqual(st["actors"]["p1"]["attributes"]["str"], 2)
        st, e = self.act(st, "strike", 10, 3)
        self.assertEqual((e["damage"], e["damage_type"]), (5, "bludgeoning"))
        self.assertIn(pf.CLUB, e["rule_ids"])
        st, e = self.act(st, "projectile", 13, 2, 3)
        self.assertEqual((e["check"]["total"], e["map"], e["damage"]), (15, -5, 5))
        self.assertIn(pf.PROJECTILE, e["rule_ids"])
        st, e = self.act(self.start("slinger"), "projectile", 20, 2, 4)
        self.assertEqual((e["degree"], e["damage"]), ("大成功", 12))
        st, e = self.act(st, "strike", 14)
        self.assertEqual((e["map"], e["degree"]), (-5, "失败"))

    def test_shield_expires_or_blocks_once(self):
        st, _ = self.act(self.start(), "shield")
        self.reject(st, "shield")
        self.assertEqual(pf.public(st)["actors"]["p1"]["ac"], 16)
        st, _ = self.act(st, "end")
        st, e = self.act(st, "strike.p1", 9)
        self.assertEqual((e["degree"], e["blocked"]), ("失败", 0))
        expired, _ = self.act(st, "end")
        self.assertFalse(expired["actors"]["p1"]["shield"])
        self.assertIn("shield", [m["id"] for m in pf.choices(expired)])
        st, e = self.act(st, "strike.p1", 14, 4)
        self.assertEqual((e["damage"], e["blocked"]), (1, 5))
        self.assertIn(pf.SHIELD_BLOCK, e["rule_ids"])
        self.assertFalse(st["actors"]["p1"]["reaction"])
        st, e = self.act(st, "strike.p1", 17, 2)
        self.assertEqual((e["damage"], e["blocked"]), (4, 0))
        self.assertTrue(st["actors"]["p1"]["reaction"])
        self.reject(st, "shield")

    def test_defeated_players_are_not_valid_targets(self):
        st = self.start("scholar", "duelist")
        for _ in range(2):
            st, _ = self.act(st, "end")
        for _ in range(2):
            st, _ = self.act(st, "strike.p1", 20, 4)
        self.assertEqual(st["actors"]["p1"]["hp"], 0)
        self.reject(st, "strike.p1")
        st, _ = self.act(st, "end")
        self.assertEqual((st["actor"], st["round"]), ("p2", 2))
        st, _ = self.act(st, "end")
        for _ in range(2):
            st, _ = self.act(st, "strike.p2", 20, 4)
        self.assertIs(st["won"], False)
        self.assertEqual(pf.choices(st), [])
        self.reject(st, "end")

    def test_turn_transition_and_frightened_decay_have_rule_evidence(self):
        state, row = self.act(self.start(), "demoralize", 20)
        self.assertIn(pf.SKILL_CHECKS, row["rule_ids"])
        self.assertNotIn(pf.START, row["rule_ids"])
        state, row = self.act(state, "barrage.2", 1, 1)
        self.assertTrue({pf.START, pf.END} <= set(row["rule_ids"]))
        state, row = self.act(state, "end")
        self.assertEqual(set(row["rule_ids"]), {pf.START, pf.END, pf.FRIGHTENED})
        self.assertEqual(len(row["rule_ids"]), 3)
        self.assertEqual(state["actors"]["foe"]["frightened"], 1)

    def test_three_minute_exhibition_cannot_continue_forever(self):
        st = self.start()
        for _ in range(2 * pf.MAX_ROUNDS):
            st, _ = self.act(st, "end")
        self.assertIs(st["won"], False)
        self.assertEqual(st["round"], 30)
        self.assertEqual(st["actions"], 0)
        self.reject(st, "barrage.3")

    def test_offline_cohort_and_replay_with_json_roundtrip(self):
        for n in range(1, 7):
            builds = ["scholar", "duelist", "sentinel", "warder", "slinger", "scholar"]
            st = self.start(*builds[:n])
            log = []
            while st["won"] is None:
                st = json.loads(json.dumps(st, sort_keys=True))
                st, event = pf.resolve(st, pf.default_intent(st), lambda sides: sides // 2, self.rules)
                log.append(event)
                self.assertLess(len(log), 100)
            self.assertIs(st["won"], True)
            self.assertEqual({event["actor"] for event in log}, set(st["actors"]))
            self.assertEqual(pf.replay(builds[:n], log, self.rules), st)
            self.assertRaises(ValueError, pf.replay, builds[:n], log + [log[-1]], self.rules)

    def test_replay_rejects_double_charge_wrong_dice_or_forged_effect(self):
        st = self.start()
        after, event = self.act(st, "barrage.1", 1)
        self.assertRaises(ValueError, pf.apply_event, after, event, self.rules)
        for patch in (dict(actor="foe"), dict(target="p1"), dict(sequence=True),
                      dict(cost=True), dict(damage=20), dict(rule_ids=[]), dict(rolls=[]),
                      dict(rolls=[dict(sides=20, value=1)]), dict(rolls=[dict(sides=4, value=True)]),
                      dict(rolls=event["rolls"] * 2), dict(secret="not an event field")):
            with self.subTest(change=patch), self.assertRaises(ValueError):
                pf.apply_event(st, dict(event, **patch), self.rules)
        self.assertEqual(st["actors"]["p1"]["slots"], 3)
        self.assertEqual(after["actors"]["p1"]["slots"], 2)
