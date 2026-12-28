"""灯塔接力离线规则、存档和各席隐私。"""
from copy import deepcopy
from itertools import product
import json
import random
import unittest
from unittest.mock import patch

import beacon
from test_afterparty_engines import legacy_snapshot


def seats(n, *humans):
    rows = []
    for i in range(1, n + 1):
        row = dict(name=f"玩家{i}", agent=f"member-{i}")
        if i in humans:
            row = dict(name=f"玩家{i}", agent=None)
            if i > 1:
                row["peer"] = f"访客令牌{i}"
        rows.append(row)
    return rows


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def solution(table):
    """用最多 64 种分工独立验证本轮可解。"""
    for choices in product(("power", "focus"), repeat=len(table.players)):
        power = focus = 0
        for p, choice in zip(table.players, choices):
            if choice == "power":
                power += 2 if p["specialty"] == "power" else 1
            else:
                focus += 2 if p["specialty"] == "focus" else 1
        if power >= table.station["power"] and focus >= table.station["focus"]:
            return choices, power, focus
    raise AssertionError("不存在能点亮本轮灯塔的分工")


def talk(t):
    for _ in t.players:
        t.act(t.queue[0][1], "say", "我可以配合补位。")


def complete(t, successes=2):
    for _ in range(3):
        talk(t)
        jobs = solution(t)[0] if t.round <= successes else ["power"] * len(t.players)
        for _ in t.players:
            i = t.queue[0][1]
            t.act(i, jobs[i - 1])


