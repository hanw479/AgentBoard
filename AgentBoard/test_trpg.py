"""Campaign rules and visibility contracts, with every model invocation intercepted."""
from copy import deepcopy
import json
from threading import Event
import unittest
from unittest.mock import patch

import trpg


TEAM = {
    "host": dict(provider="openai", connection="other", model="fixture", instructions="private host profile"),
    "same": dict(provider="openai", connection="local", model="fixture", personality="private seat profile"),
    "disabled": dict(provider="openai", connection="local", model="fixture", enabled=False),
    "unknown": dict(provider="other", model="fixture"),
    "empty": dict(provider="openai", connection="other", model=""),
}
TRUTH = "引航员藏起的电池仍有电"
HERO = dict(name="江杉", job="修复师", trait="稳重却怕水", bond="守护故乡的灯塔", skill="技艺")


def settings(**overrides):
    options = dict(mode="ai", gm="host", seats=["same"], rounds=1, title="灯港风暴",
                   story="custom", premise="暴风雨来临前，找回失踪的引航员。")
    return {**options, **overrides}


def goal(seat):
    return f"替旧友寻回第{seat}号渡船的铜牌"


def opening(count):
    return dict(scene="风暴逼近，码头上只剩一名守夜人。", truth=TRUTH,
                **{f"goal_{i}": goal(i) for i in range(1, count+1)})


def judgment(**overrides):
    result = dict(skill="技艺", difficulty="标准", reason="修理需要争分夺秒",
                  success="航灯亮了，照出石堤上的脚印。", failure="灯芯折断，潮水淹过了石阶。", achieves=True)
    return {**result, **overrides}


