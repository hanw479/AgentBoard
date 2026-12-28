"""Contracts for the model-free adventures. No table, network or profile required."""
from copy import deepcopy
import unittest

from trpg_stories import STORIES, offline


SKILLS = {"洞察", "交涉", "身手", "技艺"}


def game(story, count=1, rounds=3, seed=0):
    return dict(story=story["id"], title=story["title"], premise=story["premise"],
                seed=seed, count=count, round=1, rounds=rounds, cards=[], history=[],
                progress=0, peril=0)


class OfflineStoriesTest(unittest.TestCase):
    def check_fields(self, result, **limits):
        self.assertEqual(set(result), set(limits))
        for key, limit in limits.items():
            if limit is bool:
                self.assertIs(type(result[key]), bool)
            else:
                self.assertIsInstance(result[key], str)
                self.assertTrue(0 < len(result[key].strip()) <= limit, (key, result[key]))

    def test_public_catalog(self):
        self.assertIsInstance(STORIES, list)
        self.assertEqual([s["id"] for s in STORIES], [
            "train", "tide", "orbit", "flood", "dream", "bargain", "quapilon",
            "landing", "dunmoor", "night", "laurel",
        ])
        self.assertEqual(STORIES[0]["title"], "雾灯列车")
        self.assertEqual(len({s["id"] for s in STORIES}), len(STORIES))
        for story in STORIES:
            self.check_fields(story, id=24, title=14, theme=10, premise=160)
            self.assertRegex(story["id"], "^[a-z]+$")

    def test_full_games(self):
        for story in STORIES:
            for n in range(1, 7):
                for rounds in (1, 3, 10):
                    with self.subTest(story=story["id"], count=n, rounds=rounds):
                        self.play(game(story, n, rounds, seed=31 * n + rounds))

    def play(self, p):
        for seat in range(1, p["count"]+1):
            card = offline(dict(p, task="character", seat=seat))
            self.check_fields(card, name=12, job=18, trait=60, bond=60, skill=2)
            self.assertIn(card["skill"], SKILLS)
            p["cards"].append(dict(card, seat=seat))
        self.assertEqual(len({c["name"] for c in p["cards"]}), p["count"])
        start = offline(dict(p, task="opening"))
        goals = {f"goal_{c['seat']}": 90 for c in p["cards"]}
        self.check_fields(start, scene=320, truth=240, **goals)
        self.assertEqual(len({start[k] for k in goals}), p["count"])
        self.assertIn("离线演示", start["scene"])
        self.assertNotIn(start["truth"], start["scene"])
        p["history"].append(dict(text=start["scene"], kind="opening", seat=0))
        moves = set()
        for turn in range(1, p["rounds"]+1):
            p["round"] = turn
            for card in p["cards"]:
                seat = card["seat"]
                acting = dict(p, task="act", seat=seat, card=card, goal=start[f"goal_{seat}"])
                before = deepcopy(acting)
                action = offline(acting)
                self.assertEqual(before, acting)
                self.assertEqual(action, offline(acting))
                self.check_fields(action, text=240)
                self.assertNotIn(action["text"], moves)
                moves.add(action["text"])
                self.assertNotIn(start["truth"], action["text"])
                p["history"].append(dict(**action, kind="act", seat=seat))
                p["history"] = p["history"][-10:]
                result = offline(dict(acting, task="judge", history=p["history"],
                                      truth=start["truth"], **action))
                self.check_fields(result, skill=2, difficulty=2, reason=65, success=240,
                                  failure=240, achieves=bool)
                self.assertIn(result["skill"], SKILLS)
                self.assertIn(result["difficulty"], {"简单", "标准", "困难"})
                self.assertNotEqual(result["success"], result["failure"])
                if turn == 1:
                    self.assertTrue(result["achieves"])
                    self.assertEqual(card["skill"], result["skill"])
                passed = (turn + seat) % 2 == 0
                p["progress" if passed else "peril"] += 1
                p["history"].append(dict(text=result["success" if passed else "failure"],
                                         kind="outcome", seat=seat))
                p["history"] = p["history"][-10:]
        endings = [offline(dict(p, task="ending", truth=start["truth"], won=w))
                   for w in (True, False)]
        for ending in endings:
            self.check_fields(ending, scene=420)
        self.assertNotEqual(*endings)

    def test_free_text(self):
        p = game(STORIES[0])
        card = offline(dict(p, task="character", seat=1))
        p["cards"].append(card)
        start = offline(dict(p, task="opening"))
        judge = dict(p, task="judge", seat=1, card=card, goal=start["goal_1"], truth=start["truth"])
        cases = [
            ("我仔细观察车门上的痕迹。", "洞察", "标准"),
            ("我劝说列车长把钥匙借给我。", "交涉", "标准"),
            ("我冒险跳过两节车厢间的缺口。", "身手", "困难"),
            ("我借助工具修理车厢的门锁。", "技艺", "简单"),
            ("我原地等待。", "免检", "简单"),
            ("我点点头，然后去检查地板。", "洞察", "标准"),
        ]
        for line, skill, difficulty in cases:
            with self.subTest(line=line):
                result = offline(dict(judge, text=line))
                self.assertEqual(result["skill"], skill)
                self.assertEqual(result["difficulty"], difficulty)
                self.assertFalse(result["achieves"])
                self.assertNotIn(start["truth"], str(result))

    def test_a_previous_outcome_changes_the_following_move(self):
        p = game(STORIES[0])
        card = offline(dict(p, task="character", seat=1))
        p["cards"].append(card)
        start = offline(dict(p, task="opening"))
        actor = dict(p, task="act", seat=1, card=card, goal=start["goal_1"])
        result = offline(dict(actor, task="judge", truth=start["truth"], **offline(actor)))
        moves = [offline(dict(actor, round=2, history=[dict(kind="outcome", seat=1,
                                                          text=result[key])]))
                 for key in ("success", "failure")]
        self.assertNotEqual(*moves)

    def test_explicitly_unsupported(self):
        with self.assertRaises(ValueError):
            offline(dict(game(STORIES[0]), task="opening", story="custom"))
        with self.assertRaises(ValueError):
            offline(dict(game(STORIES[0]), task="unknown"))

    def test_personal_actions_need_intent_and_can_be_retried(self):
        p = game(STORIES[0], seed=3)
        card = offline(dict(p, task="character", seat=1))
        p["cards"].append(card)
        start = offline(dict(p, task="opening"))
        actor = dict(p, task="act", seat=1, card=card, goal=start["goal_1"], achieved=False)

        def decide(text, **extra):
            return offline({**actor, "text": text, "task": "judge", "truth": start["truth"], **extra})

        self.assertIn("旧提灯", actor["goal"])
        for line in ("我把旧提灯搁在桌上。", "我放弃修理旧提灯。", "我修理别的东西。"):
            self.assertFalse(decide(line)["achieves"])
        self.assertTrue(decide("我修好旧提灯。")["achieves"])
        self.assertFalse(decide("我修好旧提灯。", achieved=True)["achieves"])
        retry = offline(dict(actor, round=2))
        self.assertNotEqual(retry, offline(actor))
        self.assertTrue(decide(retry["text"], round=2)["achieves"])
        self.assertNotIn("旧提灯", offline(dict(actor, round=2, achieved=True))["text"])

    def test_local_character_gets_a_commission_and_can_name_a_destination(self):
        p = game(STORIES[0])
        card = dict(name="何舟", job="旅客", trait="热心", bond="想赶上明早的集市", skill="交涉")
        p["cards"].append(card)
        start = offline(dict(p, task="opening"))
        self.assertIn("委托", start["goal_1"])
        judge = dict(p, task="judge", seat=1, card=card, goal=start["goal_1"], truth=start["truth"])
        self.assertTrue(offline(dict(judge, text="我辨认燕尾记号的朝向。"))["achieves"])
        site = dict(judge, text="我观察观景厢。")
        first = offline(site)
        self.assertNotEqual(first["success"], offline(dict(judge, text="我观察行李车。"))["success"])
        self.assertNotEqual(first["success"], offline(dict(site, earlier=[first["success"]]))["success"])

    def test_seed_replay_is_independent_of_call_order(self):
        for story in STORIES:
            p = game(story, 6)
            seats = range(1, 7)
            cards = [offline(dict(p, task="character", seat=i)) for i in seats]
            reverse = [offline(dict(p, task="character", seat=i)) for i in reversed(seats)]
            self.assertEqual(cards, list(reversed(reverse)))
            self.assertNotEqual(cards[0], offline(dict(p, task="character", seat=1, seed=1)))

    def test_one_clear_object_per_action_and_explicit_negation(self):
        def decide(seed, text, index=0):
            p = game(STORIES[index], seed=seed)
            card = offline(dict(p, task="character", seat=1))
            p["cards"].append(card)
            start = offline(dict(p, task="opening"))
            return offline(dict(p, task="judge", seat=1, card=card, text=text, goal=start["goal_1"],
                                truth=start["truth"], achieved=False))

        for text in ("我把旧提灯放一边，去修车门。", "先放下旧提灯再修车门。", "暂时别修旧提灯。",
                     "我不再修理旧提灯。", "我拒绝维修旧提灯。"):
            with self.subTest(text=text):
                self.assertFalse(decide(3, text)["achieves"])
        self.assertTrue(decide(3, "我不修车门，先把旧提灯修好。")["achieves"])
        self.assertFalse(decide(2, "我暂时不拿蓝路旗，只观察车门。")["achieves"])
        self.assertTrue(decide(2, "我伸手拿回蓝路旗。")["achieves"])
        self.assertEqual(decide(0, "我在维修栈桥观察轨道。", 2)["skill"], "洞察")
        self.assertEqual(decide(0, "我先等一下。")["skill"], "免检")
        self.assertEqual(decide(0, "我等一下再检查车门。")["skill"], "洞察")

    def test_a_seat_does_not_get_stuck_in_the_same_location(self):
        from trpg_stories import _site, _TRAIN
        for count in range(1, 7):
            for seat in range(1, count+1):
                places = [_site(_TRAIN, dict(seed=0, round=r, seat=seat, count=count)).place
                          for r in range(1, 7)]
                self.assertTrue(all(a != b for a, b in zip(places, places[1:])), (count, seat, places))

    def test_explicit_preservation_and_worldbook_object_names(self):
        def scene(story, seed):
            p = game(next(s for s in STORIES if s["id"] == story), rounds=2, seed=seed)
            card = offline(dict(p, task="character", seat=1))
            p["cards"].append(card)
            opening = offline(dict(p, task="opening"))
            return dict(p, seat=1, card=card, goal=opening["goal_1"], achieved=False)

        def judged(story, seed, text):
            return offline(dict(scene(story, seed), task="judge", text=text))["achieves"]
        for phrase in ("请保留旁听频道。", "我请求调度员别关旁听频道。", "请不要关闭旁听频道。"):
            self.assertTrue(judged("orbit", 3, phrase), phrase)
        self.assertFalse(judged("orbit", 3, "我不想保留旁听频道。"))
        self.assertTrue(judged("night", 4, "我替没有路帖的旅人争取两张空床。"))
        self.assertTrue(judged("flood", 0, "我把水痕和刻线一起拓到纸上。"))
        self.assertTrue(judged("dunmoor", 2, "我把引航灯挂上旧渡口的灯钩。"))
        for story, verb in (("flood", "吹"), ("dunmoor", "灯")):
            p = dict(scene(story, 2), task="act", round=2)
            retry = offline(p)["text"]
            self.assertIn(verb, retry)
            self.assertNotIn("套住", retry)
            self.assertTrue(offline(dict(p, task="judge", text=retry))["achieves"])
