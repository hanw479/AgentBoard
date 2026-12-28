"""Round-trip simulated games through the real JSON loader at every decision.

Use --stress for the extended run. No server, user data or models are involved.
"""
import json
import random
import sys
import unittest
from collections import Counter
from copy import deepcopy
from unittest.mock import patch

from game_archive import dump_table, load_table
from game_registry import GAMES


def simulate(test, name, seed, *, check_private=False):
    spec = GAMES[name]
    rng = random.Random(43009 + seed)
    size = spec.sizes[seed % len(spec.sizes)]
    pattern = (seed // len(spec.sizes)) % 3
    seats = []
    for index in range(size):
        human = pattern == 0 or (pattern == 1 and index % 2 == 0)
        seat = dict(name=f"合成{index + 1}", agent=None if human else f"Member{index}")
        if human and index:
            seat["peer"] = f"guest-{index}"
        seats.append(seat)
    flags = seed // (3 * len(spec.sizes))
    options = dict(sheriff=bool(flags & 1), win="屠城" if flags & 2 else "屠边",
                   no_repeat=bool(flags & 1), random_leader=bool(flags & 2))
    counts = Counter(games=1)
    viewers = [(i, p.get("peer")) for i, p in enumerate(seats, 1) if p["agent"] is None]
    if not viewers:
        viewers = [(0, None)]  # The host spectates an all-model game.
    notes = {}

    def reload(table):
        raw = json.loads(dump_table(table))
        test.assertEqual(raw["snapshot_version"], 2)
        test.assertEqual([p["agent"] for p in raw["players"]], [p["agent"] for p in seats])
        test.assertFalse(any("instance" in p for p in raw["players"]))
        for mind in raw["minds"].values():
            test.assertEqual(set(mind), {"reads", "note", "day", "period"})
        restored = load_table(raw, expected_type=name)
        for seat, peer in viewers:
            view = restored.view(peer=peer)
            test.assertEqual(view["me"], seat)
            test.assertEqual(view, table.view(peer=peer), f"{name} seed {seed} seat {seat}")
            if notes:
                # A leak shared by the original and restored views would pass equality.
                test.assertEqual(view["my_mind"]["note"], notes[seat])
                body = json.dumps(view, ensure_ascii=False)
                test.assertEqual([i for i, marker in notes.items() if marker in body], [seat])
        test.assertEqual(restored.view(True), table.view(True))
        if table.queue:
            test.assertEqual(restored.prompt(), table.prompt())
        return restored

    with patch(spec.engine.__module__ + ".RNG", rng):
        table = spec.create(seats, options)
        if check_private:
            test.assertGreaterEqual(sum(peer is not None for _, peer in viewers), 2)
            for i in range(1, size + 1):
                notes[i] = f"【第{i}席私有笔记】"
                table.minds[str(i)]["note"] = notes[i]
        stop = rng.randint(0, min(42, size * 5))
        for step in range(600):
            if table.status == "playing" and step == stop:
                early = deepcopy(table)
                early.finish(spec.early_end)
                early = reload(early)
                test.assertEqual(early.result, spec.early_end)
                scoring = name == "wolf" and any(p["agent"] for p in seats)
                test.assertEqual(early.status, "scoring" if scoring else "ended")
                counts["early"] += 1
            table = reload(table)
            counts["states"] += 1
            if not table.queue:
                test.assertEqual(table.status, "ended")
                return counts
            table.paused = False
            op, seat = table.queue[0]
            if name == "millions" and table.status == "playing" and not table.player(seat)["agent"]:
                pref = table.preferences[str(seat)]
                if rng.randrange(2):
                    table.set_preference(seat, table.round, pref["version"], not pref["enabled"])
            choices = list(table.options())
            talk = name == "wolf" or op in ("talk", "negotiate", "respond")
            table.act(seat, rng.choice(choices), f"第{step}步" if talk else "",
                      choices[0] if op == "award" else "")
        test.fail(f"{name} seed {seed} exceeded 600 decisions")


class RoundTrip(unittest.TestCase):
    def test_full_games_with_restarts_between_all_moves(self):
        for name in GAMES:
            with self.subTest(game=name):
                simulate(self, name, len(GAMES[name].sizes) + 1)

    def test_all_guests_keep_private_notes_through_normal_and_early_end(self):
        for name in GAMES:
            with self.subTest(game=name):
                counts = simulate(self, name, seed=1, check_private=True)
                self.assertEqual(counts["early"], 1)


if __name__ == "__main__":
    if "--stress" not in sys.argv:
        unittest.main()
    for game, limit in (("wolf", 720), ("millions", 72), ("beacon", 60)):
        total = Counter()
        for index in range(limit):
            try:
                total.update(simulate(unittest.TestCase(), game, index))
            except Exception:
                print(game, index, flush=True)
                raise
            if (index + 1) % 120 == 0 or index + 1 == limit:
                print(game, dict(total), flush=True)
