"""Synthetic auction snapshots only. No workers, model calls or live rooms."""
from copy import deepcopy
import json
import random
import unittest
from unittest.mock import patch

from auction_checks import validate_auction
from game_archive import ArchiveError, dump_table, load_table
from test_afterparty_engines import legacy_snapshot
import millions


def auction(size=3):
    return millions.Table([dict(agent=None, name="我"), dict(agent=None, peer="g", name="来客 ♫")]
                          + [dict(agent=f"seat-{i}") for i in range(size - 2)])


def negotiate(t):
    while t.queue[0][0] == "seal":
        t.act(t.queue[0][1], "护航:1")


def close_round(t):
    number = t.round
    while t.status == "playing" and number == t.round:
        t.act(t.queue[0][1], "stay")


class AuctionChecks(unittest.TestCase):
    def reject(self, t, target, **changes):
        with self.subTest(changes=changes):
            data, part = deepcopy((vars(t), target))
            part.update(changes)
            with self.assertRaises(ValueError):
                validate_auction(data)

    def test_random_leader_is_optional_but_strict_and_consistent_with_the_draw(self):
        self.assertIs(load_table(json.loads(dump_table(auction()))).random_leader, False)
        with patch("millions.RNG.randint", return_value=3):
            t = millions.Table([dict(agent=f"seat-{i}") for i in range(3)], random_leader=True)
        saved = json.loads(dump_table(t))
        self.assertIs(load_table(saved).random_leader, True)
        for bad in (False, 0, 1, 0.0, "false", None, [], {}):
            with self.subTest(bad=bad), self.assertRaises(ArchiveError):
                load_table(dict(saved, random_leader=bad))

        # v1 and early v2 did not save this switch, even if the first seat was not 1.
        del saved["random_leader"]
        for raw in (legacy_snapshot(t), saved):
            with self.subTest(version=raw["snapshot_version"]):
                restored = load_table(raw)
                self.assertNotIn("random_leader", vars(restored))
                negotiate(restored)
                close_round(restored)
                resumed = load_table(json.loads(dump_table(restored)))
                self.assertEqual((resumed.round, resumed.leader), (2, 1))
                self.assertNotIn("random_leader", vars(resumed))

    def test_unseen_contracts_cannot_be_duplicated_or_repriced(self):
        t = auction()
        for changed in (dict(t.deck[-1], pool=999), t.deck[0],
                        dict(t.deck[-1], name="其他合同")):
            with self.assertRaises(ArchiveError):
                load_table(dict(vars(t), deck=[*t.deck[:-1], changed]))

    def test_seal_queue_cannot_repeat_skip_or_reorder_a_bid(self):
        t = auction()
        t.act(1, "鉴宝:2")
        for q in ([["seal", 1]] + t.queue, t.queue[1:], t.queue[::-1], [["negotiate", 2]]):
            self.reject(t, vars(t), queue=q)
        self.reject(t, vars(t), leader=2)
        self.reject(t, vars(t), counts={"鉴宝": 1})
        self.reject(t, t.player(1), escrow=0)
        self.reject(t, t.player(1), cash=3)
        self.reject(t, t.player(2), escrow=1)

    def test_receipts_cannot_be_redirected_published_or_moved_to_another_round(self):
        t = auction()
        t.say("普通私信", to=1)
        t.act(1, "鉴宝:2")
        first = t.log[-1]
        self.reject(t, first, to=2)
        self.reject(t, first, ch="public", channel="public", to=0)
        self.reject(t, first, channel="public")
        self.reject(t, first, author=2)
        negotiate(t)
        t.act(1, "stay", "你申报了鉴宝，已托管 2 百万。")
        t.act(2, "stay")
        t.act(3, "stay")
        t.act(1, "raise")
        final = t.log[-1]
        self.reject(t, final, to=2)
        self.reject(t, vars(t), queue=[["final", 1]] + t.queue)
        close_round(t)
        validate_auction(vars(t))
        self.reject(t, first, day=2)
        self.reject(t, final, to=3)
        self.reject(t, vars(t), log=[r for r in t.log if r is not final])

    def test_offer_interrupt_transfer_and_early_refund(self):
        t = auction(5)
        negotiate(t)
        t.act(1, "offer:2:2", "3 号主动退席，收回报价。")
        validate_auction(vars(t))
        self.reject(t, t.offer, amount=3)
        self.reject(t, t.offer, **{"from": 2})
        self.reject(t, vars(t), queue=[t.queue[0], *t.queue[2:]])
        t.act(2, "reject")
        t.act(2, "stay")
        t.set_preference(2, 1, 0, True)
        t.act(3, "offer:2:1")
        self.assertEqual(t.queue[0], ["negotiate", 4])
        validate_auction(vars(t))
        t.act(4, "offer:2:3")
        t.set_preference(2, 1, 1, False)
        validate_auction(vars(t))
        t.act(2, "accept")
        self.reject(t, t.player(4), bought=False)
        self.reject(t, t.player(2), cash=6)
        self.reject(t, vars(t), queue=[["negotiate", 2]] + t.queue)
        t.act(5, "offer:1:1")
        t.finish("提前结束")
        validate_auction(vars(t))
        self.reject(t, t.player(1), escrow=1, cash=5)

    def test_retirement_and_complete_or_legacy_books(self):
        t = auction()
        negotiate(t)
        t.act(1, "withdraw")
        close_round(t)
        book = t.ledger[0]
        retired, active, _ = book["rows"]
        self.reject(t, retired, role="护航", bid=1)
        self.reject(t, retired, cash=106)
        self.reject(t, retired, cash=106, delta=100)
        self.reject(t, retired, note="私密内容")
        self.reject(t, active, bid=True)
        self.reject(t, active, outcome="获聘")
        self.reject(t, book, share=3)
        self.reject(t, book["contract"], pool=100)
        self.reject(t, retired, details=None)
        self.reject(t, retired["details"], trade=True)
        self.reject(t, retired["details"], cost=-1, share=1)
        self.reject(t, t.player(1), opening=106)
        for row in book["rows"]:
            row.pop("details")
        # The v2 engine always emits complete receipts. Only older rows can omit them.
        with self.assertRaises(ValueError):
            validate_auction(vars(t))
        t = millions.Table.load(legacy_snapshot(t))
        retired, active, _ = t.ledger[0]["rows"]
        del t.preferences
        original = deepcopy(vars(t))
        validate_auction(vars(t))
        self.assertEqual(vars(t), original)
        self.reject(t, retired, bid=0)
        self.reject(t, active, delta=1)

    def test_review_order_ranking_skip_and_private_retirement(self):
        t = auction(4)
        while t.status == "playing":
            negotiate(t)
            t.act(t.queue[0][1], "withdraw")
            close_round(t)
        validate_auction(vars(t))
        self.reject(t, vars(t), queue=t.queue[::-1])
        self.reject(t, vars(t), rated=1)
        self.reject(t, t.summary["ranking"][0], cash=100)
        self.reject(t, t.player(2), withdrawn=False)
        t.act(3, "review")
        validate_auction(vars(t))
        t.skip_review()
        validate_auction(vars(t))

    def test_each_saved_step_with_random_first_seat_and_early_termination(self):
        rng = random.Random(23)
        checked = set()
        for n in range(3, 9):
            seats = [dict(agent=None, peer=str(i)) if i % 2 or n == 3 else dict(agent=f"seat-{i}")
                     for i in range(n)]
            with patch("millions.RNG", rng):
                t = millions.Table(seats, no_repeat=n % 2 == 0, random_leader=True)
            while t.queue:
                op, i = t.queue[0]
                validate_auction(vars(t))
                if op not in checked and t.status == "playing":
                    early = deepcopy(t)
                    early.finish("提前结束")
                    validate_auction(vars(early))
                    checked.add(op)
                if t.status == "playing" and not t.player(i)["agent"]:
                    pref = t.preferences[str(i)]
                    t.set_preference(i, t.round, pref["version"], not pref["enabled"])
                t.act(i, rng.choice(list(t.options())), "我留场" if op in millions.SPEECH else "")
            validate_auction(vars(t))
        self.assertEqual(checked, {"seal", "negotiate", "respond", "final"})
