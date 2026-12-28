"""雾港竞标的离线规则、账本、恢复和视图隔离测试。"""
from copy import deepcopy
import json
import random
import unittest
from unittest.mock import patch

from millions import Table


def seats(n, *humans):
    rows = []
    for i in range(1, n + 1):
        if i in humans:
            row = dict(name=f"玩家{i}", agent=None)
            if i != 1:
                row["peer"] = f"私人凭证{i}"
        else:
            row = dict(name=f"玩家{i}", agent=f"member-{i}")
        rows.append(row)
    return rows


def data(value):
    return json.dumps(value, ensure_ascii=False)


def restore(table):
    return Table.load(json.loads(data(vars(table))))


def seal(table, *bids):
    for bid in bids:
        assert table.queue[0][0] == "seal"
        table.act(table.queue[0][1], bid)


def stay(table):
    """完成当前轮的剩余普通回合。"""
    number = table.round
    while table.status == "playing" and table.round == number:
        table.act(table.queue[0][1], "stay")


def ties(table):
    while table.status == "playing":
        seal(table, *(["领航:0"] * len(table.players)))
        stay(table)


class MillionsTests(unittest.TestCase):
    def invalid(self, table, *args, **kwargs):
        before = deepcopy(vars(table))
        with self.assertRaises(ValueError):
            table.act(*args, **kwargs)
        self.assertEqual(before, vars(table))

    def test_setup_and_rejected_inputs(self):
        for bad in (seats(2), seats(9), [{"agent": None}] * 3,
                    [dict(agent=None, peer="重复")] * 3):
            with self.assertRaises(ValueError):
                Table(bad)
        self.assertRaises(ValueError, Table, seats(3), "false")
        for invalid in (1, "false", None):
            self.assertRaises(ValueError, Table, seats(3), random_leader=invalid)
        t = Table(seats(3, 1, 2))
        self.assertEqual(vars(t)["game_type"], "millions")
        self.assertEqual(t.queue, [["seal", 1], ["seal", 2], ["seal", 3]])
        self.assertEqual(t.human(), 1)
        self.assertEqual(t.human("私人凭证2"), 2)
        self.assertRaises(ValueError, t.view, True, "未入座")
        self.assertEqual(t.view()["action"]["op"], "seal")
        for args in [(0, "领航:0"), (True, "领航:0"), (2, "领航:0"), (1, {}),
                     (1, "报务:0"), (1, "领航:-1"), (1, "领航:3"), (1, "护航:0", "泄露"),
                     (1, "领航:0", "", "1")]:
            self.invalid(t, *args, note="不可写入")
        t.paused = True
        self.invalid(t, 1, "护航:1")
        t.paused = False
        t.player(1)["cash"] = 0
        self.assertEqual(set(t.options()), {"领航:0", "鉴宝:0", "护航:0"})
        self.invalid(t, 1, "鉴宝:1")

    def test_random_leader_switch_survives_the_same_first_seat_and_rotation(self):
        with patch("millions.RNG.randint", return_value=1) as draw:
            for enabled in (False, True):
                with self.subTest(enabled=enabled):
                    t = Table(seats(3), random_leader=enabled)
                    self.assertEqual(t.leader, 1)
                    seal(t, "领航:0", "领航:0", "领航:0")
                    stay(t)
                    t = restore(t)
                    self.assertEqual(t.leader, 2)
                    self.assertIs(t.random_leader, enabled)
            draw.assert_called_once_with(1, 3)

    def test_random_leader_drawn_once_and_rotates_after_restore(self):
        with patch("millions.RNG.randint", return_value=4) as draw:
            t = Table(seats(4, 1, 2, 3, 4), random_leader=True)
            for leader in (4, 1, 2, 3, 4, 1):
                order = list(range(leader, 5)) + list(range(1, leader))
                self.assertEqual(t.view()["leader"], leader)
                self.assertEqual(t.queue, [["seal", i] for i in order])
                seal(t, *(["领航:0"] * 4))
                t = restore(t)
                self.assertEqual(t.queue, [["negotiate", i] for i in order])
                stay(t)
            draw.assert_called_once_with(1, 4)
            self.assertEqual(t.status, "ended")

    def test_legacy_snapshot_and_both_sides_of_a_buyout(self):
        t = Table(seats(3, 1, 2, 3))
        seal(t, "领航:0", "领航:0", "领航:0")
        stay(t)
        t.contract.update(pool=10, bonus="护航")
        seal(t, "领航:2", "鉴宝:2", "护航:1")
        t.act(2, "offer:3:3")
        t.act(3, "accept")
        # 模拟旧版已完成第一轮、第二轮已成交但尚未结算的快照。
        for row in t.ledger[0]["rows"]:
            row.pop("details", None)
        t = restore(t)
        t.act(1, "offer:2:1")
        t.act(2, "accept")
        self.assertEqual(t.queue[0], ["seal", 3])
        rows = t.view(peer="私人凭证3")["ledger"][1]["rows"]
        self.assertEqual([r["details"] for r in rows], [
            dict(share=10, hot=1, skill=0, cost=-1, trade=-1),
            dict(share=0, hot=0, skill=0, cost=0, trade=-2),
            dict(share=0, hot=0, skill=0, cost=0, trade=3),
        ])
        self.assertEqual([r["delta"] for r in rows], [9, -2, 3])
        for row in rows[1:]:
            self.assertEqual((row["role"], row["bid"]), ("", None))
        self.assertEqual(restore(t).ledger, t.ledger)

    def test_sealed_bids_notes_and_raises_are_private(self):
        t = Table(seats(4, 1, 2))
        me, guest = t.view(), t.view(True, "私人凭证2")
        self.assertEqual(me["action"]["turn_key"], t.turn_key)
        self.assertIsNone(guest["action"])
        self.assertNotIn("minds", guest)
        t.act(1, "鉴宝:2", note="私有计划", reads=[dict(target=3, suspicion=72, judgment="报价积极")])
        self.assertEqual(t.player(1)["cash"], 4)
        self.assertEqual(t.view()["players"][0]["bid"], 2)
        self.assertEqual(t.view()["my_mind"]["reads"][0]["suspicion"], 72)
        self.assertNotEqual(me["action"]["turn_key"], t.turn_key)
        for payload in (t.view(True, "私人凭证2"), t.prompt()):
            self.assertEqual(payload["counts"], {})
            self.assertTrue(payload["players"][0]["submitted"])
            self.assertEqual(payload["players"][0]["cash"], 6)
            self.assertEqual(payload["players"][0]["role"], "")
            self.assertIsNone(payload["players"][0]["bid"])
            self.assertNotIn("私有计划", data(payload))
            self.assertNotIn("私人凭证", data(payload))
        seal(t, "护航:0")
        t.act(3, "护航:2", note="隐蔽观察", reads=[dict(target=1, suspicion=101, judgment="越界")])
        self.assertEqual(t.prompt()["mind"], dict(reads=[], note="", day=0, period=""))
        self.assertNotIn("member-3", data(t.prompt()))
        self.assertNotIn("隐蔽观察", data(t.prompt()))
        self.assertEqual(t.minds["3"]["reads"], [])
        self.assertNotIn("私人凭证", data(t.view(True)))
        self.assertEqual(t.view(True)["players"][2]["bid"], 2)
        seal(t, "护航:1")
        self.assertEqual(t.view()["counts"], {"领航": 0, "鉴宝": 1, "护航": 3})
        for i in range(1, 5):
            t.act(i, "stay")
        self.invalid(t, 1, "raise", "不能发言")
        t.act(1, "raise")
        self.assertEqual(t.view()["players"][0]["bid"], 3)
        self.assertEqual(t.player(1)["cash"], 3)
        other = t.view(True, "私人凭证2")
        self.assertIsNone(other["players"][0]["bid"])
        self.assertEqual(other["players"][0]["cash"], 6)
        self.assertFalse(any("追加" in r["text"] and "1 号" in r["text"] for r in other["logs"]))
        self.assertIsNone(t.prompt()["players"][0]["bid"])
        other["logs"][0]["text"] = "客户端篡改"
        other["contract"].clear()
        self.assertNotIn("客户端篡改", data(t.log))
        self.assertTrue(t.contract)

    def test_changing_one_secret_does_not_change_any_opponent_payload(self):
        t = Table(seats(3, 1, 2))
        # 对齐与选择无关的行动标识，直接比较对手收到的完整对象。
        with patch("millions.secrets.token_hex", return_value="本次行动"):
            other = deepcopy(t)
            t.act(1, "领航:0")
            other.act(1, "护航:2")
            self.assertEqual(t.view(True, "私人凭证2"), other.view(True, "私人凭证2"))
            t.act(2, "鉴宝:0")
            other.act(2, "鉴宝:0")
            self.assertEqual(t.prompt(), other.prompt())
            t.act(3, "领航:0")
            for i in (1, 2, 3):
                t.act(i, "stay")
            other = deepcopy(t)
            t.act(1, "stay")
            other.act(1, "raise")
            self.assertEqual(t.view(True, "私人凭证2"), other.view(True, "私人凭证2"))
            t.act(2, "stay")
            other.act(2, "stay")
            self.assertEqual(t.prompt(), other.prompt())

    def test_offer_interrupt_recovery_and_available_cash(self):
        t = Table(seats(4))
        t.player(1).update(cash=3, opening=3)
        t.contract.update(pool=11, bonus="护航")
        seal(t, "领航:2", "护航:2", "鉴宝:1", "护航:1")
        for wrong in ("offer:1:1", "offer:2:2", "offer:2:0", "offer:5:1"):
            self.invalid(t, 1, wrong)
        self.invalid(t, 1, "stay", "无效\ud800")
        self.invalid(t, 1, "stay", "字" * 501)
        t.act(1, "offer:2:1", "给你一百万。")
        self.assertEqual(t.queue[:2], [["respond", 2], ["negotiate", 2]])
        self.assertEqual(t.view()["offer"], {"from": 1, "to": 2, "amount": 1})
        self.assertEqual(t.prompt()["offer"], t.view()["offer"])
        self.invalid(t, 2, "withdraw")
        copy = restore(t)
        self.assertEqual(copy.prompt(), t.prompt())
        self.assertEqual(copy.view(True), t.view(True))
        t = copy
        t.act(2, "accept", "成交。")
        self.assertIsNone(t.view()["offer"])
        self.assertEqual(t.queue[0], ["negotiate", 3])
        self.assertEqual([p["cash"] for p in t.players[:2]], [0, 7])
        self.assertEqual(t.view()["players"][0]["cash"], 2)
        self.invalid(t, 2, "stay", "退席后禁言")
        self.invalid(t, 3, "offer:2:2")
        t.act(3, "offer:1:2")
        t.act(1, "reject", "不卖。")
        self.assertEqual(t.player(3)["cash"], 5)
        t.act(4, "withdraw")
        self.assertEqual(t.queue, [["final", 1], ["final", 3]])
        self.invalid(t, 1, "raise")
        t.act(1, "stay")
        t.act(3, "raise")
        book = t.view()["ledger"][0]
        self.assertEqual(book["share"], 5)
        self.assertEqual([r["cash"] for r in book["rows"]], [5, 7, 9, 6])
        self.assertEqual([r["delta"] for r in book["rows"]], [2, 1, 3, 0])
        for i in (1, 3):
            row = book["rows"][i]
            self.assertEqual((row["outcome"], row["role"], row["bid"]), ("退席", "", None))
        self.assertEqual(t.queue[0], ["seal", 2])
        self.assertTrue(all(p["alive"] for p in t.players))

    def test_tied_top_bids_whole_role_fails_and_solo_pilot_gets_bonus(self):
        t = Table(seats(6))
        t.contract.update(pool=9, bonus="领航")
        seal(t, "领航:1", "鉴宝:2", "鉴宝:2", "鉴宝:1", "护航:1", "护航:1")
        stay(t)
        rows = t.ledger[0]["rows"]
        self.assertEqual([r["cash"] for r in rows], [17, 5, 5, 5, 6, 6])
        self.assertEqual([r["outcome"] for r in rows], ["获聘"] + ["落选"] * 5)
        seal(t, "领航:2", "领航:2", "领航:1", "护航:2", "护航:2", "护航:0")
        stay(t)
        self.assertEqual(t.ledger[1]["share"], 0)
        self.assertEqual([r["delta"] for r in t.ledger[1]["rows"]], [0, -1, -1, -1, 0, 0])

    def test_multiple_hires_split_pool_and_conditional_bonuses(self):
        t = Table(seats(8))
        t.contract.update(pool=13, bonus="鉴宝")
        seal(t, "经纪:1", "经纪:2", "报务:2", "鉴宝:0", "护航:0", "护航:1", "报务:1", "鉴宝:0")
        t.act(1, "offer:2:3")
        t.act(2, "accept")
        for i in range(3, 9):
            t.act(i, "withdraw" if i == 6 else "stay")
        for i in (1, 3, 4, 5, 7, 8):
            t.act(i, "withdraw" if i == 8 else "stay")
        self.assertEqual(t.ledger[0]["share"], 3)
        self.assertEqual([p["cash"] for p in t.players], [7, 9, 9, 12, 9, 6, 5, 6])
        t.contract.update(pool=15, bonus="护航")
        seal(t, "报务:2", "领航:1", "鉴宝:0", "护航:2", "经纪:2", "报务:1", "护航:1", "经纪:1")
        t.act(2, "stay")
        t.act(3, "stay")
        t.act(4, "stay")
        t.act(5, "stay")
        t.act(6, "offer:7:1")
        t.act(7, "reject")
        stay(t)
        self.assertEqual([r["delta"] for r in t.ledger[1]["rows"]], [-1, 1, 2, 3, 2, 1, -1, 0])

    def test_last_player_automatic_and_previous_role_restriction(self):
        for stage in ("negotiate", "final"):
            t = Table(seats(3), no_repeat=True)
            seal(t, "鉴宝:2", "领航:0", "护航:1")
            if stage == "final":
                for i in range(1, 4):
                    t.act(i, "stay")
            t.act(1, "withdraw")
            t.act(2, "withdraw")
            self.assertEqual(t.round, 2)
            self.assertEqual(t.ledger[0]["rows"][2]["outcome"], "获聘")
            self.assertEqual([p["previous"] for p in t.view()["players"]], ["鉴宝", "领航", "护航"])
            self.invalid(t, 2, "领航:0")
            self.assertNotIn("领航:2", t.prompt()["action"]["options"])
            seal(t, "鉴宝:0", "领航:0", "护航:0")
            self.assertEqual(t.queue[0], ["negotiate", 2])
            t.act(2, "withdraw")
            t.act(3, "offer:1:1")
            t.act(1, "accept")
            self.assertEqual(t.queue[0], ["seal", 3])
            self.assertEqual(t.ledger[1]["rows"][2]["outcome"], "获聘")

    def test_early_finish_refunds_without_reveal_or_review(self):
        t = Table(seats(3, 1, 2))
        seal(t, "鉴宝:2", "护航:1", "领航:1")
        t.act(1, "offer:2:3")
        t.paused, t.error = True, "等待重试"
        t.finish("提前终止")
        self.assertEqual((t.status, t.queue, t.paused, t.error), ("ended", [], False, ""))
        self.assertEqual([p["cash"] for p in t.players], [6, 6, 6])
        self.assertEqual(t.ledger, [])
        self.assertIsNone(t.view()["offer"])
        self.assertIsNone(t.view()["players"][1]["bid"])
        self.assertEqual(t.view(peer="私人凭证2")["players"][0]["role"], "")
        self.assertNotIn("lesson", t.minds["3"])
        self.invalid(t, 3, "review")

    def test_six_round_tie_humans_and_agent_reviews(self):
        t = Table(seats(3, 1, 2, 3))
        ties(t)
        self.assertEqual((t.status, t.queue, t.round), ("ended", [], 6))
        self.assertEqual(t.summary["winners"], [1, 2, 3])
        self.assertIn("并列", t.result)
        self.assertEqual(t.view()["players"][2]["bid"], 0)
        t = Table(seats(3, 1))
        seal(t, "领航:0")
        with self.assertRaises(TypeError):
            t.act(2, "领航:0", lesson="尚未复盘")
        t.act(2, "领航:0", note="留下判断")
        t.act(3, "领航:0")
        stay(t)
        ties(t)
        self.assertEqual(t.status, "scoring")
        self.assertEqual(t.queue, [["review", 2], ["review", 3]])
        self.assertEqual(t.prompt()["action"]["options"].keys(), {"review"})
        self.assertNotIn("lesson", t.minds["2"])
        self.assertNotIn("留下判断", data(t.prompt()))
        self.invalid(t, 2, "review", "", "3")
        t.act(2, "review", note="覆盖判断")
        t = restore(t)
        self.assertEqual(t.minds["2"]["note"], "留下判断")
        self.assertEqual(t.view()["rated"], 1)
        self.assertNotIn("留下判断", data(t.prompt()))
        t.act(3, "review")
        self.assertEqual(t.status, "ended")
        self.assertEqual(t.queue, [])
        self.assertEqual(t.view()["rated"], 2)
        self.assertNotIn("留下判断", data(t.view()))
        self.assertIn("留下判断", data(t.view(True)["minds"]))
        self.invalid(t, 3, "review")

    def test_retired_last_round_still_private_in_reviews_and_final_report(self):
        t = Table(seats(4, 1, 2))
        for _ in range(5):
            seal(t, *(["领航:0"] * 4))
            stay(t)
        seal(t, "鉴宝:2", "护航:1", "领航:1", "领航:0")
        t.act(2, "withdraw")
        t.act(3, "withdraw", note="最后的判断")
        stay(t)
        self.assertEqual(t.queue, [["review", 3], ["review", 4]])
        self.assertEqual(t.view(True)["players"][2]["role"], "护航")
        for i in (3, 4):
            payload = t.prompt()
            self.assertEqual(payload["seat"], i)
            self.assertEqual(payload["history"], [])
            self.assertNotIn("mind", payload)
            self.assertTrue(all(not {"role", "bid"} & p.keys() for p in payload["players"]))
            self.assertNotIn("最后的判断", data(payload))
            self.assertNotIn("你申报了护航", data(payload))
            if i == 3:
                t.act(i, "review")
        for payload in (t.view(), t.view(True, "私人凭证2")):
            self.assertEqual(payload["players"][2]["role"], "")
            self.assertIsNone(payload["players"][2]["bid"])
            self.assertEqual(payload["players"][3]["role"], "领航")
            for private in ("你申报了护航", "最后的判断", "私人凭证"):
                self.assertNotIn(private, data(payload))
        t.act(4, "review")
        self.assertEqual(t.view(True)["players"][2]["bid"], 1)
        self.assertIsNone(t.view()["players"][2]["bid"])
        self.assertIsNone(t.view(True)["ledger"][-1]["rows"][2]["bid"])
        self.assertEqual(t.view()["players"][1]["role"], "")
        self.assertEqual(t.view(peer="私人凭证2")["players"][1]["role"], "鉴宝")

    def test_every_offer_rejected_hits_finite_action_bound(self):
        t = Table(seats(8))
        for _ in range(6):
            order = [i for _, i in t.queue]
            seal(t, *(["领航:0"] * 8))
            for i in order:
                k = i % 8 + 1
                t.act(i, f"offer:{k}:1")
                t.act(k, "reject")
            self.assertEqual(t.queue, [["final", i] for i in order])
            stay(t)
        for i in range(1, 9):
            t.act(i, "review")
        self.assertEqual((t.status, t.queue, t.rev - 1), ("ended", [], 200))

    def check_round(self, entry, previous, bought, trades):
        rows = entry["rows"]
        contract = entry["contract"]
        retired = sum(r["outcome"] == "退席" for r in rows)
        winners = [r for r in rows if r["outcome"] == "获聘"]
        share = contract["pool"] // len(winners) if winners else 0
        self.assertEqual(entry["share"], share)
        self.assertLess(retired, len(rows))
        expected = 0
        for row in rows:
            self.assertEqual(row["delta"], row["cash"] - previous[row["id"] - 1])
            details = row["details"]
            self.assertTrue(all(type(v) is int for v in details.values()))
            self.assertEqual(sum(details.values()), row["delta"])
            amounts = dict(share=0, hot=0, skill=0, cost=0, trade=trades[row["id"] - 1])
            role, bid = row["role"], row["bid"]
            if not role:
                self.assertEqual((row["outcome"], bid), ("退席", None))
                self.assertEqual(details, amounts)
                continue
            others = [r["bid"] for r in rows if r["role"] == role and r["id"] != row["id"]]
            hired = all(bid > b for b in others)
            self.assertEqual(row["outcome"], "获聘" if hired else "落选")
            if hired:
                hot = role == contract["bonus"]
                bonus = {"领航": len(winners) == 1, "鉴宝": hot, "报务": retired >= 2,
                         "经纪": row["id"] in bought, "护航": False}[role]
                amounts.update(share=share, hot=int(hot), skill=2 * bonus, cost=-bid)
                expected += share + hot + 2 * bonus - bid
            elif role != "护航" and bid:
                amounts["cost"] = -1
                expected -= 1
            self.assertEqual(details, amounts)
        # 买退只是席位之间的转账，整桌净变动只取决于雇佣、加成与竞价损失。
        self.assertEqual(sum(r["delta"] for r in rows), expected)

    def test_all_sizes_random_progress_cash_privacy_and_roundtrip(self):
        rng = random.Random(31)
        seen = set()
        for n in range(3, 9):
            for no_repeat in (True, False):
                with patch("millions.RNG", rng):
                    t = Table(seats(n), no_repeat)
                first = t.view()
                self.assertEqual(first["rounds"], 6)
                self.assertEqual(list(first["roles"]), ["领航", "鉴宝", "护航", "报务", "经纪"][:(n+3)//2])
                for card in t.deck:
                    self.assertIn(card["bonus"], t.roles)
                    self.assertIn(card["pool"], range(9, 16))
                    seen.add(card["name"])
                self.assertEqual(len(set(c["name"] for c in t.deck)), 6)
                for card in t.deck[1:]:
                    self.assertNotIn(card["name"], data(first))
                    self.assertNotIn(card["name"], data(t.prompt()))
                previous = [6] * n
                bought = set()
                trades = [0] * n
                # 每人每轮至多申报、谈判、触发一次答复和终选，外加终局复盘。
                for step in range(25 * n):
                    if not t.queue:
                        break
                    if step % 7 == 0:
                        restored = restore(t)
                        self.assertEqual(restored.prompt(), t.prompt())
                        t = restored
                    action = t.prompt()["action"]
                    self.assertNotIn("ledger", t.prompt())
                    self.assertEqual(t.leader, (t.round - 1) % n + 1)
                    self.assertEqual([action["op"], action["id"]], t.queue[0])
                    self.assertEqual(action["speech"], action["op"] in ("negotiate", "respond"))
                    self.assertTrue(all(p["cash"] >= 0 and p["alive"] for p in t.players))
                    self.assertEqual(sum(p["cash"] for p in t.view()["players"]), sum(previous))
                    choice = rng.choice(list(action["options"]))
                    if choice == "accept":
                        bought.add(t.offer["from"])
                        trades[t.offer["from"] - 1] -= t.offer["amount"]
                        trades[t.offer["to"] - 1] += t.offer["amount"]
                    length, revision = len(t.ledger), t.rev
                    t.act(action["id"], choice)
                    self.assertEqual(t.rev, revision + 1)
                    if len(t.ledger) > length:
                        self.check_round(t.ledger[-1], previous, bought, trades)
                        previous = [r["cash"] for r in t.ledger[-1]["rows"]]
                        bought.clear()
                        trades = [0] * n
                self.assertEqual((t.status, len(t.ledger), t.queue), ("ended", 6, []))
                self.assertEqual(t.summary["winners"], [i+1 for i, v in enumerate(previous) if v == max(previous)])
                self.assertEqual([r["cash"] for r in t.summary["ranking"]], sorted(previous, reverse=True))
        self.assertEqual(len(seen), 8)
