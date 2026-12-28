"""AP1 engine contract. The archive reader and model service have their own tests."""
from copy import deepcopy
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

import beacon
import millions
import werewolf
from game_checks import check_millions, check_wolf


ENGINES = (
    ("wolf", werewolf.Table, check_wolf, 9),
    ("millions", millions.Table, check_millions, 3),
    ("beacon", beacon.Table, beacon.validate, 3),
)


def members(n):
    # Display names are deliberately ambiguous. The engine must keep the IDs intact.
    return [dict(agent=f"private-id-{i}", name="同伴") for i in range(1, n + 1)]


def snapshot(table):
    return json.loads(json.dumps(vars(table)))


def legacy_snapshot(t):
    """Build a v1 portable room, with several historical Alpha seats and their original keys."""
    raw = snapshot(t)
    raw["snapshot_version"] = 1
    raw.pop("social")
    raw.pop("random_leader", None)
    prefix = {"wolf": "", "millions": "m_", "beacon": "b_"}[t.game_type]
    digest = sha256(b"Alpha").hexdigest()
    for p in raw["players"]:
        i = p["id"]
        mind = raw["minds"][str(i)]
        mind.update(persona={}, lessons=[], lesson="")
        if p["agent"] is not None:
            p.update(agent="Alpha", instance=f"{prefix}dragon{i:02d}_{digest}")
            mind.update(persona={"style": "私有人设"}, lessons=["旧经验"], note=f"第{i}席私记")
        elif t.game_type != "wolf":
            p["instance"] = ""
    return raw


def finish_rounds(t):
    while t.status == "playing":
        op, i = t.queue[0]
        choice = dict(talk="say", contribute="power", seal="领航:0",
                      negotiate="stay", final="stay")[op]
        t.act(i, choice, "本局对话" if op == "talk" else "", note=f"本席判断{i}")