class BeaconTests(unittest.TestCase):
    def test_initial_seats_and_private_instructions(self):
        t = beacon.Table(seats(4, 1, 2))
        self.assertEqual(vars(t)["game_type"], "beacon")
        self.assertEqual((t.human(), t.human("访客令牌2"), t.human("未入座")), (1, 2, 0))
        self.assertEqual(t.agents(), [3, 4])
        self.assertEqual(t.queue, [["talk", i] for i in range(1, 5)])
        self.assertEqual((t.round, t.rounds, t.leader, t.goal, t.lit), (1, 3, 1, 2, 0))
        self.assertTrue(t.station["name"])
        self.assertTrue(solution(t))
        self.assertTrue(all(p["alive"] and not p["choice"] for p in t.players))
        self.assertEqual(t.request(), dict(op="talk", id=1, title=t.period, options=t.options(),
                                           speech=True, turn_key=t.turn_key))
        self.assertEqual(set(t.options()), {"say"})
        no_cards = beacon.Table([dict(agent="Alpha"), dict(agent="Beta")])
        self.assertEqual(no_cards.agents(), [1, 2])
        self.assertEqual(no_cards.human(), 0)

    def test_invalid_seats_are_rejected_before_play(self):
        for bad in (None, {}, seats(1), seats(7), [None, {}], [{"agent": None}] * 2,
                    [dict(agent=None, peer="重复")] * 2, [dict(agent="Beta", peer="串席")] * 2,
                    [dict(agent=[])] * 2, [dict(agent="")] * 2, [dict(agent="Beta", name=[])] * 2,
                    [dict(agent="A", instance="b_fish01"), dict(agent="B")]):
            with self.subTest(seats=bad), self.assertRaises(ValueError):
                beacon.Table(bad)
        t = beacon.Table(seats(2))
        for index in (True, 0, 3, "1"):
            with self.assertRaises(ValueError):
                t.player(index)

    def test_all_sizes_exactly_three_achievable_rounds_and_one_review_per_agent(self):
        for n in range(2, 7):
            t = beacon.Table(seats(n))
            for r in (1, 2, 3):
                self.assertEqual((t.round, t.status), (r, "playing"))
                order = list(range(1, n + 1))
                offset = (r - 1) % n
                order = order[offset:] + order[:offset]
                self.assertEqual([i for op, i in t.queue if op == "talk"], order)
                self.assertEqual(t.leader, order[0])
                jobs, power, focus = solution(t)
                station = t.station.copy()
                talk(t)
                self.assertEqual(t.queue, [["contribute", i] for i in order])
                for i in order:
                    self.assertEqual(set(t.options()), {"power", "focus"})
                    self.assertFalse(t.request()["speech"])
                    before = t.turn_key
                    t.act(i, jobs[i - 1])
                    self.assertNotEqual(t.turn_key, before)
                self.assertEqual(t.ledger[-1], dict(round=r, station=station, power=power, focus=focus,
                                                    success=True))
            self.assertEqual(t.summary, dict(won=True, lit=3, goal=2))
            self.assertEqual(t.status, "scoring")
            self.assertEqual(t.queue, [["review", i] for i in range(1, n + 1)])
            for i in range(1, n + 1):
                self.assertEqual(set(t.options()), {"review"})
                t.act(i, "review")
            self.assertEqual((t.status, t.rev, t.rated, t.queue), ("ended", 1 + 7 * n, n, []))
            self.assertEqual(t.options(), {})
            self.assertRaises(ValueError, t.request)

    def test_specialties_alone_do_not_win_or_end_a_round_early(self):
        for n in range(2, 7):
            t = beacon.Table(seats(n, *range(1, n + 1)))
            for _ in range(3):
                talk(t)
                for _ in range(n):
                    i = t.queue[0][1]
                    t.act(i, t.player(i)["specialty"])
            self.assertEqual(t.summary, dict(won=False, lit=1, goal=2))
            self.assertEqual((t.status, t.rev, t.rated), ("ended", 1 + 6 * n, 0))
            self.assertIn("失败", t.result)
        t = beacon.Table(seats(2, 1, 2))
        complete(t)
        self.assertEqual(t.summary, dict(won=True, lit=2, goal=2))
        self.assertIn("获胜", t.result)

    def test_two_humans_can_see_their_points_and_fill_every_target(self):
        # 目标不同时由擅长高需求项的队员留守；相同时约好分头行动。
        seen = set()
        with patch("beacon.RNG", random.Random(701)):
            for _ in range(48):
                t = beacon.Table(seats(2, 1, 2))
                self.assertIn("两座", t.view()["logs"][0]["text"])
                views = {1: lambda: t.view(), 2: lambda: t.view(peer="访客令牌2")}
                for _ in range(3):
                    station = t.view()["station"]
                    target = (station["power"], station["focus"])
                    self.assertIn(target, {(1, 2), (2, 1), (1, 1), (2, 2)})
                    jobs = tuple(views[i]()["players"][i-1]["specialty"] for i in (1, 2))
                    seen.add((target, jobs))
                    high = jobs[0] if target[0] == target[1] else max(beacon.JOBS, key=station.get)
                    low = "focus" if high == "power" else "power"
                    owner = jobs.index(high) + 1
                    talk(t)
                    for _ in range(2):
                        i = t.queue[0][1]
                        options = views[i]()["action"]["options"]
                        self.assertIn("2 点", options[jobs[i-1]])
                        choice = high if i == owner else low
                        if choice != jobs[i-1]:
                            self.assertIn("1 点", options[choice])
                        t.act(i, choice)
                    self.assertEqual(t.ledger[-1][high], 2)
                    self.assertEqual(t.ledger[-1][low], 1 if jobs[0] == jobs[1] else 2)
                    self.assertTrue(t.ledger[-1]["success"])
                self.assertTrue(t.summary["won"])
        for target, count in (((1, 2), 3), ((2, 1), 3), ((1, 1), 4), ((2, 2), 2)):
            self.assertEqual(sum(goal == target for goal, _ in seen), count, target)

    def invalid(self, t, *args, **kwargs):
        before = deepcopy(vars(t))
        with self.assertRaises(ValueError):
            t.act(*args, **kwargs)
        self.assertEqual(before, vars(t))

    def test_rejected_actions_preserve_turn_and_paused_table_can_resume(self):
        t = beacon.Table(seats(2, 1))
        for move in ((2, "say", "抢先"), (True, "say", "错误"), (1, {}, "错误"),
                     (1, "say", "    "), (1, "say", "字" * 501), (1, "say", "坏\ud800"),
                     (1, "say", "错误", "2"), (1, "focus"), (1, "review")):
            self.invalid(t, *move, note="禁止写入")
        t.paused = True
        self.invalid(t, 1, "say", "暂停")
        t.paused = False
        talk(t)
        self.invalid(t, 1, "power", "泄露")
        self.invalid(t, 1, "say", "重复发言")
        t.act(1, "focus")
        self.invalid(t, 1, "power")
        self.assertEqual(t.queue, [["contribute", 2]])

    def test_early_finish_and_partial_review_preserve_the_settled_result(self):
        t = beacon.Table(seats(3, 1))
        talk(t)
        with self.assertRaises(TypeError):
            t.act(1, "power", lesson="常规行动不允许存经验")
        t.act(1, "power")
        self.assertRaises(ValueError, t.skip_review)
        t.paused, t.error = True, "等待继续"
        t.finish("房主提前结束")
        self.assertEqual((t.status, t.summary, t.queue, t.ledger), ("ended", None, [], []))
        self.assertEqual((t.paused, t.error), (False, ""))
        self.assertNotIn("lesson", t.minds["1"])
        self.invalid(t, 2, "power")
        self.assertRaises(ValueError, t.finish, "重复")
        t = beacon.Table(seats(3, 1))
        complete(t, successes=0)
        result = t.result
        self.assertFalse(t.summary["won"])
        self.assertRaises(ValueError, t.finish, "不能改判")
        self.invalid(t, 2, "review", "不可发言")
        before = deepcopy(t.minds)
        t.act(2, "review", note="不能覆盖笔记")
        t.paused, t.error = True, "复盘出错"
        t.skip_review()
        self.assertEqual((t.status, t.rated, t.result, t.queue), ("ended", 1, result, []))
        self.assertEqual((t.paused, t.error), (False, ""))
        self.assertEqual(t.minds, before)
        self.assertIn("跳过了剩余 1 个模型席", t.log[-1]["text"])
        self.assertRaises(ValueError, t.skip_review)

    def test_private_reads_only_merge_valid_updates_and_preserve_last_observation(self):
        t = beacon.Table(seats(3, 1))
        first = dict(target=2, suspicion=85, judgment="双方可能重复供能")
        second = dict(target=3, suspicion=5, judgment="有明确分工")
        t.act(1, "say", "说说分工", note="计划\n补位", reads=[first, second, 7, {},
              dict(first, target=1), dict(first, target=True), dict(first, target=4),
              dict(first, suspicion=True), dict(first, suspicion=120)])
        self.assertEqual(t.minds["1"]["reads"], [first, second])
        self.assertEqual(t.minds["1"]["note"], "计划 补位")
        t.act(2, "say", "同意")
        t.act(3, "say", "可以")
        updated = dict(first, suspicion=0, judgment="已经协调好")
        t.act(1, "focus", reads=[updated])
        self.assertEqual(t.minds["1"]["reads"], [updated, second])
        self.assertEqual(t.minds["1"]["note"], "计划 补位")
        self.assertEqual((t.minds["1"]["day"], t.minds["1"]["period"]), (1, t.period))

    def test_guest_cannot_enable_god_mode_or_borrow_someone_elses_instructions(self):
        t = beacon.Table(seats(4, 1, 2))
        self.assertRaises(ValueError, t.view, True, "错误凭证")
        self.assertEqual(t.view()["action"], t.request())
        self.assertIsNone(t.view(True, "访客令牌2")["action"])
        t.act(1, "say", "公开计划", note="房主私密笔记")
        self.assertEqual(t.view()["my_mind"]["note"], "房主私密笔记")
        t.act(2, "say", "收到", note="访客私密笔记")
        payload = t.prompt()
        self.assertEqual(payload["seat"], 3)
        self.assertEqual(payload["mind"], {"note": "", "day": 0, "period": "", "reads": []})
        self.assertNotIn("turn_key", payload["action"])
        guest = t.view(True, "访客令牌2")
        self.assertEqual(guest["my_mind"]["note"], "访客私密笔记")
        self.assertNotIn("访客私密笔记", encode(payload))
        for view, channel in ((guest, "logs"), (payload, "history")):
            self.assertNotIn("minds", view)
            self.assertNotIn("deck", view)
            self.assertIn("公开计划", encode(view))
            for private in ("访客令牌", "房主私密笔记", "member-"):
                self.assertNotIn(private, encode(view))
            self.assertEqual([row["to"] for row in view[channel] if row["ch"] == "dm"], [view["me"]])
            self.assertEqual([p["id"] for p in view["players"] if p["specialty"]], [view["me"]])
        god = t.view(True)
        self.assertIn("房主私密笔记", encode(god["minds"]))
        self.assertNotIn("访客令牌", encode(god))
        self.assertTrue(all(p["specialty"] for p in god["players"]))
        self.assertIsNone(god["action"])

    def test_secret_contribution_is_indistinguishable_until_settlement(self):
        t = beacon.Table(seats(3, 1, 2))
        talk(t)
        other = deepcopy(t)
        t.act(1, "focus", note="私人策略")
        other.act(1, "power", note="另一策略")
        other.turn_key = t.turn_key
        guest = t.view(True, "访客令牌2")
        self.assertEqual(guest, other.view(True, "访客令牌2"))
        self.assertTrue(guest["players"][0]["submitted"])
        self.assertEqual(guest["players"][0]["choice"], "")
        self.assertEqual(t.view()["players"][0]["choice"], "focus")
        self.assertEqual(other.view(True)["players"][0]["choice"], "power")
        for table in (t, other):
            table.act(2, "power")
        other.turn_key = t.turn_key
        self.assertEqual(t.prompt(), other.prompt())
        t.finish("提前结束")
        self.assertEqual(t.view(True, "访客令牌2")["players"][0]["choice"], "")
        self.assertNotIn("私人策略", encode(t.view(True, "访客令牌2")))

    def test_reviews_and_snapshots_never_expose_other_players_private_data(self):
        t = beacon.Table(seats(4, 1, 2))
        t.minds["3"]["note"] = "交替确认两项缺口"
        t.minds["4"]["note"] = "第四席私人策略"
        complete(t)
        t.act(3, "review")
        payload = t.prompt()
        self.assertNotIn("mind", payload)
        self.assertNotIn("ledger", payload)
        self.assertEqual(payload["history"], [])
        self.assertTrue(all(not {"choice", "specialty"} & p.keys() for p in payload["players"]))
        for view in (payload, t.view(), t.view(True, "访客令牌2")):
            for private in ("交替确认", "第四席私人策略", "访客令牌"):
                self.assertNotIn(private, encode(view))
        for view in (t.view(), t.view(True, "访客令牌2")):
            self.assertEqual(view["ledger"], t.ledger)
            self.assertEqual(view["players"][2]["choice"], "")
            self.assertEqual(view["players"][2]["specialty"], "")
        t.act(4, "review")
        self.assertRaises(ValueError, t.prompt)
        guest = t.view(True, "访客令牌2")
        self.assertEqual(guest["report_end"], len(guest["logs"]) - 1)
        self.assertEqual(guest["rated"], guest["total"])
        self.assertNotIn("交替确认", encode(guest))
        god = t.view(True)
        self.assertIn("交替确认", encode(god["minds"]))
        self.assertTrue(god["players"][2]["choice"])
        payload["players"][0].clear()
        payload["action"]["options"].clear()
        for view in (guest, god):
            view["station"].clear()
            view["ledger"][0]["station"].clear()
            view["players"][0].clear()
            view["summary"].clear()
            view["logs"][0].clear()
        god["minds"]["3"].clear()
        self.assertTrue(t.ledger[0]["station"] and t.station and t.players[0] and t.summary and t.log[0])
        self.assertEqual(t.minds["3"]["note"], "交替确认两项缺口")
        self.assertEqual(t.minds["4"]["note"], "第四席私人策略")

    def test_unseated_host_only_receives_public_history_unless_god_is_true(self):
        t = beacon.Table(seats(3))
        for flag in (False, "true", 1, None):
            state = t.view(flag)
            self.assertIsNone(state["action"])
            self.assertEqual(state["me"], 0)
            self.assertNotIn("minds", state)
            self.assertTrue(all(not p["specialty"] for p in state["players"]))
            self.assertTrue(all(row["ch"] == "public" for row in state["logs"]))
        self.assertEqual(len(t.view(True)["minds"]), 3)

    def restored(self, t):
        data = json.loads(encode(vars(t)))
        beacon.validate(data)
        other = beacon.Table.load(data)
        self.assertEqual(data, vars(t))
        data["deck"][0].clear()
        data["minds"].clear()
        self.assertEqual(other.view(True), t.view(True))
        self.assertEqual(other.view(), t.view())
        self.assertEqual(other.view(peer="访客令牌2"), t.view(peer="访客令牌2"))
        if t.queue:
            self.assertEqual(other.prompt(), t.prompt())
        return other

    def test_save_and_restore_every_turn_and_pause_without_redealing(self):
        for n in range(2, 7):
            t = beacon.Table(seats(n, 1, 2))
            self.assertEqual(t.snapshot_version, 2)
            original = deepcopy(t.deck)
            steps = 0
            while t.queue:
                t.paused = True
                t = self.restored(t)
                t.paused = False
                op, i = t.queue[0]
                if op == "talk":
                    t.act(i, "say", "保持协作", note="等待汇总")
                elif op == "contribute":
                    t.act(i, "power")
                else:
                    t.act(i, "review")
                steps += 1
                self.assertLessEqual(steps, 7 * n - 2)
            t = self.restored(t)
            self.assertEqual(t.deck, original)
            self.assertEqual((steps, t.status, t.lit), (7 * n - 2, "ended", 0))

    def test_archiving_early_finish_or_skipped_reviews_keeps_secrets(self):
        t = beacon.Table(seats(4, 1, 2))
        talk(t)
        t.act(1, "focus")
        t.finish("提前结束")
        early = self.restored(t)
        self.assertEqual(early.view(peer="访客令牌2")["players"][0]["choice"], "")
        t = beacon.Table(seats(4, 1, 2))
        complete(t)
        t.act(3, "review")
        t.skip_review()
        restored = self.restored(t)
        self.assertEqual((restored.rated, restored.status), (1, "ended"))
        self.assertNotIn("lesson_status", restored.minds["4"])
        changed = deepcopy(vars(t))
        changed["rated"] = 2
        self.assertRaises(ValueError, beacon.validate, changed)
        # v1 records a marker for each skipped seat. Keep checking the old contract.
        old = legacy_snapshot(t)
        old["minds"]["3"].update(lesson="公开分工再选择", lesson_status="saved")
        old["minds"]["4"]["lesson_status"] = "skipped"
        self.assertEqual(self.restored(beacon.Table.load(old)).minds["4"]["lesson_status"], "skipped")
        del old["minds"]["4"]["lesson_status"]
        self.assertRaises(ValueError, beacon.validate, old)

    def test_corrupt_archives_cannot_change_actor_private_log_or_outcome(self):
        def reject(table, *changes):
            for update in changes:
                data = deepcopy(vars(table))
                update(data)
                with self.subTest(line=update.__code__.co_firstlineno), self.assertRaises(ValueError):
                    beacon.validate(data)
        t = beacon.Table(seats(3, 1, 2))
        for key in ("game_type", "deck", "round", "rounds", "goal", "ledger", "report_end", "rated"):
            reject(t, lambda d: d.pop(key))
        reject(t, lambda d: d.update(round=True), lambda d: d.update(rounds=2),
               lambda d: d.update(round=4), lambda d: d.update(goal=3),
               lambda d: d.update(deck=[]), lambda d: d["deck"][0]["specialties"].pop(),
               lambda d: d["deck"][0]["station"].update(focus=-1),
               lambda d: d["deck"][1]["station"].update(power=True),
               lambda d: d["deck"][2]["station"].update(secret="泄露"),
               lambda d: d["players"][0].update(choice="power"),
               lambda d: d["players"][1].update(specialty="无效"),
               lambda d: d.update(queue=[["talk", True], ["talk", 2], ["talk", 3]]),
               lambda d: d.update(queue=[["talk", 3]]), lambda d: d["queue"].reverse(),
               lambda d: d["log"][1].update(ch="public", channel="public", to=0),
               lambda d: d["log"][1].update(to=2))
        talk(t)
        t.act(1, "power")
        reject(t, lambda d: d["players"][0].update(choice=""),
               lambda d: d.update(queue=[["contribute", 1], ["contribute", 2], ["contribute", 3]]))
        t = beacon.Table(seats(4, 1, 2))
        complete(t)
        reject(t, lambda d: d["ledger"].pop(), lambda d: d["ledger"][0].update(choices=[]),
               lambda d: d["ledger"][0].update(success=False), lambda d: d["ledger"][0].update(power=99),
               lambda d: d["summary"].update(won=False), lambda d: d["summary"].update(lit=True),
               lambda d: d.update(rated=1), lambda d: d.update(queue=[["review", 2]]),
               lambda d: d.update(report_end=0), lambda d: d.update(status="playing"),
               lambda d: d.update(result="伪造的结果"),
               lambda d: d["players"][0].update(choice="focus"),
               lambda d: d["log"][0].update(secret=d["log"][1]["text"]),
               lambda d: d["minds"]["3"].update(lesson_status="skipped"),
               lambda d: d["minds"]["4"].update(lesson="尚未复盘，不能写经验"),
               lambda d: d["minds"]["4"].update(reads=[dict(target=4, suspicion=50, judgment="自己")]))
        t = beacon.Table(seats(4, 1, 2))
        complete(t, successes=0)
        false_total = 5 if t.ledger[0]["power"] == 4 else 4
        reject(t, lambda d: d["ledger"][0].update(power=false_total))
        for bad in (None, {}, [], {"deck": []}):
            self.assertRaises(ValueError, beacon.validate, bad)
