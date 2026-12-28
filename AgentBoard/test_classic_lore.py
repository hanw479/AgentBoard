"""Offline regression tests for classic dynamic lore. Only synthetic material is written."""
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from board import encode
import classic_lore as lore
from lore_context import ContextBudgetError
import test_openai_model as wire
from test_pf_campaign import wait
from test_trpg_lore_flow import BASE, TEAM, CARD, OPEN, JUDGE, archived_v2
import trpg
import trpg_lore
import trpg_model
from trpg_service import Campaigns
from trpg_store import decode


def create(**changes):
    return trpg.create(dict(BASE, **changes), TEAM)


def play(c, reply, team=TEAM):
    with patch("trpg_model.invoke", return_value=reply) as call:
        trpg.advance(c, team, Event())
        return call.call_args.args[3]


def ready(c):
    for i in range(len(c["seats"])):
        play(c, dict(CARD, name="学徒" + str(i)))
    return play(c, OPEN)


class DynamicTests(unittest.TestCase):
    def test_every_builtin_and_homonym_and_gm_index_without_the_legacy_scan(self):
        with patch.object(trpg_lore, "_rank", side_effect=AssertionError("legacy fallback")):
            total = 0
            for book in trpg_lore.catalog():
                key = book["id"]
                c = create(story="train", books=[key], reference=False)
                for row in trpg_lore._PUBLIC[key]["entries"]:
                    total += 1
                    for word in row["keywords"]:
                        found = lore.browse(c, word)
                        self.assertIn(row["text"], [e["text"] for e in found["worldbook"]])
            self.assertEqual(total, 94)
            for story, words in (("flood", ["濛水", "蠃鱼"]), ("night", ["烛阴"]),
                                 ("dream", ["道域", "共梦", "共振", "记忆丹"])):
                c = create(story=story)
                for word in words:
                    hits = lore.browse(c, word)["worldbook"]
                    self.assertGreaterEqual(len({r["book"] for r in hits if r["keyword"] == word}), 2)
            self.assertEqual(len(trpg_lore.references()), 853)
            c = create()
            for title in ("太平广记", "山海经"):
                c["history"].append(dict(text=f"我查找《{title}》中九尾狐的记载。"))
                self.assertTrue(trpg_lore.narrator(c, "judge")["reference"].startswith("《"+title+"》"))
                self.assertEqual(trpg_lore.narrator(c, "act"), {})

    def test_long_table_trims_old_summaries_before_last_own_turn_or_pending_action(self):
        c = create(seats=["shared"]*6, rounds=10, reference=False)
        for i in range(6):
            play(c, dict(CARD, name=f"访客{i+1}"))
        play(c, dict(OPEN, **{f"goal_{i}": f"把第{i}枚徽章交给船家" for i in range(3, 7)}))
        for t in range(59):
            play(c, dict(text=f"第{t}次考察" + "山"*224))
            play(c, dict(JUDGE, success="水"*232, failure="海"*233))
        baseline = deepcopy(c)
        actor, payload, prompt, schema, _ = trpg._prepare(c, TEAM)
        self.assertEqual(c, baseline)
        self.assertEqual(actor, "shared")
        self.assertEqual(payload["history"][-12:], c["history"][-12:])
        self.assertLess(len(payload.get("earlier", [])), 54)
        sent = trpg_model._turn_prompt(payload)
        cost = len(encode([prompt+trpg_model._RULES, schema]).encode()) + len(sent.encode()) + 2048 + 256
        self.assertLessEqual(cost, lore.CAPACITY)
        self.assertIn("第53次考察", sent)
        play(c, dict(text="终轮的唯一行动。"))
        self.assertEqual(trpg_model._turn_prompt(trpg.request(c)[1]).count("终轮的唯一行动。"), 1)
        play(c, JUDGE)
        play(c, dict(scene="大门关上了。"))
        self.assertEqual(len(c["history"]), 122)
        lore._VERIFIED.clear()
        self.assertEqual(decode(encode(c)), c)

    def test_trim_keeps_exact_last_own_pair_and_tail_for_one_two_or_six_players(self):
        for count in (1, 2, 6):
            with self.subTest(seats=count):
                c = create(seats=["shared"] * count, rounds=7, reference=False)
                for i in range(count):
                    play(c, dict(CARD, name=f"访客{i+1}"))
                goals = {f"goal_{i+1}": f"把第{i+1}枚徽章送给船家。" for i in range(count)}
                play(c, dict(scene=OPEN["scene"], truth=OPEN["truth"], **goals))
                for i in range(6 * count):
                    play(c, dict(text=f"第{i}次考察" + "山"*216))
                    play(c, dict(JUDGE, success="水"*220, failure="海"*220))
                baseline = deepcopy(c)
                size = 8000 if count < 6 else 10000
                small = {"shared": dict(TEAM["shared"], context_tokens=size)}
                _, data, prompt, schema, _ = trpg._prepare(c, small)
                history = c["history"]
                last = len(history) - 2*count
                indices = sorted({last, last+1, len(history)-2, len(history)-1})
                self.assertEqual(data["history"], [history[i] for i in indices])
                sent = trpg_model._turn_prompt(data)
                cost = len(encode([prompt+trpg_model._RULES, schema]).encode()) + len(sent.encode()) + 2048 + 256
                self.assertLessEqual(cost, size)
                self.assertEqual(c, baseline)
                with (patch.dict(small["shared"], context_tokens=2048),
                      patch("trpg_model.invoke") as call, self.assertRaises(ContextBudgetError)):
                    trpg.advance(c, small, Event())
                call.assert_not_called()
                self.assertEqual(c, baseline)
                play(c, dict(text="去核对北岸的船只。"), small)
                judge = trpg._prepare(c, small)[1]
                self.assertEqual(judge["history"][-2:], c["history"][-2:])
                self.assertEqual(trpg_model._turn_prompt(judge).count(c["pending"]), 1)

    def test_pinned_new_book_keeps_both_hits_and_exactly_one_premise(self):
        c = create()
        self.assertRaises(trpg_lore.VersionConflict, create, worldbook_version="classic-1")
        self.assertRaises(trpg_lore.VersionConflict, create, dataset_fingerprint="other")
        original = deepcopy(c)
        _, request = trpg.request(c)
        self.assertEqual(c["version"], 4)
        self.assertEqual(c["ruleset_version"], "classic-1")
        self.assertNotEqual(c["worldbook_version"], "classic-1")
        self.assertEqual(encode(request).count(c["premise"]), 1)
        self.assertEqual({r["book"] for r in request["worldbook"] if r["keyword"] == "濛水"},
                         {"蠃鱼过旱桥", "山海经十六遇"})
        game = trpg.view(c)
        self.assertTrue(any(r["reason"] == "constant" for r in game["lore"]["hits"]))
        self.assertEqual(trpg_lore.public(c), game["worldbook"])
        self.assertEqual(c, original)
        self.assertEqual(decode(encode(c)), c)
        for bad in (dict(version=2), dict(version=1), dict(worldbook_version="classic-1"),
                    dict(books=[]), dict(dataset_fingerprint="other"), dict(lore={}), dict(sentence_from=True)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                decode(encode(dict(c, **bad)))

    def test_legacy_v2_stays_bounded_and_unmodified(self):
        old = archived_v2()
        c = decode(encode(old))
        self.assertEqual(c, old)
        self.assertNotIn("lore", trpg.view(c))
        self.assertLessEqual(len(trpg.request(c)[1]["worldbook"]), 3)
        self.assertLessEqual(sum(len(r["text"]) for r in trpg_lore.public(c)), 320)
        ready(c)
        self.assertEqual(decode(encode(c)), c)
        self.assertEqual(c["version"], 2)

    def test_small_model_context_stops_before_call(self):
        c = create()
        original = deepcopy(c)
        with patch.dict(TEAM["shared"], context_tokens=240), patch("trpg_model.invoke") as invoke:
            with self.assertRaises(ContextBudgetError):
                trpg.advance(c, TEAM, Event())
            invoke.assert_not_called()
        self.assertEqual(c, original)


class LocalTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def book(self, rows, name="book"):
        path = self.root / (name + ".json")
        path.write_text(encode(dict(visibility="public", entries=rows)), encoding="utf8")
        return str(path)

    def test_private_index_preserves_sparse_and_dense_matches(self):
        # Long public entries and short model replies take different lookup paths.
        phrases = [f"甲{i:03d}乙" for i in range(160)] + ["森"*n + "深处" for n in range(1, 121)]
        index = trpg_lore.PrivateBookFilter("train", "", phrases + ["◆◇◆○"], preserve_symbols=True)
        public = "码头" * 32000
        self.assertFalse(index.overlaps(public))
        for text in (public + phrases[-1], phrases[0] + public, "甲００３乙", "◆ ◇◆○", "森深处"):
            self.assertTrue(index.overlaps(text))

    def test_symbol_only_private_phrase_in_human_model_and_either_outcome(self):
        phrase = "◆◇◆○"
        rows = [dict(scope="character", actor="p1", constant=True, content=phrase)]
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book(rows)):
            human = create(local_lore=True, seats=[None, "shared"])
            ready(human)
            initial = deepcopy(human)
            for public in ("举起符号" + phrase, "举起◆◇ ◆○"):
                with self.assertRaises(ValueError):
                    trpg.propose(human, public)
                self.assertEqual(human, initial)
            c = create(local_lore=True)
            ready(c)
            before = deepcopy(c)
            with self.assertRaises(ValueError):
                play(c, dict(text="看这枚印章" + phrase))
            self.assertEqual(c, before)
            play(c, dict(text="我查看船尾。"))
            before = deepcopy(c)
            with patch("trpg.secrets.randbelow", return_value=19) as die:
                for values in (dict(reason="水面出现了" + phrase), dict(reason="◆◇", success="◆○"),
                               dict(reason="◆◇", failure="◆○"), dict(reason="不对\x00劲。"),
                               dict(success="水面\x00起伏。"), dict(failure="水面\x00起伏。")):
                    with self.subTest(fields=list(values)), self.assertRaises(ValueError):
                        play(c, dict(JUDGE, **values))
                    self.assertEqual(c, before)
                die.assert_not_called()
            self.assertNotIn(phrase, encode(trpg.view(c, True)))

    def test_public_search_term_can_match_a_private_title_but_never_its_body(self):
        hint = "潮落后桥下另有暗门。"
        public = dict(key=["河门"], aliases=["渡口"], content="河门处设有沿河步道。")
        for title in ("河门", "渡口"):
            secret = dict(scope="gm", key=["河门"], aliases=["渡口"], comment=title, content=hint)
            with (self.subTest(title=title),
                  patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book([public, secret], title))):
                c = create(local_lore=True, seats=[None, "shared"])
                ready(c)
                with self.assertRaises(ValueError):
                    trpg.propose(c, hint)
                trpg.propose(c, "我去河门的渡口。")
                self.assertIn(hint, encode(trpg.request(c)[1]["narrator"]))
                self.assertNotIn(hint, encode(trpg.view(c, True)))
                with patch("trpg.check") as roll, self.assertRaises(ValueError):
                    play(c, dict(JUDGE, reason="潮落后桥下", success="另有暗门。"))
                roll.assert_not_called()

    def test_recheck_book_after_last_preflight_before_sampling(self):
        path = Path(self.book([dict(constant=True, content="这是甲本。")]))
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=str(path)):
            c = create(story="train", local_lore=True, reference=False)
            ready(c)
            play(c, dict(text="查找旧票据。"))
            with patch("trpg_model.invoke", return_value=JUDGE):
                decision = trpg.decide(c, TEAM, Event())
            before, stat = deepcopy(c), path.stat()
            original, preflight = lore._key, lore.preflight
            metadata = original(path)

            def changed(*args):
                preflight(*args)
                path.write_bytes(path.read_bytes().replace("甲本".encode(), "乙本".encode()))
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

            with (patch.object(lore, "_key", side_effect=lambda p: metadata if p == path else original(p)),
                  patch.object(lore, "preflight", side_effect=changed),
                  patch("trpg.secrets.randbelow", return_value=19) as die,
                  self.assertRaises(trpg_lore.VersionConflict)):
                trpg.accept(c, decision)
            die.assert_not_called()
            self.assertEqual(c, before)

    def test_unrepresentable_delayed_gm_constant_is_rejected_before_final_die(self):
        rows = [dict(scope="gm", constant=True, delay=1, content="甲"*43000)]
        with (patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book(rows)),
              patch.dict(TEAM["shared"], context_tokens=131072)):
            c = create(story="train", seats=["shared"], rounds=1, local_lore=True, reference=False)
            play(c, CARD)
            play(c, dict(scene=OPEN["scene"], truth=OPEN["truth"], goal_1=OPEN["goal_1"]))
            play(c, dict(text="我去查票。"))
            before = deepcopy(c)
            with (patch("trpg_model.invoke", return_value=JUDGE) as invoke,
                  patch("trpg.secrets.randbelow", return_value=19) as die,
                  self.assertRaises(ContextBudgetError)):
                trpg.advance(c, TEAM, Event())
            invoke.assert_not_called()
            die.assert_not_called()
            self.assertEqual(c, before)

    def test_ceiling_includes_the_actual_next_request_for_both_possible_results(self):
        for length, longer, fits in ((42000, None, True), (42200, None, False),
                                     (42000, "success", False), (42000, "failure", False)):
            entry = dict(scope="gm", constant=True, delay=1, content="甲" * length)
            with (self.subTest(length=length, longer=longer),
                  patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book([entry])),
                  patch.dict(TEAM["shared"], context_tokens=131072)):
                c = create(story="train", seats=["shared"], rounds=1, local_lore=True, reference=False)
                play(c, CARD)
                play(c, dict(scene=OPEN["scene"], truth=OPEN["truth"], goal_1=OPEN["goal_1"]))
                play(c, dict(text="我去查票。"))
                reply = dict(JUDGE)
                if longer:
                    reply[longer] = "湖" * 240
                before = deepcopy(c)
                with patch("trpg.secrets.randbelow", return_value=19) as die:
                    if fits:
                        play(c, reply)
                        die.assert_called_once_with(20)
                        self.assertIn(entry["content"], encode(trpg._prepare(c, TEAM)[1]["narrator"]))
                    else:
                        with self.assertRaises(ContextBudgetError):
                            play(c, reply)
                        die.assert_not_called()
                        self.assertEqual(c, before)

    def test_same_model_different_roles_and_echo_guards(self):
        rows = [dict(uid=0, constant=True, content="信使会在码头等候。"),
                dict(uid=1, constant=True, content="密令藏在芦苇丛里。", scope="character", actor="p1"),
                dict(uid=2, constant=True, content="旧邮筒里藏有密钥。", visibility="character", actor="p2"),
                dict(uid=3, constant=True, content="黑猫的主人是巡夜人。", scope="gm"),
                dict(uid=4, key=["巡夜人", "密令", "旧邮筒", "祖传的古钱", "新挖了一条引水暗沟"],
                     content="不可被私密资料触发。")]
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book(rows)):
            c = create(local_lore=True)
            op = ready(c)
            first = trpg.request(c)[1]
            for i in (1, 2, 3):
                with self.assertRaises(ValueError):
                    play(c, dict(text=rows[i]["content"]))
            self.assertEqual(play(c, dict(text="我在船边等候。")), first)
            judge = trpg.request(c)[1]
            with patch("trpg.check", side_effect=AssertionError("bad reply drew dice")):
                with self.assertRaises(ValueError):
                    play(c, dict(JUDGE, reason="黑猫的主人", failure="是巡夜人。"))
            play(c, JUDGE)
            second = trpg.request(c)[1]
            for payload, allowed in ((op, 3), (first, 1), (judge, 3), (second, 2),
                                     (trpg.view(c), 0), (trpg.view(c, True), 0)):
                visible = encode(payload)
                self.assertIn(rows[0]["content"], visible)
                for i in (1, 2, 3, 4):
                    self.assertEqual(rows[i]["content"] in visible, i == allowed)
            self.assertNotIn("密令藏在", encode(c))
            self.assertEqual(decode(encode(c)), c)
            human = create(local_lore=True, seats=[None, "shared"])
            ready(human)
            for reveal in (False, True):
                view = trpg.view(human, reveal)
                self.assertIn(rows[1]["content"], encode(view["personal_lore"]))
                self.assertNotIn(rows[1]["content"], encode(view["worldbook"]))
                self.assertNotIn(rows[2]["content"], encode(view))
                self.assertNotIn(rows[3]["content"], encode(view))

    def test_shared_keywords_secondary_links_aliases_and_budget(self):
        rows = {"a": dict(key=["River Gate"], aliases=["蠃鱼"], content="长" * 700, order=89,
                          keysecondary=["旱桥", "河床"], selectiveLogic=0, links=["c"]),
                "b": dict(key=["蠃鱼"], content="另一份证词。", order=90),
                "c": dict(content="通过关联找到的记载。", links=["a"]),
                "d": dict(key=["蠃鱼"], keysecondary=["濛水"], selectiveLogic=2, content="排除项。")}
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book(rows)):
            c = create(local_lore=True)
            data = trpg.request(c)[1]
            texts = [r["text"] for r in data["worldbook"]]
            self.assertIn(rows["a"]["content"], texts)
            self.assertIn(rows["b"]["content"], texts)
            self.assertIn(rows["c"]["content"], texts)
            self.assertNotIn(rows["d"]["content"], texts)
            self.assertGreater(len(texts), 3)
            self.assertEqual(len(texts), len(set(texts)))
            checked = trpg.view(c)
            self.assertEqual(checked, trpg.view(c))
            self.assertEqual(decode(encode(c)), c)

    def test_lookup_does_not_spend_places_on_constants_or_expand_their_links(self):
        rows = {str(i): dict(constant=True, content=f"公开气象记录{i}。", links=["linked"]) for i in range(10)}
        rows["linked"] = dict(content="关联注解。")
        rows["query"] = dict(key=["风车"], content="风车已修好。")
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book(rows)):
            c = create(story="train", local_lore=True, reference=False)
            self.assertEqual(len(lore.preview(c)["worldbook"]), 10)
            self.assertEqual(lore.browse(c, "舟车")["worldbook"], [])
            self.assertEqual([r["text"] for r in lore.browse(c, "风车")["worldbook"]], ["风车已修好。"])
            self.assertFalse(c["lore"]["timers"])

    def test_scope_and_metadata_do_not_leak_across_books_or_block_other_campaigns(self):
        hidden = "阁楼里另有一把暗锁"
        rows = [dict(scope="gm", constant=True, content=hidden),
                dict(uid=hidden, content="时刻表没有变更。", constant=True, comment="指示牌"),
                dict(actor="p6", content="票根", constant=True),
                dict(scene="night", scope="gm", content="花香", constant=True),
                dict(world="harbor", scope="gm", content="月影", constant=True),
                dict(campaign="another", scope="gm", content="海浪", constant=True)]
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book(rows)):
            c = create(local_lore=True)
            self.assertNotIn(hidden, encode(trpg.view(c, True)))
            ready(c)
            play(c, dict(text="我收起票根，在花香和月影中听海浪。"))
            self.assertIn(hidden, encode(trpg.request(c)[1]["narrator"]["lore"]))
            self.assertNotIn(hidden, encode(c))
        example = trpg_lore.private("flood")["opening_example_six_seats"]
        for row in (dict(constant=True, content=example["truth"]),
                    dict(constant=True, content=example["goal_1"]),
                    dict(scope="gm", constant=True, content=trpg_lore._PUBLIC["flood"]["entries"][0]["text"])):
            with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book([row])), self.assertRaises(ValueError):
                create(local_lore=True)

    def test_disambiguating_a_name_checks_the_final_public_card(self):
        rows = [dict(constant=True, content="苏甲·2", scope="gm")]
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book(rows)):
            c = create(local_lore=True)
            play(c, dict(CARD, name="苏甲"))
            before = deepcopy(c)
            with self.assertRaises(ValueError):
                play(c, dict(CARD, name="苏甲"))
            self.assertEqual(c, before)

    def test_private_projections_are_whole_or_absent_and_long_quotes_cannot_be_published(self):
        phrase = "蓝衣缝线藏灰砂" * 115
        gm_phrase = "黄色瓦片记航线" * 115
        rows = [dict(scope="character", actor="p1", key=["蠃鱼"], content=phrase),
                dict(scope="gm", key=["蠃鱼"], content=gm_phrase)]
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book(rows)):
            c = create(story="train", local_lore=True, reference=False)
            ready(c)
            for task, seat, word in (("act", 1, phrase), ("human", 1, phrase), ("judge", 1, gm_phrase)):
                for capacity in (320, 512, 720):
                    payload = {}
                    lore.inject(c, task, seat, payload, capacity)
                    self.assertNotIn(word[:5], encode(payload))
                full = {}
                lore.inject(c, task, seat, full, 4096)
                self.assertIn(word, encode(full))
            before = deepcopy(c)
            for judge in (False, True):
                draft = deepcopy(c)
                if judge:
                    play(draft, dict(text="我去城门。"))
                allowance = trpg._prepare(draft, TEAM)[-1][0]
                small = {"shared": dict(TEAM["shared"], context_tokens=lore.CAPACITY - allowance + 512)}
                payload = play(draft, JUDGE if judge else dict(text="再看一遍。"), small)
                self.assertNotIn("蓝衣缝线", encode(payload))
                self.assertNotIn("黄色瓦片", encode(payload))
                self.assertEqual(draft["lore"]["limits"][-1], 512)
            with self.assertRaises(ValueError):
                play(c, dict(text=phrase[:105]+"…"))
            self.assertEqual(c, before)
            play(c, dict(text="我绕到桥头。"))
            with patch("trpg.check") as roll, self.assertRaises(ValueError):
                play(c, dict(JUDGE, success=gm_phrase[:175]+"…"))
            roll.assert_not_called()
            human = create(story="train", seats=[None, "shared"], local_lore=True, reference=False)
            ready(human)
            self.assertIn(phrase, encode(trpg.view(human)["personal_lore"]))
            for text in (phrase[:41]+"…", " "*501+phrase[10:115]+"…"):
                self.assertRaises(ValueError, trpg.propose, human, text)
            self.assertFalse(human["pending"])
            # A private excerpt may not displace a smaller public note.
            long = dict(rows[0], content=phrase*8)
            with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book([long], "long")):
                human = create(story="train", seats=[None, "shared"], local_lore=True, reference=False)
                ready(human)
                self.assertFalse(trpg.view(human)["personal_lore"])

    def test_large_model_private_sticky_does_not_use_human_preview_capacity(self):
        large = "陡峭山坡下有条古道。" * 600
        rows = [dict(scope="character", actor="p1", key=["蠃鱼"], sticky="scene", content=large)]
        with (patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=self.book(rows)),
              patch.dict(TEAM["shared"], context_tokens=65536)):
            c = create(local_lore=True, reference=False)
            ready(c)
            self.assertIn(large, encode(play(c, dict(text="绕到船尾。"))["personal_lore"]))
            play(c, JUDGE)
            self.assertNotIn(large, encode(trpg.view(c)))
            lore._VERIFIED.clear()
            self.assertEqual(decode(encode(c)), c)


