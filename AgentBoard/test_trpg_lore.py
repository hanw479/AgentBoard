"""The world's published facts and the narrator's material are separate data products."""
import json
import unittest
from copy import deepcopy
from pathlib import Path

import trpg_lore as lore


def scenario(story="flood", **options):
    c = dict(story=story, premise=next((s['premise'] for s in lore.STORIES if s["id"] == story), ""),
             history=[], cards=[], goals=[], truth="", mode="ai")
    return dict(c, **lore.options(dict(c, **options)))


def say(c, text):
    c["history"].append(dict(kind="act", text=text, seat=1))


class LibraryTest(unittest.TestCase):
    def test_every_public_trigger_loads_its_own_text_in_isolation(self):
        root = Path(__file__).with_name("trpg_library")
        stories = {s["id"]: s for s in lore.STORIES}
        ids = set()
        for item in lore.catalog():
            key = item["id"]
            doc = json.loads((root / "public" / f"{key}.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["visibility"], "public")
            self.assertEqual(doc["title"], item["title"])
            self.assertEqual(item["count"], len(doc["entries"]) + int(key in stories))
            if key in stories:
                self.assertEqual(doc["always"], stories[key]["premise"])
                self.assertEqual(len(doc["optional_character_examples"]), 6)
                self.assertEqual(lore.private(key)["visibility"], "gm_only")
            for row in doc["entries"]:
                self.assertNotIn(row["id"], ids)
                ids.add(row["id"])
                self.assertTrue(row["keywords"])
                self.assertEqual(set(row) - {"id", "name", "keywords", "text", "section",
                                              "source_url", "optional_encounter"}, set())
                for term in row["keywords"]:
                    with self.subTest(row=row["id"], term=term):
                        self.assertGreaterEqual(len(term.strip()), 2)
                        c = scenario("custom", books=[key])
                        say(c, term)
                        hits = lore.public(c)
                        self.assertIn(row["text"], [hit["text"] for hit in hits])
                        self.assertTrue(all(set(hit) == {"book", "keyword", "text"} for hit in hits))
                        self.assertEqual(lore.narrator(c, "act"), {})
        self.assertEqual(len(ids), 94)

    def test_catalog_has_no_narrator_data(self):
        index = lore.catalog()
        self.assertEqual(len(index), 10)
        self.assertEqual(len(lore.STORIES), 8)
        for item in index:
            self.assertEqual(set(item), {"id", "title", "count", "suggested", "rounds"})
        self.assertEqual(sum(i["count"] for i in index), 102)
        self.assertEqual(len(lore.references()), 853)
        self.assertNotIn("gm_only", str(index))
        self.assertNotIn("reference", str(index))

    def test_book_selection_is_a_bounded_allowlist(self):
        self.assertEqual(scenario()["books"], ["shan"])
        self.assertEqual(scenario("dream")["books"], ["xuan"])
        self.assertEqual(scenario("train")["books"], [])
        self.assertEqual(scenario("flood", books=[])["books"], [])
        for bad in (None, True, 3, "xuan", ["flood"], ["xuan", "xuan"], ["xuan","shan","dream"],
                    ["private"], ["../../secrets"], ["references"], [{}], [[1]], [None]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                scenario(books=bad)
        for r in (0, 1, "true", None, []):
            with self.assertRaises(ValueError):
                scenario(reference=r)
        request = ["shan"]
        c = scenario("custom", books=request)
        request.append("xuan")
        self.assertEqual(c["books"], ["shan"])
        self.assertFalse(c["reference"])

    def test_each_prepared_action_can_find_its_own_setting(self):
        for item in lore.STORIES:
            c = scenario(item["id"])
            for rule in lore.private(item["id"])["checks"]:
                c["history"].clear()
                say(c, rule["action"])
                with self.subTest(action=rule["action"]):
                    found = lore.public(c)
                    self.assertIn(item["title"], [m["book"] for m in found])
                    self.assertIn("check", lore.narrator(c, "judge"))

    def test_recent_action_first_no_recursive_or_secret_matches(self):
        c = scenario("custom", books=["flood","xuan"])
        c.update(goals=["麻珠"], truth="公簿", pending="大水", title="濛水", gm="蠃鱼")
        self.assertEqual(lore.public(c), [])
        # No recursive activation from a matched entry's body.
        say(c, "我向绳铺借了点东西。")
        first = lore.public(c)
        self.assertEqual([e["keyword"] for e in first], ["绳铺"])
        self.assertNotIn("keywords", first[0])
        first[0]["text"] = "different"
        self.assertNotIn("different", str(lore.public(c)))
        say(c, "桥洞、陶管、展翅的蠃鱼和网会。")
        say(c, "我想学兵仙的守器之道。")
        found = lore.public(c)
        self.assertEqual(found[0]["book"], "玄精道修行常识")
        self.assertEqual(len(found), 3)
        self.assertEqual(len(set(h["text"] for h in found)), len(found))
        self.assertLessEqual(sum(len(h["text"]) for h in found), 320)
        for _ in range(5):
            say(c,"我休息。")
        self.assertEqual(lore.public(c), [])
        say(c, "走小道回家。")
        self.assertEqual(lore.public(c), [])

    def test_casefold_and_no_cross_campaign_mutation(self):
        c = scenario("quapilon")
        say(c, "我去ｑｕａｐｉｌｏｎ。")
        before = deepcopy(c)
        first = lore.public(c)
        self.assertEqual(first[0]["keyword"], "Quapilon")
        self.assertEqual(c, before)
        self.assertEqual(lore.public(scenario("train")), [])
        self.assertEqual(lore.public(c), first)

    def test_latest_public_card_can_override_the_older_premise(self):
        c = scenario(reference=True)
        c["cards"] = [dict(name="安", job="猎户", trait="乐观", bond="曾在雪地追赶鹿蜀")]
        self.assertIn("鹿蜀", lore.narrator(c, "opening")["reference"])

    def test_explicit_volume_resolves_homonyms_in_the_same_public_event(self):
        c = scenario("custom", reference=True)
        say(c, "我从《太平广记》里找到一则九尾狐的记录。")
        self.assertTrue(lore.narrator(c, "judge")["reference"].startswith("《太平广记》"))
        say(c, "再找一找山海经的九尾狐。")
        self.assertTrue(lore.narrator(c, "judge")["reference"].startswith("《山海经》"))
        self.assertEqual(lore.public(c), [])
        self.assertEqual(lore.narrator(c, "act"), {})

    def test_tome_scope_and_no_internal_fields(self):
        c = scenario("custom", books=["shan"], reference=True)
        say(c,"我想查蠃鱼的传说。")
        for task in ("character", "act", "human", "ended"):
            self.assertEqual(lore.narrator(c, task), {})
        for task in ("opening", "judge", "ending"):
            extra = lore.narrator(c, task)
            self.assertIn("reference", extra)
            self.assertNotIn("keywords", str(extra))
            self.assertLessEqual(len(extra["reference"]), 250)
        self.assertNotIn("图志备查", json.dumps(lore.public(c), ensure_ascii=False))
        for text in ("驿丞说办法真高明，明月下吹来清风。","那张脸真狰狞。","我反驳先前的推断"):
            c["history"].clear()
            say(c, text)
            self.assertNotIn("reference", lore.narrator(c, "judge"))
        c["history"].clear()
        say(c, "山海经·狰")
        self.assertIn("reference", lore.narrator(c, "judge"))
        c["reference"]=False
        self.assertNotIn("reference", lore.narrator(c, "judge"))
