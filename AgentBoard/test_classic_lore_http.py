"""Classic World Info on both real HTTP entry points with local synthetic fixtures."""
import os
import unittest
from unittest.mock import patch

from board import encode
import test_trpg_http as fixtures

API = fixtures.API


class ClassicHTTPTests(unittest.TestCase):
    Harness = fixtures.CampaignHTTPTests
    setUp = Harness.setUp
    tearDown = Harness.tearDown
    serve = Harness.serve
    local = Harness.local
    request = Harness.request
    advance = Harness.advance

    def test_public_browse_two_hosts_private_views_and_stale_actions(self):
        board, stand = self.local(), self.local(standalone=True)
        before = self.db.read_bytes()
        book = self.db.with_name("synthetic.json")
        rows = [dict(key=["River Gate"], aliases=["河门"], content="门内有一条小船。", sticky=2),
                dict(scope="gm", key=["蓝印暗语"], content="河堤里藏着机关。"),
                dict(scope="character", actor="p1", constant=True, content="收好红色信笺。"),
                dict(scope="character", actor="p2", constant=True, content="留意蜡封筒。")]
        book.write_text(encode(dict(entries=rows, visibility="public")), encoding="utf8")
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=str(book)):
            host = stand.workspace.campaigns[API]
            home = self.request(board, API)
            self.assertTrue(home["classic"]["local_lore"])
            self.assertNotIn(str(book), encode(home))
            command = dict(fixtures.DEMO, story="flood", seats=[None, "demo"], local_lore=True)
            key = self.request(board, API, command)["id"]
            path = API + "?id=" + key
            first = self.advance(stand, key, "prepare", 1)
            self.assertEqual(first, self.request(board, path + "&reveal=1"))
            self.assertIn("红色信笺", encode(first["game"]["personal_lore"]))
            self.assertNotIn("红色信笺", encode(first["game"]["worldbook"]))
            original = host.archive.path(key).read_bytes()
            lookup = dict(id=key, action="lookup_lore", query="蓝印暗语")
            empty = self.request(board, API, lookup)
            self.assertEqual(empty["worldbook"], [])
            self.assertNotIn("蓝印暗语", encode(empty))
            for term in ("河门", "ＲＩＶＥＲ  ＧＡＴＥ"):
                result = self.request(stand, API, dict(lookup, query=term))
                self.assertEqual(result["worldbook"][0]["text"], rows[0]["content"])
                for hidden in ("红色信笺", "蜡封筒", "机关", "timers", "lineage", "synthetic.json"):
                    self.assertNotIn(hidden, encode(result))
            self.assertFalse(self.request(stand, API, dict(lookup, query="River Gates"))["worldbook"])
            for extra in (dict(gm=True), dict(reveal=True), dict(actor="p1"), dict(path="file.json"),
                          dict(visibility="gm"), dict(query=1), dict(query=""), dict(query="x"*101),
                          dict(action="lookup_rule"), dict(turn=60), dict(rev=first["rev"])):
                self.request(board, API, dict(lookup, **extra), status=400)
            self.request(stand, API, lookup, status=403, headers={"Origin": "https://other.invalid"})
            for raw in ("/synthetic.json", "/classic_lore.py", *fixtures.BOOK_FILES):
                self.request(stand, raw, status=404)
            self.assertEqual(self.request(board, path), first)
            self.assertEqual(host.archive.path(key).read_bytes(), original)
            advance = dict(action="act", id=key, rev=first["rev"])
            for private in rows[1:]:
                self.request(stand, API, dict(advance, text=private["content"]), status=400)
            self.assertEqual(first, self.request(board, path))
            after = self.advance(board, key, "act", first["rev"], text="我去河门察看路况。")
            self.request(stand, API, dict(advance, text="过期动作。"), status=400)
            self.assertEqual(self.request(stand, path), after)
            self.assertIn("门内有一条小船", encode(after))
            self.assertEqual(after["game"]["turn"], 1)
            self.assertTrue(after["game"]["history"][-1]["roll"])
            self.assertNotIn("蓝印暗语", encode(after))
            self.assertNotIn("蜡封筒", encode(after))
            self.assertNotIn("机关", encode(after))
            self.request(board, API, dict(id=key, rev=after["rev"], action="mark", label="河门"))
            saved = host.archive.path(key).read_bytes()
            fork = dict(id=key, rev=after["rev"], checkpoint=1, action="fork")
            self.request(stand, API, dict(fork, dynamic_lore=True), status=400)
            copy = self.request(stand, API, fork)["id"]
            new = self.request(board, API + "?id=" + copy)
            for field in ("lore", "worldbook", "personal_lore", "history"):
                self.assertEqual(new["game"][field], after["game"][field])
            self.assertEqual(host.archive.path(key).read_bytes(), saved)
            self.assertEqual(self.db.read_bytes(), before)

    def test_opt_in_and_reveal_cannot_grant_a_personal_or_gm_worldbook(self):
        with patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=""):
            http = self.local(standalone=True)
            self.assertFalse(self.request(http, API)["classic"]["local_lore"])
            for local in (True, 1, "file.json", {}, []):
                self.request(http, API, dict(fixtures.DEMO, local_lore=local), status=400)
            self.assertFalse(self.request(http, API)["archives"])
            path = self.db.with_name("scoped.json")
            path.write_text(encode(dict(entries=[dict(content="主持档案柜。", constant=True),
                                                 dict(actor="p1", content="一号的笔记。", constant=True)])),
                            encoding="utf8")
            os.environ["AGENTBOARD_CLASSIC_LORE"] = str(path)
            plain = self.request(http, API, fixtures.DEMO)["id"]
            self.request(http, API, dict(action="lookup_lore", id=plain, query="聊天"), status=400)
            key = self.request(http, API, dict(fixtures.DEMO, local_lore=True))["id"]
            start = self.advance(http, key, "prepare", 1)
            revealed = self.request(http, API + "?id=" + key + "&reveal=1")
            self.assertTrue(revealed["game"]["truth"])
            end = self.advance(http, key, "run", start["rev"])
            for item in (start, revealed, end):
                self.assertNotIn("personal_lore", item["game"])
                self.assertNotIn("主持档案柜", encode(item))
                self.assertNotIn("一号的笔记", encode(item))