class AdapterIsolation(wire.LoopbackCase):
    def test_single_member_reused_for_all_seats_and_gm_in_both_structured_modes(self):
        path = self.root / "story.json"
        rows = [dict(scope="character", actor=f"p{i}", constant=True, content=f"仅供第{i}席的私密石印。")
                for i in range(1, 7)]
        rows.append(dict(scope="gm", constant=True, content="主持独享的钟楼手记。"))
        path.write_text(encode(dict(entries=rows)), encoding="utf8")
        member = "one-member"
        team = {member: dict(wire.PROFILE, context_tokens=16384)}
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=str(path)):
            for mode in ("json_schema", "prompt"):
                self.configure(structured_mode=mode, stream=False)
                for count in (2, 6):
                    options = dict(BASE, gm=member, seats=[member]*count, local_lore=True)
                    c = trpg.create(options, team)
                    goals = {f"goal_{i}": f"将编号{i}的信件送给船夫。" for i in range(1, count+1)}
                    replies = [dict(CARD, name=f"访客{i}") for i in range(count)]
                    replies.append(dict(OPEN, **goals))
                    for i in range(count):
                        replies.extend([dict(text=f"我在第{i}个渡口问路。"), JUDGE])
                    replies.append(dict(scene="月落，众人回到山下。"))
                    for reply in replies:
                        task, seat = trpg.stage(c)
                        self.reply = wire.response(encode(reply))
                        trpg.advance(c, team, Event())
                        body = self.requests[-1][1]
                        sent = encode(body)
                        self.assertNotIn("tools", body)
                        self.assertLessEqual(len(sent.encode()) + 2048, 16384)
                        for i, row in enumerate(rows[:-1], 1):
                            self.assertEqual(row["content"] in sent, task == "act" and i == seat)
                        self.assertEqual(rows[-1]["content"] in sent, task in ("opening", "judge", "ending"))
                        for name, goal in goals.items():
                            self.assertEqual(goal in sent, task in ("act", "judge") and name == f"goal_{seat}")
                        if task == "judge":
                            self.assertEqual(sent.count(f"我在第{seat-1}个渡口问路。"), 1)
                    for row in rows:
                        self.assertNotIn(row["content"], encode(trpg.view(c, True)))
                        self.assertNotIn(row["content"], encode(c))
        self.assertEqual(len(self.requests), 56)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test-book.json"
        self.db = self.path.with_name("fixture.db")
        env = patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=str(self.path))
        env.start()
        self.addCleanup(env.stop)
        self.service = self.open_host()

    def open_host(self):
        service = Campaigns(self.db, lambda: TEAM)
        service.demo_delay = 0
        self.addCleanup(service.shutdown)
        return service

    def load_book(self, *rows):
        self.path.write_text(encode(dict(visibility="public", entries=rows)), encoding="utf8")

    def snapshot(self, key):
        with self.service.archive.open(key) as db:
            return tuple(db.execute("SELECT rev,updated,body FROM current").fetchone())

    def run_command(self, key, **kwargs):
        s = self.service
        s.change(dict(id=key, rev=self.snapshot(key)[0], **kwargs))
        with s.lock:
            job = s.jobs.get(key)
        if job:
            job.worker.join(5)
            self.assertFalse(job.worker.is_alive())

    def test_in_place_same_size_change_during_generation_cannot_move_any_checkpoint(self):
        s = self.service
        self.load_book(dict(content="甲本的木船浮在河面。", key=["渡口"], sticky=2))
        source = self.path
        original = source.read_bytes()
        replacement = original.replace("甲本".encode(), "乙本".encode())
        self.assertNotEqual(original, replacement)
        identity = lore._key(source)
        get_key = lore._key

        def replace(content):
            source.write_bytes(content)
            os.utime(source, ns=(identity[2], identity[2]))
            self.assertEqual(get_key(source)[:3], identity[:3])

        class ChangeDuringCall:
            def structured(self, prompt, schema, system):
                self.on_usage({"total_tokens": 57})
                replace(replacement)
                return encode(OPEN if json.loads(prompt)["task"] == "opening" else JUDGE)

        with patch.object(lore, "_key", side_effect=lambda p: identity if p == source else get_key(p)):
            c = create(local_lore=True, seats=[None, "shared"])
            play(c, CARD)
            play(c, dict(CARD, name="乙"))
            key = s.archive.create(c)
            for stage in ("opening", "judge"):
                before = self.snapshot(key)
                mark = s.change(dict(action="mark", id=key, rev=before[0], label="暂停"))
                self.assertEqual(mark["id"], key)
                with patch("trpg_model.model_for", return_value=ChangeDuringCall()), patch("trpg.check") as roll:
                    self.run_command(key, action="step")
                    roll.assert_not_called()
                self.assertEqual(self.snapshot(key), before)
                self.assertRaises(trpg_lore.VersionConflict, s.state, key)
                home = s.state()
                self.assertEqual((home["incompatible"], home["damaged"], home["recovery"]), (1, 0, []))
                replace(original)
                stopped = s.state(key)
                self.assertIn("版本", stopped["error"])
                self.assertEqual(stopped["game"]["task"], stage)
                self.assertEqual(stopped["usage"]["tokens"], 57 if stage == "opening" else 114)
                self.assertEqual(len(stopped["checkpoints"]), 1 if stage == "opening" else 2)
                if stage == "opening":
                    with patch("trpg_model.invoke", return_value=OPEN):
                        self.run_command(key, action="step")
                    with patch("trpg_model.invoke", side_effect=RuntimeError("模拟中断")):
                        self.run_command(key, action="act", text="我走向渡口。")
                else:
                    self.assertEqual(json.loads(before[2])["pending"], "我走向渡口。")
                    with patch("trpg_model.invoke", return_value=JUDGE) as invoke, \
                            patch("trpg.secrets.randbelow", return_value=13) as roll:
                        self.run_command(key, action="step")
                        self.assertEqual(invoke.call_count, 1)
                        roll.assert_called_once_with(20)
            done = s.state(key)
            self.assertEqual(done["game"]["history"][-1]["roll"]["die"], 14)
            self.assertIn("甲本", encode(done))
            self.assertNotIn("乙本", encode(done))
            self.assertEqual(self.open_host().state(key)["game"], done["game"])

    def test_instant_delayed_and_new_sticky_overflow_stop_before_any_roll(self):
        s = self.service
        options = dict(BASE, action="create", story="train", local_lore=True, reference=False, seats=[None, "shared"])
        rows = [dict(constant=True, actor="p1", content=f"个人气象记录{i}。") for i in range(11)]
        self.load_book(*rows)
        self.assertRaises(ValueError, s.change, options)
        self.assertEqual(s.state()["archives"], [])
        for kind in ("personal", "sticky"):
            if kind == "personal":
                self.load_book(*(dict(row, delay=1) for row in rows))
            else:
                self.load_book(*(dict(constant=True, content=f"公用气象表{i}。", delay=1) for i in range(10)),
                               dict(key=["红石榴"], scanDepth=1, content="水果摊的信物。", sticky=1))
            c = trpg.create(options, TEAM)
            ready(c)
            trpg.propose(c, "去找红石榴。")
            key = s.archive.create(c)
            before = self.snapshot(key)
            with patch("trpg_model.invoke") as invoke, patch("trpg.check") as roll:
                for _ in range(2):
                    self.run_command(key, action="step")
                    state = s.state(key)
                    self.assertIn("常驻", state["error"])
                    self.assertEqual(state["game"]["task"], "judge")
                    self.assertEqual(self.snapshot(key), before)
                invoke.assert_not_called()
                roll.assert_not_called()
            self.assertEqual(self.open_host().state(key)["game"], state["game"])

    def test_pause_late_gm_response_never_rolls_and_pending_is_retained(self):
        c = create(seats=[None, "shared"])
        ready(c)
        trpg.propose(c, "我捡起瓦片。")
        s = self.service
        key = s.archive.create(c)
        before = self.snapshot(key)
        entered, resume = Event(), Event()

        def reply(*args):
            entered.set()
            resume.wait(3)
            return JUDGE

        with patch("trpg_model.invoke", side_effect=reply), patch("trpg.check") as roll:
            task = s.change(dict(action="step", id=key, rev=1))
            self.assertTrue(entered.wait(3))
            try:
                s.change(dict(action="pause", id=key, job=task["job"]))
            finally:
                resume.set()
            self.assertEqual(wait(s, key)["game"]["task"], "judge")
            roll.assert_not_called()
        self.assertEqual(self.snapshot(key), before)

    def test_unpinned_pending_checkpoint_upgrades_only_in_an_explicit_copy(self):
        s = self.service
        c = archived_v2()
        ready(c)
        play(c, dict(text="我看一眼渡口。"))
        for field in ("ruleset_id", "ruleset_version", "worldbook_version", "dataset_fingerprint", "sentence_from"):
            del c[field]
        key = s.archive.create(c)
        s.change(dict(id=key, action="mark", label="待主持处理", rev=1))
        original = s.archive.path(key).read_bytes()
        self.assertTrue(s.state(key)["game"]["can_upgrade_lore"])
        cmd = dict(id=key, rev=1, action="fork", checkpoint=1)
        self.assertRaises(ValueError, s.change, dict(cmd, dynamic_lore="true"))
        legacy = s.change(cmd)["id"]
        branch = s.change(dict(cmd, dynamic_lore=True))["id"]
        self.assertNotIn("lore", s.state(legacy)["game"])
        start = json.loads(self.snapshot(branch)[2])
        self.assertEqual(start["lore"]["offset"], len(c["cards"]) + len(c["history"]))
        self.assertEqual(start["sentence_from"], len(c["history"]))
        self.assertEqual(start["pending"], c["pending"])
        self.assertFalse(start["lore"]["timers"])
        with patch("trpg_model.invoke", return_value=JUDGE) as invoke, \
                patch("trpg.secrets.randbelow", return_value=9) as roll:
            self.run_command(branch, action="step")
            roll.assert_called_once_with(20)
            self.assertEqual(invoke.call_args.args[3]["task"], "judge")
        lore._VERIFIED.clear()
        newer = self.open_host()
        result = newer.state(branch)
        self.assertEqual(result["game"]["history"][:-1], c["history"])
        self.assertEqual(result["game"]["history"][-1]["roll"]["die"], 10)
        self.assertEqual(result["game"]["turn"], 1)
        self.assertEqual(newer.state(key)["game"]["task"], "judge")
        self.assertEqual(newer.state(legacy)["game"]["task"], "judge")
        self.assertEqual(s.archive.path(key).read_bytes(), original)

    def test_private_timers_cold_replay_fork_and_forged_state(self):
        self.load_book(dict(key=["渡口"], content="下一班船驶向北岸。", scanDepth=1, sticky=1, cooldown=2),
                       dict(actor="p2", key=["水响"], content="第三枚蓝印留在家中。",
                            scanDepth=1, sticky="scene"),
                       dict(scope="gm", key=["渡口"], content="保险箱里藏着一把伞。", sticky=2))
        c = create(story="train", local_lore=True, reference=False, rounds=3)
        ready(c)
        s = self.service
        key = s.archive.create(c)
        with patch("trpg_model.invoke", side_effect=[dict(text="沿河去渡口。"), JUDGE,
                                                      dict(text="在寺门外徘徊。"), JUDGE]), \
                patch("trpg.secrets.randbelow", return_value=19):
            self.run_command(key, action="step")
            self.assertEqual(s.state(key)["rev"], 3)
            self.run_command(key, action="step")
        saved = json.loads(self.snapshot(key)[2])
        self.assertEqual(saved["turn"], 2)
        self.assertNotIn("下一班船", encode(s.state(key)["game"]["worldbook"]))
        self.assertTrue(saved["lore"]["timers"]["p2"]["timers"])
        self.assertNotIn("第三枚蓝印", encode(saved))
        s.change(dict(action="mark", id=key, rev=5, label="冷却期间"))
        branch = s.change(dict(action="fork", id=key, rev=5, checkpoint=1))["id"]
        lore._VERIFIED.clear()
        other = self.open_host()
        self.assertEqual(other.state(key)["game"]["lore"], other.state(branch)["game"]["lore"])
        self.assertEqual(json.loads(self.snapshot(branch)[2])["lore"], saved["lore"])
        with patch("trpg_model.invoke", side_effect=[dict(text="我再去渡口。"), JUDGE]):
            self.run_command(branch, action="step")
        progressed = json.loads(self.snapshot(branch)[2])
        self.assertIn("第三枚蓝印", encode(trpg.request(progressed)[1]["personal_lore"]))
        self.assertNotIn("第三枚蓝印", encode(other.state(branch, True)))
        self.assertEqual(other.state(key)["rev"], 5)
        self.assertEqual(json.loads(self.snapshot(key)[2]), saved)
        for bad in (dict(limits=[]), dict(offset=3), dict(timers={}), dict(lineage="f"*32)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                decode(encode(dict(saved, lore={**saved["lore"], **bad})))
        # Prove that a legitimate single-step draft is committable, then change only an old event.
        next_step = deepcopy(saved)
        play(next_step, dict(text="我再去渡口。"))
        with s.archive.open(key, write=True) as db:
            db.execute("SAVEPOINT valid_transition")
            s.archive.commit(db, 5, next_step)
            self.assertEqual(s.archive.read(db)[2], next_step)
            db.execute("ROLLBACK TO valid_transition")
            db.execute("RELEASE valid_transition")
            forged = deepcopy(next_step)
            forged["history"][1]["text"] = "改写历史。"
            with self.assertRaisesRegex(ValueError, "历史"):
                lore.verify_transition(forged, saved)
            self.assertRaises(ValueError, s.archive.commit, db, 5, forged)
        self.assertEqual(json.loads(self.snapshot(key)[2]), saved)

    def test_valid_other_version_blocks_repair_damaged_checksum_allows_copy(self):
        s = self.service
        c = create()
        ready(c)
        key = s.archive.create(c)
        s.change(dict(action="mark", id=key, rev=1, label="原貌"))
        wrong = dict(c, dataset_fingerprint="0"*64)
        with s.archive.open(key, write=True) as db:
            db.execute("UPDATE current SET body=?", (encode(wrong),))
        before = self.snapshot(key)
        self.assertEqual(s.state()["damaged"], 1)
        command = dict(id=key, rev=1, action="recover", checkpoint=1)
        copy = s.change(command)["id"]
        self.assertEqual(s.state(copy)["game"]["history"], c["history"])
        self.assertEqual(self.snapshot(key), before)
        with s.archive.open(key, write=True) as db:
            db.execute("UPDATE classic_integrity SET checksum=? WHERE point=0", (lore.digest(wrong),))
        self.assertEqual(s.state()["incompatible"], 1)
        self.assertFalse(s.state()["recovery"])
        self.assertRaises(trpg_lore.VersionConflict, s.change, command)

    def test_storage_will_not_publish_a_downgraded_or_unreadable_step(self):
        c = create()
        ready(c)
        play(c, dict(text="我去陶窑。"))
        store = self.service.archive
        key = store.create(c)
        before = self.snapshot(key)
        with patch("trpg.secrets.randbelow", return_value=15):
            play(c, JUDGE)
        wrong_roll = deepcopy(c)
        wrong_roll["history"][-1]["roll"]["die"] = 1
        wrong_view = deepcopy(c)
        wrong_view["lore"]["timers"]["gm"]["view"]["actor"] = "p2"
        with store.open(key, write=True) as db:
            for broken in (archived_v2(), wrong_roll, wrong_view, dict(c, progress=99), dict(c, turn=0)):
                self.assertRaises(ValueError, store.commit, db, 1, broken)
        self.assertEqual(self.snapshot(key), before)
        with store.open(key, write=True) as db:
            store.commit(db, 1, c)
        lore._VERIFIED.clear()
        self.assertEqual(self.open_host().state(key)["game"]["turn"], 1)


if __name__ == "__main__":
    unittest.main()