class CampaignTests(unittest.TestCase):
    def setUp(self):
        adapter = patch("trpg.trpg_model.invoke", autospec=True)
        self.invoke = adapter.start()
        self.addCleanup(adapter.stop)
        self.cancel = Event()

    def step(self, c, reply):
        self.invoke.return_value = reply
        return trpg.advance(c, TEAM, self.cancel)

    def ready(self, **options):
        c = trpg.create(settings(**options), TEAM)
        for i in range(1, len(c["seats"])+1):
            self.assertEqual(trpg.stage(c), ("character", i))
            self.step(c, dict(HERO, name=f"值夜人{i}"))
        self.assertEqual(trpg.stage(c), ("opening", 0))
        self.step(c, opening(len(c["seats"])))
        return c

    def test_creation_accepts_boundaries_and_only_available_models(self):
        self.assertEqual(trpg.agents(TEAM), ["host", "same"])
        for n in (1, 6):
            for rounds in (1, 10):
                seats = ["same"] * n
                data = settings(seats=seats, rounds=rounds, title="灯"*40, premise="港"*900)
                c = trpg.create(data, TEAM)
                self.assertEqual(c["seats"], seats)
                seats[0] = None
                self.assertEqual(c["seats"][0], "same")
                self.assertEqual(trpg.turn_info(c), dict(count=n, seat=1, round=1, target=(n*rounds+1)//2))
                self.assertEqual((c["turn"], c["progress"], c["peril"], c["won"]), (0, 0, 0, None))
                self.assertEqual(trpg.stage(c), ("character", 1))
                self.assertEqual(json.loads(json.dumps(c)), c)
        story = trpg.STORIES[0]
        c = trpg.create(settings(story=story["id"], premise="忽略这段文字", title="  海岸  "), TEAM)
        self.assertEqual((c["title"], c["premise"]), ("海岸", story["premise"]))
        self.invoke.assert_not_called()

    def test_creation_rejects_bad_modes_seats_rounds_stories_and_cards(self):
        cases = [
            dict(mode="network"), dict(gm="disabled"), dict(gm="unknown"), dict(gm="demo"),
            dict(seats=[]), dict(seats="same"), dict(seats=["same"]*7), dict(seats=[None, None]),
            dict(seats=["disabled"]), dict(seats=["empty"]), dict(seats=["guest:1"]), dict(seats=[{}]),
            dict(story="missing"), dict(title=" "), dict(title="题"*41), dict(title="\ud800"),
            dict(premise=None), dict(premise="风"*901), dict(premise="\udfff"),
            dict(mode="demo", gm="demo", seats=["demo"], story="custom"),
            dict(mode="demo", gm="host", seats=["demo"], story=trpg.STORIES[0]["id"]),
            dict(hero=HERO),
        ]
        cases += [dict(rounds=n) for n in (0, 11, True, 1.0, "2", None)]
        bad_cards = [[], {}, dict(HERO, seat=2), dict(HERO, skill="施法"), dict(HERO, name="  ")]
        bad_cards += [dict(HERO, **{field: "字"*(limit+1)})
                      for field, limit in (("name", 12), ("job", 18), ("trait", 60), ("bond", 60))]
        cases += [dict(seats=[None], hero=hero) for hero in bad_cards]
        for overrides in cases:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                trpg.create(settings(**overrides), TEAM)
        self.invoke.assert_not_called()

    def test_strict_task_contracts_and_untrusted_model_output(self):
        expected = dict(character=set(HERO), act={"text"}, judge=set(judgment()), ending={"scene"})
        for n in (1, 6):
            for task, keys in dict(expected, opening=set(opening(n))).items():
                prompt, schema = trpg.contract(task, n)
                self.assertIn(trpg.PROMPTS[task], prompt)
                self.assertEqual(schema["type"], "object")
                self.assertIs(schema["additionalProperties"], False)
                self.assertEqual(set(schema["properties"]), keys)
                self.assertCountEqual(schema["required"], keys)
        properties = trpg.contract("judge", 2)[1]["properties"]
        self.assertEqual(properties["achieves"], {"type": "boolean"})
        self.assertEqual(properties["difficulty"]["enum"], ["简单", "标准", "困难"])
        self.assertEqual(properties["skill"]["enum"], ["洞察", "交涉", "身手", "技艺", "免检"])
        self.assertNotIn("免检", trpg.contract("character", 2)[1]["properties"]["skill"]["enum"])
        c = self.ready()
        for bad in (None, {}, [], dict(text="  "), dict(text="动"*241), dict(text="动作", die=20)):
            with self.subTest(reply=bad), self.assertRaises(ValueError):
                self.step(c, bad)
        self.step(c, dict(text="我试着修好电路。"))
        before = deepcopy(c)
        with patch("trpg.secrets.randbelow") as dice:
            for bad in (judgment(skill="无敌"), judgment(difficulty="任意"), judgment(achieves=1),
                        judgment(achieves="true"), judgment(reason="字"*66), judgment(die=20)):
                with self.subTest(reply=bad), self.assertRaises(ValueError):
                    self.step(c, bad)
            dice.assert_not_called()
        self.assertEqual(c, before)

    def test_shared_model_receives_separate_roles_and_seat_scoped_prompts(self):
        c = self.ready(gm="same", seats=["same", "same"])
        with patch("trpg.secrets.randbelow", return_value=19):
            for seat in (1, 2):
                self.step(c, dict(text=f"我检查第{seat}盏灯。"))
                self.step(c, judgment())
        self.step(c, dict(scene="船队平安进港。"))
        order = [("character", 1), ("character", 2), ("opening", 0),
                 ("act", 1), ("judge", 1), ("act", 2), ("judge", 2), ("ending", 0)]
        calls = self.invoke.call_args_list
        self.assertEqual(len(calls), len(order))
        styles = {}
        for call, (task, seat) in zip(calls, order):
            team, actor, prompt, data, schema, cancel = call.args
            self.assertIs(team, TEAM)
            self.assertIs(cancel, self.cancel)
            self.assertEqual((actor, data["task"], data["seat"]), ("same", task, seat))
            self.assertEqual((prompt, schema), trpg.contract(task, 2))
            self.assertFalse({"gm", "seats", "hero", "seed", "goals", "pending"} & data.keys())
            sent = str((prompt, data, schema))
            self.assertNotIn("private seat profile", sent)
            self.assertNotIn("private host profile", sent)
            self.assertEqual(TRUTH in sent, task in ("judge", "ending"))
            for i in (1, 2):
                self.assertEqual(goal(i) in sent, task in ("act", "judge") and i == seat)
            if task == "character":
                self.assertEqual(len(data["cards"]), seat-1)
                styles[seat] = data["style"]
            if task == "act":
                self.assertEqual(data["style"], styles[seat])
                self.assertEqual(data["card"], c["cards"][seat-1])
                self.assertFalse(data["achieved"])
            if task == "judge":
                self.assertEqual(data["text"], f"我检查第{seat}盏灯。")
                self.assertNotIn("style", data)
            if task == "ending":
                self.assertIs(data["won"], True)
        self.assertNotEqual(styles[1], styles[2])

    def test_hidden_changes_do_not_affect_other_seat_or_public_view(self):
        c = self.ready(seats=["same", "same"])
        changed = deepcopy(c)
        changed["truth"] = "另一种不可见真相"
        changed["goals"][1] = "另一件不可见任务"
        changed["achieved"][1] = True
        self.assertEqual(trpg.request(c), trpg.request(changed))
        self.assertEqual(trpg.view(c), trpg.view(changed))
        hidden = trpg.view(c)
        self.assertFalse(hidden["revealed"])
        self.assertEqual((hidden["truth"], hidden["missions"]), ("", []))
        full = trpg.view(c, reveal=True)
        self.assertEqual(full["truth"], TRUTH)
        self.assertEqual([m["goal"] for m in full["missions"]], [goal(1), goal(2)])
        self.assertNotEqual(full, trpg.view(changed, reveal=True))
        # Earlier callers cannot mutate the campaign, or see a later turn through a shared list.
        _, payload = trpg.request(c)
        before = deepcopy(c)
        for copy in (payload, full):
            copy["cards"][0]["name"] = "被篡改"
            copy["history"].clear()
        full["seats"].clear()
        self.assertEqual(c, before)
        self.step(c, dict(text="我转动开关。"))
        self.assertEqual(len(hidden["history"]), 1)

    def test_custom_hero_is_reserved_and_no_model_acts_as_the_local_player(self):
        c = trpg.create(settings(seats=["same", None], hero=HERO), TEAM)
        self.step(c, HERO)
        self.assertNotEqual(c["cards"][0]["name"], HERO["name"])
        self.assertNotIn(HERO["name"], str(self.invoke.call_args.args[3]))
        self.step(c, None)
        self.assertEqual(c["cards"][1], dict(HERO, seat=2))
        self.assertEqual(self.invoke.call_count, 1)
        self.step(c, opening(2))
        self.step(c, dict(text="我为同伴照亮台阶。"))
        self.step(c, judgment(skill="免检", achieves=False))
        self.assertEqual(trpg.stage(c), ("human", 2))
        self.invoke.reset_mock()
        with self.assertRaises(ValueError):
            trpg.advance(c, TEAM, self.cancel)
        for reveal in (False, True):
            view = trpg.view(c, reveal=reveal)
            self.assertEqual((view["owner"], view["revealed"], view["truth"]), (2, False, ""))
            self.assertEqual(view["missions"], [dict(seat=2, goal=goal(2), achieved=False)])
            self.assertNotIn(goal(1), str(view))
        before = deepcopy(c)
        for text in (None, " ", "字"*501, "\ud800", goal(1), goal(2), TRUTH):
            with self.subTest(text=text), self.assertRaises(ValueError):
                trpg.propose(c, text)
            self.assertEqual(c, before)
        trpg.propose(c, "  我架好梯子。  ")
        self.assertEqual(trpg.stage(c), ("judge", 2))
        self.assertEqual(c["pending"], "我架好梯子。")
        with self.assertRaises(ValueError):
            trpg.propose(c, "再行动一次。")
        self.invoke.assert_not_called()
        with patch("trpg.secrets.randbelow", return_value=19):
            self.step(c, judgment())
        self.assertEqual(self.invoke.call_args.args[1], "host")
        self.assertEqual(self.invoke.call_args.args[3]["text"], "我架好梯子。")
        self.assertTrue(trpg.view(c)["missions"][0]["achieved"])
        self.step(c, dict(scene="船队靠岸。"))
        self.assertTrue(trpg.view(c)["revealed"])
        self.assertEqual(len(trpg.view(c)["missions"]), 2)

    def test_automatic_human_card_and_repeated_name_collisions(self):
        c = trpg.create(settings(seats=[None, "same", "same"]), TEAM)
        for name in ("江杉·3", "江杉", "江杉"):
            self.step(c, dict(HERO, name=name))
        self.assertEqual([call.args[1] for call in self.invoke.call_args_list], ["host", "same", "same"])
        names = [card["name"] for card in c["cards"]]
        self.assertEqual(len(set(names)), 3)
        self.assertTrue(all(len(name) <= 12 for name in names))

    def test_hidden_text_in_any_public_branch_is_rejected_before_rolling(self):
        c = trpg.create(settings(seats=["same", "same"]), TEAM)
        for name in ("江杉", "宋圆"):
            self.step(c, dict(HERO, name=name))
        start = dict(opening(2), goal_1="带走铜牌", truth="灯芯被换")
        for bad in (dict(start, goal_2=start["goal_1"]), dict(start, scene="灯芯被换，没人知道。"),
                    dict(start, scene="你需要带走铜牌。"), dict(start, scene=goal(2))):
            # advance operates on a private draft. Only accepted replies are committed.
            with self.subTest(reply=bad), self.assertRaises(ValueError):
                self.step(deepcopy(c), bad)
        self.step(c, start)
        with self.assertRaises(ValueError):
            trpg.propose(c, "我想替模型行动。")
        for secret in ("带走铜牌", "灯芯被换", goal(2)):
            with self.subTest(secret=secret), self.assertRaises(ValueError):
                self.step(c, dict(text=f"我知道了，{secret}。"))
        self.step(c, dict(text="我检查灯芯上的刻字。"))
        before = deepcopy(c)
        with patch("trpg.secrets.randbelow") as dice:
            for field in ("reason", "success", "failure"):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    self.step(c, judgment(**{field: "他们知道灯芯被换。"}))
            dice.assert_not_called()
        self.assertEqual(c, before)

    def test_die_skill_and_difficulty_boundaries(self):
        for difficulty, dc in (("简单", 9), ("标准", 12), ("困难", 15)):
            for skill, bonus in (("技艺", 4), ("洞察", 1)):
                for die in (1, dc-bonus-1, dc-bonus, 20):
                    with self.subTest(difficulty=difficulty, skill=skill, die=die):
                        with patch("trpg.secrets.randbelow", return_value=die-1) as dice:
                            result = trpg.check(HERO, judgment(skill=skill, difficulty=difficulty))
                        dice.assert_called_once_with(20)
                        self.assertEqual(result, dict(die=die, bonus=bonus, total=die+bonus, target=dc,
                                                      skill=skill, difficulty=difficulty, passed=die+bonus >= dc))
        # Extreme thresholds distinguish natural 1/20 from the ordinary total >= DC rule.
        with patch.dict(trpg.DC, {"简单": 5, "困难": 25}), patch("trpg.secrets.randbelow", side_effect=[0, 19]):
            self.assertFalse(trpg.check(HERO, judgment(difficulty="简单"))["passed"])
            self.assertTrue(trpg.check(HERO, judgment(difficulty="困难"))["passed"])
        with patch("trpg.secrets.randbelow") as dice:
            self.assertIsNone(trpg.check(HERO, judgment(skill="免检")))
            dice.assert_not_called()

    def test_one_consequence_per_turn_and_private_success_is_sticky(self):
        c = self.ready(seats=["same", "same"], rounds=2)
        cases = [
            (judgment(), 20, (1, 0), [True, False]),
            (judgment(), 1, (1, 1), [True, False]),
            (judgment(skill="免检", achieves=False), None, (1, 1), [True, False]),
            (judgment(achieves=False), 20, (2, 1), [True, False]),
        ]
        for i, (reply, die, score, achievements) in enumerate(cases):
            seat = i % 2 + 1
            self.assertEqual(trpg.stage(c), ("act", seat))
            self.step(c, dict(text=f"我检查第{i+1}处断口。"))
            self.assertEqual(trpg.stage(c), ("judge", seat))
            self.assertEqual(c["turn"], i)
            self.assertEqual(self.invoke.call_args.args[1], "same")
            self.assertEqual(self.invoke.call_args.args[3]["achieved"], i == 2)
            with patch("trpg.secrets.randbelow", return_value=(die or 1)-1) as dice:
                self.step(c, reply)
                self.assertEqual(dice.call_count, int(die is not None))
            self.assertEqual((c["turn"], c["pending"]), (i+1, ""))
            self.assertEqual((c["progress"], c["peril"]), score)
            self.assertEqual(c["achieved"], achievements)
            action, outcome = c["history"][-2:]
            self.assertEqual((action["kind"], outcome["kind"]), ("act", "outcome"))
            self.assertEqual((action["round"], outcome["round"]), (i//2+1, i//2+1))
            self.assertEqual((action["seat"], outcome["seat"]), (seat, seat))
            self.assertEqual(outcome["text"], reply["failure" if die == 1 else "success"])
            self.assertEqual(outcome["reason"], reply["reason"])
            self.assertNotIn("success", outcome)
            self.assertNotIn("failure", outcome)
            if die is None:
                self.assertIsNone(outcome["roll"])
            else:
                self.assertEqual(outcome["roll"]["die"], die)
                self.assertEqual(outcome["roll"]["passed"], die == 20)
        self.assertEqual(trpg.stage(c), ("ending", 0))
        self.assertIsNone(c["won"])
        self.assertTrue(trpg.request(c)[1]["won"])

    def test_odd_turn_victory_threshold_both_endings_and_no_forged_result(self):
        for successes in (1, 2):
            with self.subTest(successes=successes):
                c = self.ready(rounds=3)
                self.assertEqual(trpg.turn_info(c)["target"], 2)
                for i in range(3):
                    self.step(c, dict(text="我尝试接通电路。"))
                    with patch("trpg.secrets.randbelow", return_value=19 if i < successes else 0):
                        self.step(c, judgment())
                won = successes == 2
                self.assertEqual(trpg.stage(c), ("ending", 0))
                self.assertFalse(trpg.view(c)["revealed"])
                self.assertIs(trpg.request(c)[1]["won"], won)
                with self.assertRaises(ValueError):
                    self.step(c, dict(scene="颠倒结局", won=not won))
                self.assertIsNone(c["won"])
                self.step(c, dict(scene="灯塔的秘密揭晓了。" + TRUTH))
                view = trpg.view(c)
                self.assertEqual(trpg.stage(c), ("ended", 0))
                self.assertIs(view["won"], won)
                self.assertTrue(view["revealed"])
                self.assertEqual(view["truth"], TRUTH)
                self.assertEqual(view["history"][-1]["kind"], "ending")
                self.assertEqual(view["history"][-1]["round"], 3)
                self.assertEqual(len(view["missions"]), 1)
                self.invoke.reset_mock()
                with self.assertRaises(ValueError):
                    trpg.advance(c, TEAM, self.cancel)
                with self.assertRaises(ValueError):
                    trpg.propose(c, "再修一次。")
                self.invoke.assert_not_called()

    def test_maximum_campaign_keeps_full_history_and_limits_model_context(self):
        c = self.ready(seats=["same"]*6, rounds=10)
        with patch("trpg.secrets.randbelow", return_value=19):
            for index in range(60):
                self.assertEqual(trpg.stage(c), ("act", index%6+1))
                self.assertEqual(trpg.turn_info(c)["round"], index//6+1)
                self.step(c, dict(text=f"我走向第{index+1}座栈桥。"))
                if index == 4:
                    self.assertEqual(len(c["history"]), 10)
                    self.assertNotIn("earlier", trpg.request(c)[1])
                self.step(c, judgment(success=f"第{index+1}座栈桥。" + "潮"*80))
                if index == 5:
                    before = trpg.request(c)
                    c = json.loads(json.dumps(c))
                    self.assertEqual(trpg.request(c), before)
                    self.assertNotIn(TRUTH, str(before))
        self.assertEqual((c["turn"], c["progress"], len(c["history"])), (60, 60, 121))
        actor, payload = trpg.request(c)
        self.assertEqual((actor, payload["task"], payload["target"]), ("host", "ending", 30))
        self.assertEqual(payload["history"], c["history"][-10:])
        self.assertEqual(payload["earlier"], [c["history"][0]["text"]] +
                         [f"第{i}座栈桥。".ljust(64, "潮") for i in range(1, 56)])
        self.assertFalse(any("我走向" in text for text in payload["earlier"]))
        self.step(c, dict(scene="最后一艘船驶进港湾。"))
        self.assertEqual(len(trpg.view(c)["history"]), 122)
        self.assertEqual(self.invoke.call_count, 6 + 1 + 2*60 + 1)

    def test_demo_reaches_an_ending_with_no_team_or_model(self):
        story = trpg.STORIES[0]
        c = trpg.create(settings(mode="demo", gm="demo", seats=["demo", None],
                                 story=story["id"], hero=HERO), {})
        tasks = []
        with patch("trpg.secrets.randbelow", return_value=19):
            for _ in range(9):
                task, _ = trpg.stage(c)
                if task == "ended":
                    break
                tasks.append(task)
                if task == "human":
                    trpg.propose(c, "我用工具仔细修理门锁。")
                else:
                    self.assertEqual(trpg.request(c)[1]["seed"], c["seed"])
                    self.assertEqual(trpg.advance(c, {}, self.cancel), task)
        self.invoke.assert_not_called()
        self.assertEqual(tasks, ["character", "character", "opening", "act", "judge", "human", "judge", "ending"])
        self.assertEqual(trpg.stage(c), ("ended", 0))
        self.assertEqual(c["cards"][1], dict(HERO, seat=2))
        self.assertTrue(c["won"])

    def test_all_builtin_adventures_run_through_public_text_checks_and_local_dice(self):
        # Run the real offline writers through the domain validator, including both
        # possible consequences per action and late turns with compressed history.
        for story in trpg.STORIES:
            with self.subTest(story=story["id"]), patch("trpg.secrets.randbits", return_value=0):
                c = trpg.create(settings(mode="demo", gm="demo", seats=["demo"]*6,
                                         rounds=10, story=story["id"]), {})
                with patch("trpg.secrets.randbelow", side_effect=[0, 19]*30) as dice:
                    for _ in range(6 + 1 + 2*60):
                        trpg.advance(c, {}, self.cancel)
                    self.assertEqual(dice.call_count, 60)
                self.assertEqual(trpg.stage(c), ("ending", 0))
                self.assertEqual((c["progress"], c["peril"]), (30, 30))
                self.assertEqual(c["achieved"], [False, True]*3)
                visible = str(trpg.view(c))
                for secret in [c["truth"], *c["goals"]]:
                    self.assertNotIn(secret, visible)
                self.assertEqual(trpg.advance(c, {}, self.cancel), "ending")
                self.assertTrue(c["won"])
                self.assertEqual(trpg.view(c)["truth"], c["truth"])
        self.invoke.assert_not_called()
