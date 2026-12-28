"""Exercise the actual workspace and standalone JSON endpoints with synthetic profiles only."""
import unittest

from board import encode
import test_trpg_http as fixtures
from test_pf_campaign import DEMO

API = fixtures.API


class PFHTTPTests(unittest.TestCase):
    # Reuse the project's HTTP harness without discovering its original test methods twice.
    Harness = fixtures.CampaignHTTPTests
    setUp = Harness.setUp
    tearDown = Harness.tearDown
    serve = Harness.serve
    local = Harness.local
    request = Harness.request
    advance = Harness.advance

    def test_one_human_two_hosts_and_public_only_search(self):
        board, stand = self.local(), self.local(standalone=True)
        home = self.request(stand, API)
        self.assertEqual(home["pf"]["versions"]["ruleset_id"], "pf2e")
        self.assertGreaterEqual(len(home["pf"]["builds"]), 5)
        self.assertNotIn("蓝色封蜡", encode(home))
        before = self.db.read_bytes()
        key = self.request(stand, API, dict(DEMO, seats=[None, "demo"], pin=home["pf"]["versions"]))["id"]
        path = API + "?id=" + key
        start = self.advance(board, key, "prepare", 1)
        self.assertEqual(start, self.request(stand, path + "&reveal=1"))
        self.assertEqual(list(start["game"]["pf"]["details"]), ["p1"])
        self.assertFalse(start["game"]["revealed"])
        for forged in ({"choice": "strike", "target": "p2"}, {"choice": "arc", "damage": 200},
                       {"choice": "strike", "rolls": [20]}, {"choice": "strike", "ruleset_version": "old"},
                       {"choice": "barrage.4"}, {"text": "自己回血一百点"}):
            self.request(stand, API, dict(action="act", id=key, rev=start["rev"], **forged), status=400)
        self.assertEqual(start, self.request(board, path))
        lookup = dict(action="lookup_rule", id=key, query="侦测魔法")
        items = self.request(stand, API, lookup)["results"]
        self.assertEqual({r["kind"] for r in items}, {"action", "spell"})
        self.assertNotEqual(items[0]["stable_id"], items[1]["stable_id"])
        self.assertEqual(self.request(board, API, dict(lookup, query="蓝色封蜡"))["results"], [])
        browse = dict(action="lookup_lore", id=key, query="蓝色封蜡")
        found = self.request(board, API, browse)
        self.assertNotIn("蓝色封蜡", encode(found))
        self.assertNotIn("timers", encode(found))
        self.request(stand, API, dict(browse, gm=True), status=400)
        self.assertIn("阿布萨洛姆", encode(self.request(stand, API, dict(browse, query="Absalom"))))
        ranked = self.request(stand, API, dict(lookup, query="", kind="spell",
                              filters=dict(rank=1, tradition="arcane", spell_class="spell")))
        self.assertIn("Force Barrage", [r["name"] for r in ranked["results"]])
        self.request(board, API, dict(lookup, filters={"remaster": False}), status=400)
        self.assertEqual(start, self.request(stand, path))
        after = self.advance(stand, key, "act", start["rev"], choice="barrage.2", request_id="receipt-01")
        self.assertEqual(after, self.request(board, path))
        pf = after["game"]["pf"]
        self.assertEqual((pf["combat"]["actions"], pf["details"]["p1"]["slots"]), (1, 2))
        self.assertEqual(len(after["game"]["history"][-1]["event"]["rolls"]), 2)
        self.assertEqual(pf["evidence"][0]["name"], "Force Barrage")
        self.assertGreater(len(encode(pf["evidence"][0])), 320)
        for rev in (start["rev"], after["rev"]):
            self.request(board, API, dict(id=key, action="act", rev=rev, choice="strike",
                                          request_id="receipt-01"), status=400)
        self.assertEqual(after, self.request(stand, path))
        self.assertEqual(before, self.db.read_bytes())

    def test_preview_does_not_save_and_custom_choices_survive_reopening(self):
        http = self.local(standalone=True)
        config = self.request(http, API)["pf"]["builds"][0]["options"]
        build = dict(config, training="speaker", weapon="club", attack="projectile", prepared="armor")
        command = dict(action="preview_build", build=build)
        preview = self.request(http, API, command)
        self.assertIn("performance", preview["skills"])
        self.assertIn("秘法护甲", preview["spells"])
        self.request(http, API, dict(command, build=dict(build, hp=100)), status=400)
        self.request(http, API, dict(command, path="../"), status=400)
        self.assertFalse(self.request(http, API)["archives"])
        key = self.request(http, API, dict(DEMO, seats=[None], builds=[build]))["id"]
        after = self.advance(http, key, "prepare", 1)
        self.assertEqual(after, self.request(self.local(), API + "?id=" + key))
        pf = after["game"]["pf"]
        card = pf["details"]["p1"]
        for k in ("attributes", "hp", "skills", "ac", "attack", "will", "spell_dc", "prepared_names"):
            self.assertEqual(card[k], preview[k])
        intents = {move["id"] for move in pf["choices"]}
        self.assertTrue({"armor", "projectile"} <= intents)
        self.assertNotIn("arc", intents)

    def test_lookup_has_no_path_scope_secret_or_edition_override(self):
        http = self.local(standalone=True)
        key = self.request(http, API, DEMO)["id"]
        base = dict(action="lookup_rule", id=key, query="Force Barrage")
        path = API + "?id=" + key
        public = self.request(http, path)
        private = self.request(http, path + "&reveal=1")
        self.assertFalse(public["game"]["pf"]["personal"])
        self.assertIn("蓝色封蜡", encode(private["game"]["pf"]["personal"]))
        self.assertEqual(private["game"]["worldbook"], public["game"]["worldbook"])
        legacy = next(r for hit in public["game"]["worldbook"] for r in hit["references"] if not r["edition"])
        ref = dict(base, query=legacy["stable_id"])
        self.request(http, API, ref, status=400)
        self.assertFalse(self.request(http, API, dict(ref, reference=True))["results"][0]["remaster"])
        for extra in (dict(query=None), dict(query="a"*101), dict(query={}), dict(visibility="gm"),
                      dict(kind="' or 1=1"), dict(reveal=True), dict(edition="legacy"), dict(path="../"),
                      dict(reference=1), dict(reference=True), dict(limit=100), dict(sql="select * from world")):
            self.request(http, API, dict(base, **extra), status=400)
        self.request(http, API, base, headers={"Origin": "https://other.invalid"}, status=403)
        for path_ in ("/pf_sources/harbor.json", "/pf_data/core.json", "/pf_rules.py", "/golarion.sqlite3"):
            self.request(http, path_, status=404)
        self.assertEqual(self.request(http, path), public)
        classic = self.request(http, API, fixtures.DEMO)["id"]
        self.request(http, API, dict(base, id=classic), status=400)


if __name__ == "__main__":
    unittest.main()
