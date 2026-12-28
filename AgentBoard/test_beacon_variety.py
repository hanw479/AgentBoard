"""用公开的 2 / 1 点规则独立核对航线、分工和存档。"""
from copy import deepcopy
from itertools import product
import json
import random
import unittest
from unittest.mock import patch

import beacon
from game_archive import dump_table, load_table
from test_beacon import seats, talk


def solutions(card):
    """列出每种能点亮的分工和实际换岗人数，不调用引擎的计分函数。"""
    skills = card["specialties"]
    for choices in product(("power", "focus"), repeat=len(skills)):
        points = {"power": 0, "focus": 0}
        for skill, job in zip(skills, choices):
            points[job] += 2 if skill == job else 1
        if all(points[job] >= card["station"][job] for job in points):
            yield choices, sum(skill != job for skill, job in zip(skills, choices))


def restore(table):
    raw = json.loads(dump_table(table))
    with patch("beacon._deal", side_effect=AssertionError("重载不能重新发牌")):
        return load_table(raw, expected_type="beacon")


class BeaconVarietyTests(unittest.TestCase):
    def test_every_layout_is_achievable_and_some_allow_multiple_crew_sizes(self):
        for size in range(2, 7):
            flexible = False
            for (power, focus, trained), moved in beacon._plans(size).items():
                card = dict(station=dict(power=power, focus=focus),
                            specialties=["power"] * trained + ["focus"] * (size - trained))
                counts = {count for _, count in solutions(card)}
                self.assertTrue(counts, card)
                self.assertEqual(min(counts), abs(moved), card)
                flexible |= len(counts) > 1
            self.assertTrue(flexible, size)

    def test_routes_change_both_the_destination_and_the_work(self):
        for size in range(2, 7):
            sites, challenges, shifts = set(), set(), set()
            with self.subTest(size=size), patch("beacon.RNG", random.Random(417 + size)):
                for _ in range(40):
                    deck = beacon._deal(size)
                    route = tuple(c["station"]["name"] for c in deck)
                    targets = tuple((c["station"]["power"], c["station"]["focus"]) for c in deck)
                    self.assertEqual(len(set(route)), 3)
                    self.assertEqual(len(set(targets)), 3)
                    self.assertNotEqual(set(route), {"潮汐礁", "雾岬", "归港湾"})
                    sites.update(route)
                    challenges.add(tuple(sorted(targets)))
                    minimums, shortages = [], set()
                    for card in deck:
                        plans = list(solutions(card))
                        self.assertTrue(plans, card)
                        minimums.append(min(count for _, count in plans))
                        for job in ("power", "focus"):
                            if 2 * card["specialties"].count(job) < card["station"][job]:
                                shortages.add(job)
                    self.assertEqual(shortages, {"power", "focus"})
                    self.assertEqual(sorted(minimums)[:2], [0, 1])
                    self.assertGreaterEqual(max(minimums), min(2, size - 1))
                    shifts.update(minimums)
                self.assertGreater(len(sites), 3)
                self.assertGreater(len(challenges), 1)
                self.assertEqual(shifts, set(range(min(4, size))))

    def check_visible(self, payload, seat, remaining):
        self.assertEqual(payload["me"], seat)
        self.assertNotIn("deck", payload)
        for p in payload["players"]:
            if p["id"] != seat:
                self.assertEqual((p["specialty"], p["choice"]), ("", ""))
        text = json.dumps(payload, ensure_ascii=False)
        for future in remaining:
            self.assertNotIn(future["station"]["name"], text)
        self.assertEqual([p["id"] for p in payload["players"] if f"第{p['id']}席私记" in text], [seat])

    def test_new_route_is_private_and_survives_play_and_early_finish(self):
        with patch("beacon.RNG", random.Random(1009)):
            t = beacon.Table(seats(5, 1, 2, 3))
        original = deepcopy(t.deck)
        for i in range(1, 6):
            t.minds[str(i)]["note"] = f"第{i}席私记"
        for number, card in enumerate(original, 1):
            self.assertEqual(t.station, card["station"])
            choices, _ = min(solutions(card), key=lambda plan: plan[1])
            for _ in range(2 * len(t.players)):
                self.assertEqual((t.round, t.status), (number, "playing"))
                other = restore(t)
                self.assertEqual(other.deck, original)
                self.assertEqual(other.view(True), t.view(True))
                self.assertEqual(other.prompt(), t.prompt())
                op, i = other.queue[0]
                self.check_visible(other.prompt(), i, original[number:])
                for seat, peer in ((1, None), (2, "访客令牌2"), (3, "访客令牌3")):
                    view = other.view(peer=peer)
                    self.assertEqual(view, t.view(peer=peer))
                    self.check_visible(view, seat, original[number:])
                t = other
                if op == "talk":
                    t.act(i, "say", "我来确认分工。")
                else:
                    t.act(i, choices[i - 1])
            self.assertTrue(t.ledger[-1]["success"])
            if number == 1:
                early = deepcopy(t)
                early.finish("房主提前结束")
                copy = restore(early)
                self.assertEqual((copy.status, copy.result), ("ended", "房主提前结束"))
                self.assertEqual((copy.deck, copy.ledger), (original, t.ledger))
                for seat in (2, 3):
                    self.check_visible(copy.view(peer=f"访客令牌{seat}"), seat, original[2:])
        for i in (4, 5):
            t = restore(t)
            review = t.prompt()
            self.assertEqual(review["seat"], i)
            self.assertEqual(review["history"], [])
            self.assertFalse({"deck", "mind", "ledger"} & review.keys())
            self.assertTrue(all(set(p) == {"id", "name", "agent"} for p in review["players"]))
            self.assertNotIn("席私记", json.dumps(review, ensure_ascii=False))
            t.act(i, "review")
        final = restore(t)
        self.assertEqual(final.status, "ended")
        self.assertEqual(final.summary, dict(won=True, lit=3, goal=2))
        for seat in (2, 3):
            self.check_visible(final.view(peer=f"访客令牌{seat}"), seat, [])

    def test_original_fixed_route_can_resume_and_finish_without_redealing(self):
        classic = [
            dict(station=dict(name="潮汐礁", power=3, focus=2), specialties=["focus", "power", "focus"]),
            dict(station=dict(name="雾岬", power=2, focus=3), specialties=["focus", "power", "power"]),
            dict(station=dict(name="归港湾", power=3, focus=2), specialties=["power", "power", "focus"]),
        ]
        with patch("beacon._deal", return_value=deepcopy(classic)):
            t = beacon.Table(seats(3, 1, 2, 3))
        for card in classic:
            talk(t)
            choices, _ = next(solutions(card))
            for _ in t.players:
                t = restore(t)
                self.assertEqual(t.deck, classic)
                i = t.queue[0][1]
                t.act(i, choices[i - 1])
        self.assertEqual(restore(t).summary, dict(won=True, lit=3, goal=2))
        damaged = deepcopy(t)
        damaged.deck[1]["station"]["name"] = "归港湾"
        with self.assertRaises(ValueError):
            restore(damaged)

    def test_invalid_or_unreachable_future_stations_are_rejected(self):
        with patch("beacon.RNG", random.Random(35)):
            t = beacon.Table(seats(4, 1, 2))
        for update in (
            lambda deck: deck[2].update(station=deck[1]["station"].copy()),
            lambda deck: deck[1]["station"].update(name="不存在的航标"),
            lambda deck: deck[2]["station"].update(power=7, focus=7),
            lambda deck: deck[2]["station"].update(name=deck[0]["station"]["name"]),
        ):
            bad = deepcopy(t)
            update(bad.deck)
            with self.subTest(deck=bad.deck), self.assertRaises(ValueError):
                restore(bad)
