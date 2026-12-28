"""Offline tests for Werewolf public turn order and independent table snapshots."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from werewolf import Table


def deal(sheriff=False):
    seats = [dict(agent=f"seat-{i}", name=f"席位{i}") for i in range(1, 10)]
    seats[5] = dict(agent=None)
    seats[6] = dict(agent=None, peer="guest", name="访客")
    with patch("werewolf.RNG.shuffle", lambda deck: None):
        return Table(seats, sheriff)


def first_night(table, knife, poison):
    for i in (1, 2, 3):
        table.act(i, "skip")
    for i in (1, 2, 3):
        table.act(i, str(knife))
    table.act(8, f"p{poison}")
    table.act(7, "1")


class TableIsolationTests(unittest.TestCase):
    def test_swapping_knife_and_poison_does_not_change_public_last_words(self):
        # Hold timestamps fixed when comparing the complete logs and prompts.
        with patch("werewolf.datetime") as clock:
            clock.now.return_value.strftime.return_value = "2026-01-01 00:00:00"
            a, b = deal(), deal()
            first_night(a, 4, 5)
            first_night(b, 5, 4)
            for seat in (4, 5):
                self.assertEqual(a.queue[0], ["last", seat])
                self.assertEqual(a.view(), b.view())
                self.assertEqual(a.view(peer="guest"), b.view(peer="guest"))
                self.assertEqual(a.prompt(), b.prompt())
                for table in (a, b):
                    table.act(seat, "skip")

    def test_hunter_shoots_then_badge_transfers_before_last_words(self):
        t = deal(sheriff=True)
        first_night(t, 9, 4)
        for i in range(1, 10):
            t.act(i, "yes" if i == 9 else "no")
        self.assertEqual(t.queue[0], ["gun", 9])
        self.assertNotIn("4", t.options())
        t.act(9, "2")
        self.assertEqual(t.queue[0], ["badge", 9])
        self.assertNotIn("2", t.options())
        t.act(9, "3")
        self.assertEqual(t.queue[:3], [["last", 4], ["last", 9], ["last", 2]])
        for i in (4, 9, 2):
            t.act(i, "skip")
        self.assertEqual(t.queue[0], ["direction", 3])

    def test_loading_a_live_table_does_not_share_mutable_state(self):
        source = deal()
        source.act(1, "skip", reads=[dict(target=4, suspicion=80)])
        before = deepcopy(vars(source))
        restored = Table.load(vars(source))
        self.assertEqual(vars(restored), before)
        restored.act(2, "skip", note="恢复后的判断")
        restored.minds["1"]["reads"][0]["suspicion"] = 0
        restored.player(4)["alive"] = False
        restored.log[0]["text"] = "恢复后的日志"
        self.assertEqual(vars(source), before)

    def test_legacy_migration_leaves_snapshot_intact(self):
        snapshot = vars(deal())
        for key in ("snapshot_version", "social", "game_type", "turn_key", "minds"):
            del snapshot[key]
        for p in snapshot["players"]:
            if p["agent"]:
                p["agent"] = "same-model"
        snapshot["players"][0].update(persona={"style": "旧打法"}, lessons=["旧经验"])
        before = deepcopy(snapshot)
        restored = Table.load(snapshot)
        self.assertEqual(snapshot, before)
        self.assertTrue(restored.turn_key)
        self.assertEqual(restored.minds["1"]["lessons"], ["旧经验"])
        self.assertEqual(restored.minds["1"]["persona"]["style"], "旧打法")
        self.assertNotIn("lessons", restored.prompt()["mind"])
        self.assertNotIn("persona", restored.prompt()["mind"])
        self.assertNotIn("lessons", restored.view(True)["minds"]["1"])
        self.assertNotIn("persona", restored.player(1))
        self.assertNotIn("lessons", restored.player(1))

    def test_view_and_prompt_logs_cannot_write_back_to_table(self):
        for kind in ("host", "guest", "god", "prompt"):
            with self.subTest(kind=kind):
                t = deal()
                before = deepcopy(vars(t))
                if kind == "prompt":
                    rows = t.prompt()["history"]
                else:
                    rows = t.view(god=kind == "god", peer="guest" if kind == "guest" else None)["logs"]
                rows[0]["text"] = "修改后的消息"
                rows[-1]["ch"] = "audit"
                self.assertEqual(vars(t), before)

    def test_final_ratings_and_scores_are_independent_of_views(self):
        t = deal()
        t.finish("测试结束")
        for i in t.agents():
            t.act(i, "1", second="2")
        before = deepcopy(vars(t))
        summary = t.view(peer="guest")["summary"]
        summary["ratings"][0][1] = 9
        summary["scores"][0]["counts"].clear()
        self.assertEqual(vars(t), before)
        self.assertEqual(t.view()["summary"], before["summary"])
