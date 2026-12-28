"""Synthetic archives only. Exercise saved positions between real table actions."""
from copy import deepcopy
import random
import unittest
from unittest.mock import patch

import werewolf
from game_archive import ArchiveError, load_table
from wolf_checks import validate_wolf


def deal(n=9, sheriff=False):
    with patch("werewolf.RNG.shuffle", lambda deck: None):
        return werewolf.Table([dict(agent=f"member-{i}", name=f"座位{i}") for i in range(n)], sheriff)


def moves(t, *choices):
    for choice in choices:
        t.act(t.queue[0][1], choice, "你的身份是狼人。")


def knife(t, target):
    moves(t, *(["skip"] * 3 + [str(target)] * 3))


class WolfChecks(unittest.TestCase):
    def invalid(self, t, **changes):
        with self.assertRaises(ValueError):
            validate_wolf(dict(vars(t), **changes))

    def test_hidden_roles_and_private_channels(self):
        t = deal()
        for i in range(9):
            players = deepcopy(t.players)
            players[i]["shown"] = True
            with self.subTest(seat=i + 1):
                self.invalid(t, players=players)
        t.act(1, "say", "仅狼队可见")
        for i, mutation in [(1, dict(to=4)), (1, dict(text="你的身份是村民。")),
                            (1, dict(ch="public", to=0)), (10, dict(ch="public")),
                            (-1, dict(author=4)), (-1, dict(ch="public"))]:
            log = deepcopy(t.log)
            log[i].update(mutation)
            with self.subTest(i=i, mutation=mutation):
                self.invalid(t, log=log)
        self.invalid(t, log=t.log[:1] + t.log[2:])
        self.invalid(t, log=t.log + [t.log[1]])
        self.invalid(t, summary={"ratings": [[1, 2, 3]]})

    def test_seat_revisions_round_trip_and_upgrade_old_rooms(self):
        t = deal()
        moves(t, "skip", "skip")
        restored = load_table(vars(t))
        self.assertEqual(restored.view()["rev"], 1)
        self.assertEqual(restored.rev, 3)
        self.assertNotIn("view_offsets", restored.view())
        for invalid in ([], [False]*10, [2**53]*10, [-3]*10):
            with self.assertRaises(ArchiveError):
                load_table(dict(vars(t), view_offsets=invalid))
        missing = deepcopy(vars(t))
        del missing["view_offsets"]
        self.assertRaises(ArchiveError, load_table, missing)
        old = deepcopy(vars(t))
        for key in ("snapshot_version", "social", "game_type", "view_offsets", "minds"):
            old.pop(key)
        for player in old["players"]:
            player["agent"] = "Beta"
        loaded = load_table(old)
        self.assertNotEqual(loaded.view()["rev"], old["rev"])
        self.assertEqual(load_table(vars(loaded)).view(), loaded.view())
        self.assertNotIn("view_offsets", old)

    def test_archive_rejects_wrong_identity_before_any_view_is_returned(self):
        t = deal()
        t.player(4)["agent"] = None
        self.assertFalse(load_table(vars(t)).view()["players"][0]["role"])
        t.log[1]["to"] = 4
        with self.assertRaises(ArchiveError) as error:
            load_table(vars(t))
        self.assertNotIn("狼人", str(error.exception))

    def test_resources_cannot_be_restored_or_retargeted(self):
        t = deal()
        knife(t, 4)
        moves(t, "p5")
        self.invalid(t, poison=True)
        self.invalid(t, toxin=6)
        self.invalid(t, save=False)
        moves(t, "1")
        self.invalid(t, queue=[["last", 4], ["last", 6], ["settle", 0]], dying=[4, 6])
        self.invalid(t, after="tomorrow")
        self.invalid(t, queue=[["last", 5], ["settle", 0]])
        moves(t, "skip", "skip")
        self.invalid(t, players=[dict(p, alive=True) for p in t.players])

    def test_sheriff_election_keeps_the_resolved_night_target(self):
        for target in (0, 4):
            with self.subTest(target=target):
                t = deal(sheriff=True)
                knife(t, target)
                moves(t, "pass", "1")
                load_table(vars(t))
                with self.assertRaises(ArchiveError):
                    load_table(dict(vars(t), knife=5))
                self.invalid(t, log=[r for r in t.log if not r["text"].startswith("狼队决定")])
                log = deepcopy(t.log)
                next(r for r in log if r["text"].startswith("今晚"))["text"] = "今晚5 号被袭击。"
                self.invalid(t, log=log)

    def test_hunter_action_cannot_be_skipped_or_replayed(self):
        for choice in ("0", "2"):
            t = deal()
            knife(t, 9)
            moves(t, "pass", "1")
            before = deepcopy(t.queue)
            self.assertEqual(before[0], ["gun", 9])
            self.invalid(t, queue=[["last", 9], ["settle", 0]])
            moves(t, choice)
            validate_wolf(vars(t))
            self.invalid(t, queue=before)

    def test_sheriff_signups_and_withdrawals_follow_recorded_seats(self):
        t = deal(sheriff=True)
        knife(t, 0)
        moves(t, "pass", "1")
        before = deepcopy(t.queue)
        moves(t, "no")
        self.invalid(t, queue=before)
        self.invalid(t, queue=t.queue[1:])
        self.invalid(t, runners=[1])
        moves(t, "yes", "yes", "yes", *(["no"] * 5))
        order = t.runners[:]
        self.invalid(t, electors=t.electors[:-1])
        self.invalid(t, queue=t.queue[3:])
        # Quoted judge notices in player speech have no authority.
        for seat in order:
            t.act(seat, "say", "1 号 · 退水")
        before = deepcopy(t.queue)
        moves(t, "no")
        self.invalid(t, queue=before)
        self.invalid(t, queue=t.queue[1:])
        moves(t, "yes")
        validate_wolf(vars(t))
        self.invalid(t, runners=order)
        moves(t, "no")
        self.assertEqual(t.queue[0][0], "elect")
        validate_wolf(vars(t))
        for extra in (order[1], t.electors[0]):
            self.invalid(t, electors=[extra] + t.electors, queue=[["elect", extra]] + t.queue)

    def test_removing_a_vote_or_speech_cannot_reschedule_the_actor(self):
        t = deal()
        moves(t, "skip", "skip", "skip", "4")
        self.invalid(t, votes=[], queue=[["kill", 1]] + t.queue)
        self.invalid(t, votes=[[1, 5]])
        moves(t, "4", "4", "pass", "1", "skip")
        former = deepcopy(t.queue)
        moves(t, "say")
        self.invalid(t, queue=former)
        self.invalid(t, queue=t.queue[1:])
        while t.queue[0][0] == "talk":
            moves(t, "skip")
        former = deepcopy(t.queue)
        moves(t, "3")
        self.invalid(t, votes=[], queue=former)
        self.invalid(t, votes=[[1, 5]])

    def test_night_roles_and_replayed_actions(self):
        t = deal()
        for i in (0, 2, 3, 5):
            queue = deepcopy(t.queue)
            queue[i][1] = 4
            with self.subTest(i=i):
                self.invalid(t, queue=queue)
        self.invalid(t, queue=t.queue[1:])
        self.invalid(t, queue=t.queue + [["night", 0]])
        moves(t, "skip")
        self.invalid(t, queue=[["plan", 1]] + t.queue)
        moves(t, "skip", "skip", "4")
        self.invalid(t, votes=[[2, 4]])
        self.invalid(t, queue=[["kill", 1]] + t.queue)
        moves(t, "4", "4")
        self.invalid(t, knife=5)
        self.invalid(t, queue=[["brew", 4]] + t.queue[1:])
        self.invalid(t, queue=[t.queue[0], ["check", 4], ["dawn", 0]])
        self.invalid(t, queue=t.queue[1:])
        self.invalid(t, log=t.log[:-1] + [dict(t.log[-1], to=4)])
        moves(t, "save")
        self.invalid(t, queue=[["brew", 8]] + t.queue)
        self.invalid(t, saved=False)
        moves(t, "1")
        self.invalid(t, checked=[])
        log = deepcopy(t.log)
        next(r for r in log if r["text"].startswith("查验 "))["to"] = 4
        self.invalid(t, log=log)
        for text in ("查验 1 号 · 好人", "查验 1"):
            log = deepcopy(t.log)
            next(r for r in log if r["text"].startswith("查验 "))["text"] = text
            self.invalid(t, log=log)
        moves(t, "say")  # A player's public speech may look like a system notice.
        validate_wolf(vars(t))

    def test_dying_seats_do_not_repeat_last_words_or_vote(self):
        t = deal(sheriff=True)
        knife(t, 9)
        moves(t, "p4", "1", *(["no"] * 8 + ["yes"]))
        self.invalid(t, queue=[["gun", 4], ["transfer", 0]])
        moves(t, "2")
        self.invalid(t, queue=[["badge", 4]] + t.queue[1:])
        moves(t, "3", "skip")
        validate_wolf(vars(t))
        self.invalid(t, queue=[["last", 4]] + t.queue)
        self.invalid(t, dying=[4, 9, 1])
        moves(t, "skip", "skip")
        self.invalid(t, queue=[["direction", 1]])
        moves(t, "1")
        self.invalid(t, queue=[t.queue[0]] + t.queue)
        self.invalid(t, queue=t.queue[:-1] + [["talk", 4], ["exile", 0]])
        while t.queue[0][0] == "talk":
            moves(t, "skip")
        self.invalid(t, candidates=t.candidates + [4])
        moves(t, "3")
        self.invalid(t, votes=[[1, 4]])
        self.invalid(t, queue=[["vote", 1]] + t.queue)
        self.invalid(t, chief=4)

    def test_partial_scoring_is_agent_only_and_cannot_repeat(self):
        t = deal()
        t.player(4)["agent"] = None
        t.finish("提前结束")
        t.act(1, "1", second="2")
        validate_wolf(vars(t))
        self.invalid(t, queue=[["award", 1]] + t.queue)
        self.invalid(t, ratings=[[1, 4, 3]])
        self.invalid(t, report_end=len(t.log) + 1)
        self.invalid(t, ratings=[])
        self.invalid(t, queue=t.queue[:-1] + [["award", 4], ["scores", 0]])

    def test_final_scores_match_original_ballots(self):
        t = deal()
        t.finish("提前结束")
        while t.queue:
            seat = t.queue[0][1]
            t.act(seat, str(seat), second="2")
        validate_wolf(vars(t))
        for key, changed in (("winners", []), ("counts", {"2": 999}), ("title", "未定")):
            summary = deepcopy(t.summary)
            summary["scores"][0][key] = changed
            self.invalid(t, summary=summary)

    def test_legacy_and_interrupted_rooms_are_not_changed(self):
        t = deal()
        del t.snapshot_version, t.social, t.game_type, t.minds, t.turn_key
        t.player(1).update(persona={"style": "旧档"}, lessons=[])
        before = deepcopy(vars(t))
        validate_wolf(vars(t))
        self.assertEqual(vars(t), before)
        t = deal()
        knife(t, 4)
        moves(t, "p5", "1", "skip")
        t.finish("提前结束")
        validate_wolf(vars(t))

    def test_every_saved_step_of_seeded_games(self):
        rng = random.Random(913)
        seen = set()
        with patch("werewolf.RNG", rng):
            for n in (9, 10, 12):
                for sheriff in (False, True):
                    for mode in ("屠边", "屠城"):
                        for human in (True, False):
                            seats = [dict(agent=None, peer=f"p{i}", name=f"席位{i}") if human or i == 0
                                     else dict(agent=f"member-{i}") for i in range(n)]
                            t = werewolf.Table(seats, sheriff, mode)
                            for _ in range(500):
                                validate_wolf(vars(t))
                                if not t.queue:
                                    break
                                t.paused = False
                                op, seat = t.queue[0]
                                seen.add(op)
                                opts = list(t.options())
                                t.act(seat, rng.choice(opts), "发言", opts[0])
                            self.assertEqual(t.status, "ended")
        self.assertTrue({"plan", "kill", "check", "brew", "vote", "elect", "award", "last", "duel"} <= seen)
