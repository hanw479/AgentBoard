"""Offline tests for opt-in, seat-private buyout preferences and public replay input."""
from copy import deepcopy
import json
import unittest

from game_archive import ArchiveError, dump_table, load_table
from test_afterparty_engines import legacy_snapshot
import millions


def auction(count=6):
    # Seat 1 owns this room. Seat 2 is a remote human. All other bids are scripted.
    return millions.Table([dict(agent=None, name="房主"), dict(agent=None, name="客人", peer="guest")]
                          + [dict(agent=f"model-{i}", name=f"竞标人{i}") for i in range(3, count + 1)])


def negotiate(t):
    while t.queue[0][0] == "seal":
        t.act(t.queue[0][1], "护航:1")


def finish_round(t):
    number = t.round
    while t.status == "playing" and t.round == number:
        t.act(t.queue[0][1], "stay")


def restore(t):
    return load_table(json.loads(dump_table(t)))


class BidPreferenceTests(unittest.TestCase):
    def test_guest_switch_is_private_and_independent_of_turn_and_host(self):
        t = auction()
        default = dict(round=1, enabled=False, ceiling=0, version=0)
        self.assertEqual(t.view().get("preference"), default)
        self.assertEqual(t.view(peer="guest")["preference"], default)
        before = t.view(), t.view(True), t.prompt(), t.request()
        t.set_preference(2, 1, 0, True)
        self.assertEqual(before, (t.view(), t.view(True), t.prompt(), t.request()))
        guest = t.view(True, "guest")
        self.assertEqual(guest["preference"], dict(default, enabled=True, version=1))
        self.assertNotIn("minds", guest)
        self.assertNotIn("preference", t.prompt())
        self.assertNotIn("preferences", guest)
        guest["preference"].clear()
        self.assertTrue(t.view(peer="guest")["preference"]["enabled"])
        t.set_preference(1, 1, 0, True)
        self.assertEqual(t.view()["preference"], dict(default, enabled=True, version=1))
        self.assertEqual(restore(t).view(peer="guest"), t.view(peer="guest"))
        spectator = millions.Table([dict(agent=None, peer=str(i)) for i in range(3)])
        self.assertNotIn("preference", spectator.view())
        self.assertNotIn("preference", spectator.view(True))

    def test_switch_rejects_invalid_types_stale_writes_and_nonhuman_seats(self):
        t = auction()
        t.set_preference(2, 1, 0, True)
        for args in [(0, 1, 1, False), (True, 1, 0, True), (3, 1, 0, True),
                     (2, True, 1, False), (2, 2, 1, False), (2, "1", 1, False),
                     (2, 1, True, False), (2, 1, 0, False), (2, 1, 1.0, False),
                     (2, 1, 1, "false"), (2, 1, 1, 1), (2, 1, 1, None)]:
            with self.subTest(args=args):
                before = deepcopy(vars(t))
                with self.assertRaises(ValueError):
                    t.set_preference(*args)
                self.assertEqual(vars(t), before)
        t.paused = True
        t.set_preference(2, 1, 1, False)
        self.assertTrue(t.paused)
        t.finish("提前结束")
        with self.assertRaises(ValueError):
            t.set_preference(2, 1, 2, True)

    def test_same_and_lower_future_offers_skip_response_but_higher_waits(self):
        t = auction()
        t.set_preference(2, 1, 0, True)
        negotiate(t)
        t.act(1, "offer:2:2")
        self.assertEqual(t.queue[0], ["respond", 2])  # No previous refusal.
        t.act(2, "reject", "暂不退席")
        t.act(2, "stay")
        t = restore(t)
        self.assertEqual(t.view(peer="guest")["preference"]["ceiling"], 2)
        money = [(p["cash"], p["escrow"]) for p in t.players]
        for bidder, amount in [(3, 2), (4, 1)]:
            rev = t.rev
            t.act(bidder, f"offer:2:{amount}")
            self.assertEqual(t.rev, rev + 1)
            self.assertEqual(t.queue[0], ["negotiate", bidder + 1])
            self.assertIsNone(t.offer)
            self.assertEqual([(p["cash"], p["escrow"]) for p in t.players], money)
            offer, refusal = t.view()["logs"][-2:]
            self.assertIn(f"{amount} 百万", offer["text"])
            self.assertEqual(refusal["text"], f"2 号拒绝了 {bidder} 号的买退提议。")
            self.assertEqual((refusal["ch"], refusal["period"]), ("public", "答复买退"))
            self.assertNotIn("自动", json.dumps(t.log, ensure_ascii=False))
        t.act(5, "offer:2:3")
        self.assertEqual(t.queue[0], ["respond", 2])
        t.act(2, "reject")
        self.assertEqual(t.view(peer="guest")["preference"]["ceiling"], 3)
        t.act(6, "offer:2:3")
        self.assertIsNone(t.offer)
        self.assertEqual(t.queue, [["final", i] for i in range(1, 7)])
        finish_round(t)
        self.assertEqual(t.view(peer="guest")["preference"],
                         dict(round=2, enabled=False, ceiling=0, version=0))
        with self.assertRaises(ValueError):
            t.set_preference(2, 1, 0, True)
        self.assertTrue(all(r["details"]["trade"] == 0 for r in t.ledger[0]["rows"]))

    def test_preference_does_not_answer_an_existing_offer_or_forget_a_larger_refusal(self):
        t = auction()
        negotiate(t)
        t.act(1, "offer:2:3")
        t.act(2, "reject")
        t.act(2, "stay")
        t.act(3, "offer:2:1")
        self.assertEqual(t.queue[0], ["respond", 2])
        pending = t.request(), t.offer.copy(), t.rev
        pref = t.view(peer="guest")["preference"]
        t.set_preference(2, 1, pref["version"], True)
        t = restore(t)
        self.assertEqual((t.request(), t.offer, t.rev), pending)
        t.act(2, "reject")
        self.assertEqual(t.view(peer="guest")["preference"]["ceiling"], 3)
        t.act(4, "offer:2:2")
        self.assertIsNone(t.offer)
        t.set_preference(2, 1, t.view(peer="guest")["preference"]["version"], False)
        t.act(5, "offer:2:1")
        self.assertEqual(t.queue[0], ["respond", 2])
        t.act(2, "accept")
        self.assertTrue(t.player(2)["withdrawn"])
        self.assertEqual(t.player(2)["cash"], 7)

    def test_ai_and_other_humans_always_choose_their_own_responses(self):
        t = auction()
        negotiate(t)
        t.set_preference(1, 1, 0, True)
        t.act(1, "offer:3:3")
        t.act(3, "reject")
        t.act(2, "offer:3:2")
        self.assertEqual(t.queue[0], ["respond", 3])
        t.act(3, "reject")
        t.act(3, "offer:1:2")
        t.act(1, "reject")
        t.act(4, "offer:2:2")
        self.assertEqual(t.queue[0], ["respond", 2])
        t.act(2, "reject")
        t.act(5, "offer:1:1")
        self.assertIsNone(t.offer)
        t.act(6, "offer:2:1")
        self.assertEqual(t.queue[0], ["respond", 2])

    def test_automatic_refusal_preserves_the_targets_regular_negotiation_and_note(self):
        t = millions.Table([dict(agent="A"), dict(agent="B"), dict(agent=None)])
        negotiate(t)
        t.act(1, "offer:3:1")
        t.act(3, "reject", note="仍要发言")
        t.set_preference(3, 1, 0, True)
        t.act(2, "offer:3:1")
        self.assertEqual(t.queue, [["negotiate", 3]])
        self.assertEqual(t.view()["my_mind"]["note"], "仍要发言")
        t.act(3, "offer:1:2", "轮到我出价了")
        self.assertEqual(t.queue, [["respond", 1]])

    def test_legacy_and_invalid_snapshots(self):
        t = auction()
        original = json.loads(dump_table(t))
        self.assertIn("preferences", original)
        missing = deepcopy(original)
        del missing["preferences"]
        self.assertRaises(ArchiveError, load_table, missing)
        legacy = legacy_snapshot(t)
        del legacy["preferences"]
        loaded = load_table(legacy)
        self.assertNotIn("preferences", legacy)
        self.assertEqual(loaded.view(peer="guest")["preference"], t.view(peer="guest")["preference"])
        for prefs in (None, [], {}, {"1": {}}, {**original["preferences"], "3": {}}):
            with self.assertRaises(ArchiveError):
                load_table(dict(original, preferences=prefs))
        for field, bad in (("round", 2), ("round", True), ("enabled", "false"), ("enabled", 1),
                           ("ceiling", 4), ("ceiling", -1), ("ceiling", True), ("ceiling", 1.5),
                           ("version", -1), ("version", False), ("version", "1"), ("other", "private")):
            with self.subTest(field=field, bad=bad):
                data = deepcopy(original)
                data["preferences"]["2"][field] = bad
                with self.assertRaises(ArchiveError):
                    load_table(data)

    def test_only_completed_public_books_and_authorized_messages_survive_restore(self):
        t = auction(3)
        negotiate(t)
        t.act(1, "offer:2:2", "邀请退席")
        t.act(2, "accept")
        finish_round(t)
        t.act(2, "鉴宝:2")
        t.finish("提前结束")
        t = restore(t)
        public = t.view()
        self.assertEqual([r["round"] for r in public["ledger"]], [1])
        retired = public["ledger"][0]["rows"][1]
        self.assertEqual((retired["role"], retired["bid"], retired["details"]["trade"]), ("", None, 2))
        self.assertFalse(any(r["to"] == 2 for r in public["logs"]))
        self.assertFalse(any(r["to"] == 1 for r in t.view(True, "guest")["logs"]))
        self.assertTrue(any(r["to"] == 2 and r["day"] == 1 for r in t.view(True)["logs"]))


if __name__ == "__main__":
    unittest.main()
