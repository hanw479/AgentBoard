"""Campaign projections, pins and exact lookups, using only the offline core."""
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from board import encode
from lore_context import ContextBudgetError
import pf_campaign as campaign
import pf_engine as engine
import pf_library
import pf_world as world
from test_pf_campaign import AI, TEAM, create, step
import trpg
import trpg_lore
from trpg_store import decode


class WorldTests(unittest.TestCase):
    def test_private_book_guard_matches_existing_complete_fact_filter(self):
        hidden = ["甲乙：ＡＢＣ。", "盟约将于下个满月解除。另一个秘密藏在船底。",
                  "海鸥在码头鸣叫。退潮之后才能离开小岛。", "Nº 42", "。"]
        premise = "海鸥在码头鸣叫。"
        known = trpg_lore.protected({"story": "harbor", "premise": premise}, hidden)
        guard = trpg_lore.PrivateBookFilter("harbor", premise, hidden)
        for text in ("海鸥在码头鸣叫。", "只找到甲乙abc。", "盟约将于下个满月解除。", "另一个秘密",
                     "另一个秘密藏在船底", "no 42", "退潮之后才能离开小岛。", "船上的盟约。", *hidden):
            self.assertEqual(guard.overlaps(text), trpg_lore.overlaps(known, [text]))

    def test_references_are_bound_by_id_kind_and_edition(self):
        c = create()
        index = pf_library.starter()
        self.assertEqual(len(index["entries"]), 15)
        self.assertEqual(index["rules_source"], c["pin"]["rules_version"])
        refs = [ref for item in index["entries"] for ref in item["references"]]
        self.assertEqual((len(refs), len(world.references())), (25, 23))
        self.assertEqual(sum(r["remaster"] for r in world.references().values()), 6)
        for ref in refs:
            uid = ref["stable_id"]
            result = world.lookup(c, uid, ref["kind"], reference=True)["results"][0]
            self.assertEqual((result["name"], result["remaster"]), (ref["name"], ref["edition"]))
            if not result["remaster"]:
                self.assertRaises(ValueError, world.lookup, c, uid)
            self.assertRaises(ValueError, world.lookup, c, uid, "wrong", reference=True)
        first = world.lookup(c, refs[0]["stable_id"], reference=True)["results"][0]
        first["aliases"].append("不可写")
        self.assertNotIn("不可写", world.references()[first["stable_id"]]["aliases"])

    def test_exact_search_filters_and_large_rule_evidence(self):
        c = create()
        for term in ("侦测魔法", " Detect Magic ", "Ｄｅｔｅｃｔ Ｍａｇｉｃ"):
            result = world.lookup(c, term)
            self.assertEqual({r["kind"] for r in result["results"]}, {"spell", "action"})
            self.assertEqual(result["mode"], "exact")
        fields = dict(rank=1, spell_class="spell", tradition="arcane", rarity="common")
        spells = world.lookup(c, "", "spell", filters=fields)["results"]
        self.assertIn("Force Barrage", {r["name"] for r in spells})
        for row in spells:
            self.assertEqual(row["level"], 1)
            self.assertIn("arcane", row["traditions"])
            self.assertNotIn("cantrip", row["traits"])
        for arg in ({"sql": "x"}, {"level": True}, {"rank": 11}, {"tradition": None}, [], "legacy"):
            self.assertRaises(ValueError, world.lookup, c, "", "spell", filters=arg)
        self.assertRaises(ValueError, world.lookup, c, "", None)
        long = world.evidence(world.rules(), [engine.BARRAGE, engine.BARRAGE])
        self.assertEqual(len(long), 1)
        self.assertGreater(len(encode(long[0])), 320)
        result = world.context(c, required=long)
        self.assertEqual(result["rules"], long)
        self.assertEqual(result["rules"][0]["mechanics"]["damage"]["0"]["formula"], "1d4+1")
        self.assertRaises(ContextBudgetError, world.context, c, required=long, tokens=2400)

    def test_public_projection_cannot_publish_host_material_or_edit_future_previews(self):
        c = create()
        step(c)
        private = world.context(c, "gm")
        self.assertIn("蓝色封蜡", encode(private))
        self.assertRaises(ValueError, world.public_lore, c, private)
        public = trpg.view(c)
        self.assertNotIn("蓝色封蜡", encode(public))
        self.assertEqual(public["worldbook"], world.public_lore(c, world.context(c, preview=True)))
        first = next(r for r in public["worldbook"] if r["references"])
        first["references"][0]["name"] = "篡改"
        self.assertNotIn("篡改", encode(trpg.view(c)))
        self.assertTrue(any(r["reason"] == "keyword" for r in public["worldbook"]))
        self.assertGreaterEqual(sum(r["reason"] == "constant" for r in public["worldbook"]), 2)
        self.assertEqual(decode(encode(c)), c)

    def test_timer_state_came_from_the_sent_prompt_and_exact_budget(self):
        c = create(**AI)
        seen = []
        def reply(_team, _profile, instructions, payload, schema, _cancel):
            total = (len(encode(payload).encode()) +
                     len(encode([instructions + trpg.trpg_model._RULES, schema]).encode()) + 256 + 2048)
            self.assertLessEqual(total, 6800)
            seen.append(deepcopy(payload))
            return {"scene": "铃声敲过，风里有盐味。"} if payload["task"] == "opening" else {"id": "strike"}
        with patch.dict(TEAM["shared"], context_tokens=6800), patch("trpg_model.invoke", side_effect=reply):
            step(c)
            goal_state = campaign._projection(c, "p1", 6800)[-1]
            step(c)
        self.assertEqual(c["timers"]["p1"], goal_state)
        self.assertLessEqual(set(goal_state["timers"]), {h["id"] for h in seen[-1]["worldbook"]})
        self.assertEqual(c["pending"]["decision_limit"], 6800)
        self.assertEqual(decode(encode(c)), c)
        self.assertNotIn("timers", encode(seen))
        self.assertNotIn("diagnostics", encode(seen))

    def test_optional_indexes_are_required_only_for_their_bound_campaign(self):
        standard = create()
        with patch.dict(os.environ, AGENTBOARD_PF_LIBRARY="", AGENTBOARD_PF_RULES=""):
            for key in ("extended_rules", "extended_world"):
                self.assertRaises(world.VersionConflict, create, **{key: True})
            self.assertEqual(decode(encode(standard)), standard)

    def test_local_depth_eight_personal_lore_and_profile_separation(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source, db = root / "fixture.json", root / "world.sqlite3"
            source.write_text(encode({"entries": [
                dict(uid=0, comment="个人提示", content="记住头顶悬挂的七盏紫灯。", actor="p1",
                     scope="character", visibility="character", constant=True),
                dict(uid=1, comment="第二席提示", content="袖中另有半张尚未拆开的手稿。", actor="p2",
                     scope="character", visibility="character", constant=True),
                dict(uid=2, comment="八步回望", content="一名穿灰衣的船员登上了舷梯。", key=["回顾标志"],
                     scanDepth=8, order=200),
                dict(uid=3, comment="无效跨句", content="不应命中。", key=["缆绳滑轮"], order=200)
            ]}), encoding="utf-8")
            pf_library.build(db, book=source, public=True)
            with patch.dict(os.environ, AGENTBOARD_PF_LIBRARY=str(db)):
                c = create(extended_world=True, seats=[None, "demo"])
                step(c)
                view = trpg.view(c, True)
                self.assertIn("七盏紫灯", encode(view["pf"]["personal"]))
                self.assertNotIn("七盏紫灯", encode(view["worldbook"]))
                self.assertNotIn("未拆开", encode(view))
                self.assertNotIn("七盏紫灯", encode(world.context(c, "p2")))
                self.assertNotIn("七盏紫灯", encode(world.context(c, "narrator")))
                self.assertEqual(decode(encode(c)), c)
                probe = deepcopy(c)
                probe["history"] = [{"text": "回顾标志"}] + [{"text": "起雾了"}]*5
                probe["history"].append({"event": {"text": "缆绳"}, "text": "滑轮"})
                self.assertIn("八步回望", encode(world.context(probe)))
                self.assertNotIn("无效跨句", encode(world.context(probe)))
                probe["history"] += [{"text": "海潮"}]*2
                self.assertNotIn("八步回望", encode(world.context(probe)))
                other = root / "other.sqlite3"
                source.write_text(encode({"entries": [dict(content="第二本书。", constant=True)]}),
                                  encoding="utf-8")
                pf_library.build(other, book=source, public=True)
                with patch.dict(os.environ, AGENTBOARD_PF_LIBRARY=str(other)):
                    self.assertRaises(world.VersionConflict, decode, encode(c))
                self.assertEqual(decode(encode(c)), c)
            with patch.dict(os.environ, AGENTBOARD_PF_LIBRARY=""):
                self.assertRaises(world.VersionConflict, decode, encode(c))


if __name__ == "__main__":
    unittest.main()
