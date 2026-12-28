"""Exercise real request construction, strict stage handling and temporary SQLite saves."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import test_openai_model as wire
import trpg
import trpg_lore as lore
from trpg_service import Campaigns
from trpg_store import decode

TEAM = {"shared": dict(wire.PROFILE, model="offline-fixture")}
BASE = dict(mode="ai", story="flood", gm="shared", seats=["shared", "shared"],
            title="测试旱桥", rounds=1, reference=True)
CARD = dict(name="甲", job="向导", trait="热心但路盲", bond="在旱桥长大", skill="技艺")
TRUTH = "地底新挖了一条引水暗沟"
OPEN = dict(scene="一尾蠃鱼从旧陶窑飞过。", truth=TRUTH,
            goal_1="把小舟的旧名抄上木板", goal_2="帮石匠找回祖传的古钱")
JUDGE = dict(skill="技艺", difficulty="简单", reason="窑边太滑",
             success="大家听见了水响。", failure="一片陶碰碎了。", achieves=False)


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def archived_v2():
    """Construct the pre-dynamic v2 format independently of the current creation defaults."""
    options = trpg.setup(BASE, TEAM)
    return dict(options, version=2, sentence_from=0, **trpg.classic_pin(options),
                seed=11, turn=0, progress=0, peril=0, cards=[], truth="", goals=[],
                achieved=[], pending="", history=[], won=None)


class ModelBoundary(wire.LoopbackCase):
    """Check strict and prompt-based structured responses against a loopback server."""

    def test_shared_adapter_changes_seat_without_reusing_private_data(self):
        for mode in ("json_schema", "prompt"):
            with self.subTest(mode=mode):
                self.configure(structured_mode=mode, stream=False)
                self.play()

    def play(self):
        team = {"shared": dict(wire.PROFILE, personality="不会进入跑团的资料")}
        c = trpg.create(BASE, team)
        replies = [dict(CARD, name="春"), dict(CARD, name="秋"), OPEN,
                   dict(text="我走到桥脚观察白沫。"), JUDGE,
                   dict(text="我去问麻珠借绳。"), JUDGE, dict(scene="桥下的梨摊搬上了岸。")]
        start = len(self.requests)
        answers = iter(replies)
        self.reply = lambda body: wire.response(encode(next(answers)))
        for _ in replies:
            trpg.advance(c, team, Event())
        calls = self.requests[start:]
        self.assertEqual(len(calls), len(replies))
        sent = [json.loads(body["messages"][-1]["content"]) for _, body in calls]
        self.assertEqual([p["task"] for p in sent],
                         ["character", "character", "opening", "act", "judge", "act", "judge", "ending"])
        seed = sent[2]["narrator"]
        self.assertIn("图志备查", seed["reference"])
        self.assertIn("check", sent[4]["narrator"])
        self.assertIn("ending", sent[-1]["narrator"])
        self.assertNotIn("不会进入跑团的资料", encode(sent))
        for i in (0, 1, 3, 5):
            p = sent[i]
            self.assertIn("worldbook", p)
            self.assertNotIn("narrator", p)
            for value in (TRUTH, seed["truth"], "图志备查", "opening_example_six_seats"):
                self.assertNotIn(value, encode(p))
            for seat in (1, 2):
                goal = OPEN[f"goal_{seat}"]
                if p["task"] == "act" and seat == p["seat"]:
                    self.assertEqual(p["goal"], goal)
                else:
                    self.assertNotIn(goal, encode(p))
        self.assertNotIn("图志备查", encode(c))
        self.assertNotIn(seed["truth"], encode(c))
        self.assertNotIn("narrator", encode(c))


class ViewIsolation(unittest.TestCase):
    def setUp(self):
        mock = patch("trpg_model.invoke", autospec=True)
        self.invoke = mock.start()
        self.addCleanup(mock.stop)
        self.c = trpg.create(BASE, TEAM)

    def step(self, reply):
        self.invoke.return_value = reply
        trpg.advance(self.c, TEAM, Event())
        return self.invoke.call_args.args[3]

    def ready(self):
        for name in ["春", "秋"]:
            p = self.step(dict(CARD, name=name))
            self.assertIn("worldbook", p)
            self.assertNotIn("narrator", p)
        return self.step(OPEN)

    def test_same_model_three_roles_and_protected_reveal(self):
        self.c = trpg.create(dict(BASE, seats=[None, "shared"]), TEAM)
        p = self.ready()
        self.assertIn("reference", p["narrator"])
        self.assertIn("truth", p["narrator"])
        fixed = p["narrator"]["truth"]
        for reveal in [True, False]:
            view = trpg.view(self.c, reveal=reveal)
            self.assertEqual(view["missions"], [dict(seat=1, goal=OPEN["goal_1"], achieved=False)])
            self.assertFalse(view["revealed"])
            for secret in (OPEN["goal_2"], TRUTH, fixed, "图志备查", "narrator"):
                self.assertNotIn(secret, encode(view))
        trpg.propose(self.c, "我把陶管拿起来辨听水响，叫一声蠃鱼。")
        judge = self.step(JUDGE)
        self.assertIn("check", judge["narrator"])
        self.assertEqual(judge["truth"], TRUTH)
        self.assertNotIn(OPEN["goal_2"], encode(judge))
        actor = self.step(dict(text="我去绳铺找麻珠。"))
        self.assertEqual(actor["goal"], OPEN["goal_2"])
        for secret in (OPEN["goal_1"], fixed, TRUTH, "图志备查", "narrator"):
            self.assertNotIn(secret, encode(actor))
        self.step(JUDGE)
        ending = self.step(dict(scene="清晨，人们回到山下。"))
        self.assertIn("ending", ending["narrator"])
        self.assertEqual(trpg.view(self.c)["truth"], TRUTH)
        self.assertNotIn("图志备查", encode(trpg.view(self.c)))
        self.assertNotIn("图志备查", encode(self.c))
        self.assertNotIn("worldbook", encode(self.c["history"]))

    def test_no_visibility_by_profile_or_by_caller_provided_objects(self):
        self.c = trpg.create(dict(BASE, narrator={"reference":"外带私密"},
                                 worldbook=[dict(text="伪造书条目")], truth="外带私密"), TEAM)
        self.ready()
        ordinary = trpg.view(self.c)
        self.assertFalse(ordinary["truth"] or ordinary["missions"])
        self.assertIn("worldbook", ordinary)
        self.assertTrue(trpg.view(self.c, True)["truth"])
        self.assertNotIn("图志备查", encode(trpg.view(self.c, True)))
        player = trpg.request(self.c)[1]
        for s in ["外带私密", "伪造书条目", "图志备查", OPEN["goal_2"], TRUTH]:
            self.assertNotIn(s, encode(player))
        ordinary["worldbook"][0]["text"] = "changed"
        self.assertNotIn("changed", encode(trpg.view(self.c)))

    def test_echo_to_visible_result_is_rejected_before_mutation(self):
        for name in ["春", "秋"]:
            self.step(dict(CARD, name=name))
        seed = trpg.request(self.c)[1]["narrator"]
        for bad in (dict(OPEN, scene=seed["truth"]), dict(OPEN, scene=seed["reference"]),
                    dict(OPEN, goal_1=seed["truth"]), dict(OPEN, truth=seed["reference"]),
                    dict(OPEN, goal_1="蠃鱼")):
            original = deepcopy(self.c)
            with self.assertRaises(ValueError):
                self.step(bad)
            self.assertEqual(original, self.c)
        self.step(OPEN)
        self.step(dict(text="我问起蠃鱼。"))
        ref = trpg.request(self.c)[1]["narrator"]["reference"]
        body = ref.split("〕")[-1]
        for bad in [dict(JUDGE, success=ref), dict(JUDGE, failure=ref),
                    dict(JUDGE, reason=body[:12], success=body[12:], skill="免检"),
                    dict(JUDGE, reason=TRUTH[:6], failure=TRUTH[6:]),
                    dict(JUDGE, reason=ref.split("〕")[-1]), dict(JUDGE, success=seed["truth"])]:
            original = deepcopy(self.c)
            with self.assertRaises(ValueError):
                self.step(bad)
            self.assertEqual(original, self.c)
        self.step(JUDGE)
        self.step(dict(text="我再问起蠃鱼。"))
        self.step(JUDGE)
        with self.assertRaises(ValueError):
            self.step(dict(scene=ref))
        self.assertEqual(trpg.stage(self.c)[0], "ending")

    def test_train_rejects_one_private_sentence_but_accepts_the_public_clue(self):
        c = trpg.create(dict(BASE, story="train", mode="demo", gm="demo",
                             seats=[None], reference=False), {})
        for _ in range(2):
            trpg.advance(c, {}, Event())
        self.assertIn("两短一长是候车人的求援灯语。", c["truth"])
        before = deepcopy(c)
        with self.assertRaises(ValueError):
            trpg.propose(c, "我知道两短一长是候车人的，求援灯语！")
        self.assertEqual(c, before)
        trpg.propose(c, "灯闪了两短一长，我想再看看。")
        self.assertEqual(trpg.stage(c)[0], "judge")
        self.invoke.assert_not_called()

    def test_opening_protects_single_sentences_in_seeds_truth_and_other_goals(self):
        for name in ["春", "秋"]:
            self.step(dict(CARD, name=name))
        first = "铜印藏在北门外第三棵古树下"
        last = "旧货船上的灯号是假的"
        goal_sentence = "把信送到县尉府的东门"
        secret = dict(OPEN, truth=first + "！" + last, goal_2="保住当票。最后再" + goal_sentence)
        seed = trpg.request(self.c)[1]["narrator"]["truth"].split("。")[0]
        before = deepcopy(self.c)
        for bad in (dict(secret, scene=first), dict(secret, scene=last), dict(secret, scene=seed),
                    dict(secret, goal_1=seed), dict(secret, goal_1=last),
                    dict(secret, goal_1="我知道最后再" + goal_sentence)):
            with self.subTest(field=next(k for k in bad if bad[k] != secret[k])):
                self.c = deepcopy(before)
                with self.assertRaises(ValueError):
                    self.step(bad)
                self.assertEqual(self.c, before)

    def test_actor_and_both_judgement_branches_reject_individual_secrets(self):
        self.ready()
        self.c["truth"] = "保住旧城。石桥底下有一扇暗门；渡口那只船是冒名顶替的。"
        self.c["goals"][1] = "先去查问。把旧图交给西市的张掌柜。"
        with self.assertRaises(ValueError):
            self.step(dict(text="我打算把旧图交给西市的张掌柜。"))
        self.step(dict(text="我去石桥底下查找线索。"))
        original = deepcopy(self.c)
        with patch("trpg.check", side_effect=AssertionError("no roll on invalid replies")):
            for bad in (dict(JUDGE, reason="石桥底下有一扇暗门"),
                        dict(JUDGE, reason="渡口那只船", success="是冒名顶替的！"),
                        dict(JUDGE, failure="把旧图交给西市的张掌柜")):
                with self.assertRaises(ValueError):
                    self.step(bad)
                self.assertEqual(self.c, original)

    def test_new_rules_do_not_hide_short_words_or_previously_public_facts(self):
        for name in ["春", "秋"]:
            self.step(dict(CARD, name=name))
        known = "濛水从邽山流下"
        clue = "绳铺掌柜麻珠靠收摊的脚夫养家"
        self.step(dict(OPEN, truth=f"蠃鱼。{known}。{clue}。山塘有一条暗渠。"))
        self.step(dict(text=f"蠃鱼。我记得{clue}。"))
        self.step(JUDGE)
        self.assertEqual(decode(encode(self.c))["turn"], 1)

    def test_archived_book_adventure_keeps_old_lines_but_not_new_disclosures(self):
        self.c = archived_v2()
        self.ready()
        protected = "真正的守桥人藏在桥下的木箱里"
        self.c["truth"] = "印章是假的。" + protected + "。"
        self.step(dict(text="我去绳铺。"))
        self.step(JUDGE)
        self.c["history"][0]["text"] = protected
        self.c["history"][2]["text"] = protected
        with self.assertRaises(ValueError):
            decode(encode(self.c))
        # Previously written v2 saves and checkpoints have no marker for this rule.
        self.c.pop("sentence_from")
        self.c = decode(encode(self.c))
        self.assertEqual(self.c["sentence_from"], 3)
        self.assertNotIn("sentence_from", trpg.view(self.c))
        self.assertNotIn("sentence_from", trpg.request(self.c)[1])
        for invalid in (-1, 4, True, "1"):
            with self.assertRaises(ValueError):
                decode(encode(dict(self.c, sentence_from=invalid)))
        with self.assertRaises(ValueError):
            self.step(dict(text=protected))
        self.step(dict(text="我去桥头查查箱子。"))
        self.step(JUDGE)
        self.c = decode(encode(self.c))
        self.assertEqual(self.c["history"][2]["text"], protected)
        damaged = deepcopy(self.c)
        damaged["history"][4]["text"] = protected
        with self.assertRaises(ValueError):
            decode(encode(damaged))
        self.step(dict(scene="结局揭晓。" + protected))
        self.assertTrue(trpg.view(decode(encode(self.c)))["revealed"])

    def test_new_seven_character_fact_not_any_seven_character_excerpt(self):
        self.ready()
        self.c["truth"] = "地面没有水。蠃鱼顺水找出口。旧账第３.５行另有原文。"
        with self.assertRaises(ValueError):
            self.step(dict(text="蠃鱼顺水，找出口！"))
        self.step(dict(text="地面没有水。看看旧账第3.5行。"))

    def test_decode_v1_and_reject_foreign_ids(self):
        old = trpg.create(dict(BASE, story="train", reference=False), TEAM)
        self.assertEqual(old["version"], 1)
        old.pop("books", None)
        old.pop("reference", None)
        self.assertRaises(ValueError, decode, encode(dict(old, version=2)))
        restored = decode(encode(old))
        self.assertEqual(restored["books"], [])
        self.assertIs(restored["reference"], False)
        self.assertNotIn("worldbook", trpg.request(restored)[1])
        for malformed in (dict(books=["private"]), dict(books=None), dict(reference=1),
                          dict(books=["shan", "shan"]), dict(books=["../private/flood"])):
            with self.assertRaises(ValueError):
                decode(encode({**self.c, **malformed}))

    def test_legacy_recorded_action_is_preserved_across_more_saves(self):
        self.c = trpg.create(dict(BASE, story="train", reference=False), TEAM)
        for name in ["夏", "冬"]:
            self.step(dict(CARD, name=name))
        self.step(dict(OPEN, goal_1="修好旧提灯。"))
        self.c.pop("books", None)
        self.c.pop("reference", None)
        self.c["pending"] = "我修好旧提灯！"
        self.c["history"].append(dict(kind="act", round=1, seat=1, text=self.c["pending"]))
        self.c = decode(encode(self.c))
        self.step(JUDGE)
        self.assertEqual(decode(encode(self.c))["history"][1]["text"], "我修好旧提灯！")

    def test_original_opening_can_be_read_again_without_relaxing_new_disclosures(self):
        self.c = trpg.create(dict(BASE, story="train", reference=False), TEAM)
        for name in ["甲", "乙"]:
            self.step(dict(CARD, name=name))
        opening = dict(OPEN, scene="请修好旧提灯！", goal_1="修好旧提灯。")
        with self.assertRaises(ValueError):
            self.step(opening)
        self.step(dict(opening, scene="车厢门开了。"))
        self.c["history"][0]["text"] = opening["scene"]
        self.c.pop("books", None)
        self.c.pop("reference", None)
        for _ in range(2):
            self.c = decode(encode(self.c))
            self.assertEqual(self.c["history"][0]["text"], opening["scene"])
        with self.assertRaises(ValueError):
            decode(encode(dict(self.c, books=["shan"])))

    def test_book_enabled_saves_require_a_book_aware_reader(self):
        self.c = archived_v2()
        self.assertEqual(self.c["version"], 2)
        self.assertEqual(decode(encode(dict(self.c, version=1)))["version"], 2)
        self.assertRaises(ValueError, decode, encode(dict(self.c, version=99)))

    def test_fork_suffix_never_makes_a_valid_snapshot_unreadable(self):
        self.c["title"] = "失去的记忆"
        for name in ["春", "秋"]:
            self.step(dict(CARD, name=name))
        self.step(dict(OPEN, goal_1="记忆恢复", goal_2="记忆分支"))
        with TemporaryDirectory() as tmp:
            service = Campaigns(Path(tmp)/"demo.db", lambda: TEAM)
            self.addCleanup(service.shutdown)
            key = service.archive.create(self.c)
            service.change(dict(id=key, rev=1, action="mark", label="暂停"))
            for action in ("fork", "recover"):
                if action == "recover":
                    with service.archive.open(key, write=True) as db:
                        db.execute("UPDATE current SET body='{}'")
                result = service.change(dict(id=key, rev=1, action=action, checkpoint=1))
                self.assertNotEqual(result["id"], key)
                copied = service.state(result["id"])["game"]
                self.assertEqual(copied["title"], self.c["title"])
                self.assertEqual(copied["history"], self.c["history"])

    def test_nested_secrets_hidden_with_punctuation_on_opening_and_restore(self):
        for name in ["春", "秋"]:
            self.step(dict(CARD, name=name))
        for mixed in ("暗中帮石匠找回，祖传的古钱", "查清地底新挖了，一条引水暗沟"):
            with self.assertRaises(ValueError):
                self.step(dict(OPEN, goal_1=mixed))
        self.step(OPEN)
        self.c["goals"][0] = "暗中帮石匠找回，祖传的古钱"
        with self.assertRaises(ValueError):
            decode(encode(self.c))

    def test_new_save_rejects_a_secret_split_between_reason_and_result(self):
        self.ready()
        self.step(dict(text="我去桥脚看看。"))
        self.step(JUDGE)
        outcome = self.c["history"][-1]
        outcome.update(reason=TRUTH[:6], text=TRUTH[6:])
        with self.assertRaises(ValueError):
            decode(encode(self.c))

    def test_real_checkpoint_round_trip(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "example.db"
            service = Campaigns(path, lambda: TEAM)
            try:
                index = service.state()
                self.assertEqual(len(index["stories"]), 11)
                self.assertEqual(len(index["worldbooks"]), 10)
                key = service.change(dict(BASE, action="create", books=["xuan"]))["id"]
                service.change(dict(action="mark", id=key, rev=1, label="试验"))
                state = service.state(key)
                args = dict(action="fork", id=key, rev=state["rev"], checkpoint=state["checkpoints"][0]["id"])
                child = service.change(args)["id"]
                with service.archive.open(child) as db:
                    _, _, campaign = service.archive.read(db)
                self.assertEqual(campaign["books"], ["xuan"])
                self.assertTrue(campaign["reference"])
                self.assertEqual(service.state(child)["game"]["books"], ["蠃鱼过旱桥", "玄精道修行常识"])
                self.assertNotIn("图志备查", encode(service.state(child)))
                self.assertNotIn("worldbook", encode(service.state()["archives"]))
            finally:
                service.shutdown()

    def test_demo_respects_alias_and_hides_missions_in_normalized_text(self):
        c = trpg.create(dict(BASE, mode="demo", gm="demo", seats=[None], reference=False), {})
        c["seed"] = 0
        for _ in range(2):
            trpg.advance(c, {}, Event())
        with self.assertRaises(ValueError):
            trpg.propose(c, " ".join(c["goals"][0]))
        trpg.propose(c, "我拿起一段陶管仔细听。")
        with patch("trpg.secrets.randbelow", return_value=19):
            trpg.advance(c, {}, Event())
        self.assertIn("管口", c["history"][-1]["text"])
        self.invoke.assert_not_called()