class EngineContract(unittest.TestCase):
    def test_new_seats_use_the_member_id_once_and_keep_no_profile_or_strategy(self):
        for kind, engine, check, n in ENGINES:
            with self.subTest(game=kind):
                rows = members(n)
                t = engine(rows)
                self.assertEqual((t.snapshot_version, t.game_type, t.social), (2, kind, False))
                self.assertEqual([p["agent"] for p in t.players], [s["agent"] for s in rows])
                self.assertEqual([p["name"] for p in t.players], ["同伴"] * n)
                self.assertTrue(all("instance" not in p for p in t.players))
                self.assertEqual(t.minds, {str(i): dict(reads=[], note="", day=0, period="")
                                           for i in range(1, n + 1)})
                self.assertNotIn("private-id-", json.dumps(t.prompt()))
                t.social = True
                raw = snapshot(t)
                check(raw)
                self.assertTrue(engine.load(raw).social)
                self.assertEqual(vars(engine.load(raw)), raw)

    @patch("beacon._deal", side_effect=AssertionError("invalid seats drew a route"))
    @patch("millions.RNG.sample", side_effect=AssertionError("invalid seats drew a contract"))
    @patch("werewolf.RNG.shuffle", side_effect=AssertionError("invalid seats shuffled roles"))
    def test_invalid_seats_are_rejected_before_the_deal(self, shuffle, sample, deal):
        for kind, engine, _, n in ENGINES:
            bad = [dict(agent="A"), dict(agent=None), dict(agent=None, peer="g")]
            for s in bad:
                with self.subTest(game=kind, duplicate=s), self.assertRaises(ValueError):
                    engine([s, dict(s)] + members(n - 2))
            for extra in (dict(instance=None), dict(instances=[]), dict(persona={}), dict(lessons=[]),
                          dict(lesson=""), dict(agent="我"), dict(agent=" "), dict(agent=False),
                          dict(peer="guest"), dict(name="\n")):
                rows = members(n)
                rows[0].update(extra)
                with self.subTest(game=kind, extra=extra), self.assertRaises(ValueError):
                    engine(rows)

        for draw in (shuffle, sample, deal):
            draw.assert_not_called()

    def test_guest_and_explicit_member_may_share_a_label_but_never_a_seat(self):
        for kind, engine, check, n in ENGINES:
            with self.subTest(game=kind):
                rows = members(n)
                rows[0] = dict(agent="guest:one", name="同伴")
                rows[1] = dict(agent=None, name="同伴", peer="one")
                t = engine(rows)
                check(snapshot(t))
                self.assertEqual(t.human("one"), 2)
                self.assertEqual(t.player(1)["agent"], "guest:one")
                self.assertEqual(t.agents(), [1] + list(range(3, n + 1)))
                guest = t.view(True, "one")
                self.assertEqual([p["agent"] for p in guest["players"][:2]], [True, False])
                self.assertNotIn("guest:one", json.dumps(guest))

    def test_twelve_seats_and_guests_keep_only_public_display_fields(self):
        rows = members(10) + [dict(agent=None, name="我"),
                              dict(agent=None, peer="secret-peer", name="访客")]
        with patch("werewolf.RNG.shuffle", lambda deck: None):
            t = werewolf.Table(rows, sheriff=True)
        self.assertEqual([p["role"] for p in t.players], werewolf.DECKS[12])
        self.assertEqual((t.human(), t.human("secret-peer")), (11, 12))
        for data in (t.prompt(), t.view(True, "secret-peer")):
            self.assertNotIn("private-id-", json.dumps(data))
            self.assertNotIn("secret-peer", json.dumps(data))
            self.assertTrue(all(type(p["agent"]) is bool for p in data["players"]))
        t.finish("提前结束")
        for i in range(1, 6):
            t.act(i, "1", second="2")
        raw = snapshot(t)
        check_wolf(raw)
        t = werewolf.Table.load(raw)
        self.assertEqual(t.queue, [["award", i] for i in range(6, 11)] + [["scores", 0]])
        for i in range(6, 11):
            t.act(i, "2", second="1")
        check_wolf(snapshot(t))
        self.assertEqual(t.status, "ended")
        self.assertEqual([r["winners"] for r in t.summary["scores"]], [[1, 2], [1, 2]])

    def test_reviews_have_no_input_from_private_play_and_skip_keeps_the_result(self):
        for kind, engine, check, n in ENGINES[1:]:
            with self.subTest(game=kind):
                t = engine(members(n))
                finish_rounds(t)
                self.assertEqual(t.status, "scoring")
                before = deepcopy((t.summary, t.result, t.ledger, t.minds))
                prompt = t.prompt()
                self.assertEqual(set(prompt), {"game_type", "seat", "players", "action", "history"})
                self.assertEqual(prompt["history"], [])
                self.assertTrue(all(set(p) == {"id", "name", "agent"} for p in prompt["players"]))
                self.assertNotIn("turn_key", prompt["action"])
                self.assertEqual(prompt["action"]["op"], "review")
                t.act(1, "review", note="不可写入局内")
                raw = snapshot(t)
                check(raw)
                t = engine.load(raw)
                self.assertEqual(t.queue, [["review", 2], ["review", 3]])
                t.skip_review()
                check(snapshot(t))
                self.assertEqual((t.rated, t.status, t.queue), (1, "ended", []))
                self.assertEqual((t.summary, t.result, t.ledger, t.minds), before)
                self.assertRaises(ValueError, t.skip_review)

    def test_old_private_profiles_are_archived_but_never_projected_even_to_host(self):
        for kind, engine, check, n in ENGINES:
            with self.subTest(game=kind), patch("werewolf.RNG.shuffle", lambda deck: None):
                raw = legacy_snapshot(engine(members(n)))
                check(raw)
                t = engine.load(raw)
                self.assertEqual(snapshot(t), raw)
                host = t.view(True)
                payload = t.prompt()
                self.assertEqual(host["minds"]["2"]["note"], "第2席私记")
                self.assertEqual(payload["mind"]["note"], "第1席私记")
                self.assertNotIn("第2席私记", json.dumps(payload, ensure_ascii=False))
                for mind in [payload["mind"], *host["minds"].values()]:
                    self.assertEqual(set(mind), {"reads", "note", "day", "period"})
                for output in (host, payload, t.view()):
                    for token in ("instance", "私有人设", "旧经验", "lesson", "persona"):
                        self.assertNotIn(token, json.dumps(output, ensure_ascii=False))
                t.act(1, {"wolf":"skip", "millions":"领航:1", "beacon":"say"}[kind],
                      "行动" if kind == "beacon" else "", note="第一席更新")
                self.assertEqual(t.prompt()["mind"]["note"], "第2席私记")
                self.assertEqual(t.minds["1"]["persona"], {"style":"私有人设"})
                self.assertEqual(t.minds["1"]["lessons"], ["旧经验"])

    def test_old_duplicate_controller_can_finish_in_seat_order_without_sharing_minds(self):
        for kind, engine, check, n in ENGINES:
            with self.subTest(game=kind):
                t = engine(members(n))
                if kind == "wolf":
                    t.finish("平局")
                else:
                    finish_rounds(t)
                raw = legacy_snapshot(t)
                before = deepcopy(raw)
                check(raw)
                t = engine.load(raw)
                self.assertEqual(t.agents(), list(range(1, n + 1)))
                for i in (1, 2):
                    data = json.dumps(t.prompt(), ensure_ascii=False)
                    for text in ("instance", "旧经验", "私有人设", f"第{3-i}席私记"):
                        self.assertNotIn(text, data)
                    if kind == "wolf":
                        t.act(i, "1", second="2")
                    else:
                        t.act(i, "review")
                    t = engine.load(snapshot(t))
                if kind == "wolf":
                    for i in range(3, n + 1):
                        t.act(i, "1", second="2")
                    self.assertEqual(len(t.ratings), n)
                else:
                    t.skip_review()
                    self.assertEqual(t.minds["3"]["lesson_status"], "skipped")
                check(snapshot(t))
                self.assertEqual((t.snapshot_version, t.status), (1, "ended"))
                self.assertEqual(raw, before)
