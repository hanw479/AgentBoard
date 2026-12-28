"""Raw JSON upload is local-only. The two hosts share publications, never preview tickets."""
from contextlib import closing
from ipaddress import ip_network
from pathlib import Path
import shutil
import sqlite3
import unittest
from unittest.mock import patch

from board import encode
import lore_shelf
import test_trpg_http as fixtures
from test_lore_shelf import book, ref, sample

API = fixtures.API
UPLOAD = API + "/worldbook"


class BookHTTPTests(unittest.TestCase):
    Harness = fixtures.CampaignHTTPTests
    setUp = Harness.setUp
    tearDown = Harness.tearDown
    serve = Harness.serve
    local = Harness.local
    request = Harness.request
    advance = Harness.advance

    def add(self, http, body, *, title="新卷", shared=True):
        preview = self.request(http, UPLOAD, body)
        token = preview["token"]
        if shared:
            self.request(http, API, dict(action="book_preview", token=token, shared=True))
        return self.request(http, API, dict(action="book_import", token=token, title=title, shared=shared))["book"]

    def test_local_host_only_cancel_and_existing_limits(self):
        board, stand = self.local(), self.local(standalone=True)
        files = stand.workspace.campaigns[API].archive.folder
        before = self.db.read_bytes()
        for http in (board, stand):
            self.request(http, UPLOAD, status=404)
            for path, content in ((UPLOAD, sample()), (API, dict(action="book_list"))):
                for headers in ({"Origin": None}, {"Origin": "null"}, {"Origin": "https://other.invalid"},
                                {"Host": "localhost"}, {"Content-Type": "text/plain"}):
                    self.request(http, path, content, headers=headers, status=403)
            for raw in (b'{"entries":[], "entries":[]}', b"not JSON", b"[]", b'{"entries":"bad"}'):
                self.request(http, UPLOAD, raw, status=400)
            self.request(http, API, dict(action="book_preview", path="test.json"), status=400)
            self.request(http, API, dict(action="book_list", gm=True), status=400)
        staged = self.request(board, UPLOAD, sample())
        token = staged["token"]
        preview = dict(action="book_preview", token=token)
        self.request(stand, API, preview, status=400)
        self.request(board, API, dict(action="book_discard", token=token))
        self.request(board, API, preview, status=400)
        self.assertEqual(self.request(board, API, dict(action="book_list"))["books"], [])
        self.assertFalse((files / ".worldbooks").exists())
        raw = book(dict(key=["长廊"], content="跨过墙垛" * 6100, visibility="public"))
        self.assertGreater(len(raw), 64000)
        self.request(stand, API, raw, status=400)
        with patch.object(lore_shelf, "MAX_BYTES", 200):
            self.request(stand, UPLOAD, sample(), status=400)
        published = self.add(stand, raw, title="跨入口长文")
        self.assertEqual(self.request(board, API, dict(action="book_list"))["books"], [published])
        detail = self.request(board, API, dict(action="book_preview", detail=0, **ref(published)))
        self.assertEqual(detail["rows"][0]["text"], "跨过墙垛" * 6100)
        for source in ("/.worldbooks/shelf.sqlite3", "/lore_shelf.py", "/worldbook_snapshots"):
            self.request(stand, source, status=404)
        self.assertNotIn("跨入口长文", encode(self.request(board, API)))
        self.assertEqual(self.db.read_bytes(), before)

    def test_only_shelf_classic_public_private_stale_branches_and_recovery(self):
        board, stand = self.local(), self.local(standalone=True)
        host = stand.workspace.campaigns[API]
        before = self.db.read_bytes()
        primary = self.add(board, sample())
        notes = self.add(stand, book(
            dict(actor="p1", constant=True, content="琥珀匣里的白羽属于一席。"),
            dict(actor="p2", constant=True, content="二席背着装有紫沙的锦袋。"),
            dict(visibility="gm", constant=True, content="银线木偶由主持保管。")))
        selected = [ref(primary), ref(notes)]
        command = dict(fixtures.DEMO, books=[], seats=[None, "demo"], worldbooks=selected)
        key = self.request(stand, API, command)["id"]
        self.assertEqual(self.request(stand, API + "?id=" + key), self.request(board, API + "?id=" + key))
        initial = self.advance(board, key, "prepare", 1)
        self.assertIn("白羽", encode(initial["game"]["personal_lore"]))
        self.assertNotIn("白羽", encode(initial["game"]["worldbook"]))
        self.assertTrue(initial["game"]["books"])
        for hidden in ("紫沙", "银线木偶", "原编号", "未知扩展", "外部标题", "主持保管", "PRIVATE-PATH"):
            self.assertNotIn(hidden, encode(initial))
        self.assertEqual(self.request(stand, API + "?id=" + key + "&reveal=1"), initial)
        original = host.archive.path(key).read_bytes()
        result = self.request(board, API, dict(action="lookup_lore", id=key, query="旧码头"))
        self.assertEqual(len(result["worldbook"]), 1)
        self.assertIn("蓝旗", encode(result))
        self.assertNotIn("口令", encode(result))
        for entry in selected:
            self.request(board, API, dict(action="book_edit", remove=True, **entry))
        self.request(stand, API, command, status=400)
        self.assertEqual(host.archive.path(key).read_bytes(), original)
        self.assertEqual(self.request(stand, API + "?id=" + key), initial)
        for secret in ("二席背着装有紫沙的锦袋。", "银线木偶由主持保管。", "琥珀匣里的白羽属于一席。"):
            self.request(board, API, dict(action="act", id=key, rev=initial["rev"], text=secret), status=400)
        state = self.advance(stand, key, "act", initial["rev"], text="我去星渡看看旗杆。")
        self.assertIn("蓝旗", encode(state["game"]["worldbook"]))
        self.assertNotIn("水银", encode(state))
        self.request(board, API, dict(action="act", id=key, rev=initial["rev"], text="旧动作"), status=400)
        self.request(board, API, dict(action="mark", id=key, rev=state["rev"],
                                      label="琥珀匣里的白羽属于一席。"), status=400)
        self.request(board, API, dict(action="mark", id=key, rev=state["rev"], label="第一座桥"))
        original = host.archive.path(key).read_bytes()
        fork = dict(action="fork", id=key, rev=state["rev"], checkpoint=1)
        copied = self.request(stand, API, fork)["id"]
        self.assertEqual(self.request(board, API + "?id=" + copied)["game"],
                         dict(state["game"], title=state["game"]["title"] + " · 分支"))
        with closing(sqlite3.connect(host.archive.path(copied))) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM worldbook_snapshots").fetchone()[0], 2)
            body = db.execute("SELECT body FROM current").fetchone()[0]
            self.assertNotIn("银线木偶", body)
            db.execute("UPDATE worldbook_snapshots SET body=? WHERE position=0", (b"{}",))
        self.request(board, API + "?id=" + copied, status=400)
        self.assertEqual(host.archive.path(key).read_bytes(), original)
        self.assertEqual(self.db.read_bytes(), before)
        self.db = self.db.with_name("relocated.db")
        moved = Path(str(self.db) + ".campaigns")
        moved.mkdir()
        shutil.copy2(host.archive.path(key), moved / (key + ".sqlite3"))
        fresh, mini = self.local(), self.local(standalone=True)
        self.assertEqual(self.request(fresh, API, dict(action="book_list"))["books"], [])
        self.assertEqual(self.request(mini, API + "?id=" + key)["game"], state["game"])
        branch = self.request(fresh, API, fork)["id"]
        self.assertEqual(self.request(mini, API + "?id=" + branch)["game"],
                         dict(state["game"], title=state["game"]["title"] + " · 分支"))
        self.advance(mini, branch, "step", 1)
        self.assertEqual((moved / (key + ".sqlite3")).read_bytes(), original)

    def test_pf_snapshots_restore_on_a_second_host_without_the_shelf(self):
        board, stand = self.local(), self.local(standalone=True)
        entry = self.add(board, book(
            dict(content="绛色浮子连成水标。", key=["水标", "浮台"], sticky=1),
            dict(content="蓝织带只能给一号。", actor="p1", constant=True),
            dict(content="二号的瓶底有孔。", actor="p2", constant=True),
            dict(content="无潮灯由主持看管。", visibility="gm", constant=True)))
        create = dict(action="create", title="联验", story="harbor", mode="demo", ruleset_id="pf2e",
                      seats=[None, "demo"], gm="demo", builds=["scholar", "sentinel"], worldbooks=[ref(entry)])
        key = self.request(stand, API, create)["id"]
        self.request(board, API, dict(action="book_edit", **ref(entry), remove=True))
        state = self.advance(board, key, "prepare", 1)
        self.assertEqual(self.request(stand, API + "?id=" + key), state)
        self.assertIn("蓝织带", encode(state["game"]["pf"]["personal"]))
        self.assertNotIn("瓶底", encode(state))
        self.assertNotIn("无潮灯", encode(state))
        self.assertNotIn("shelf", state["game"]["pf"]["pin"])
        result = self.request(stand, API, dict(id=key, action="lookup_lore", query="水标"))
        self.assertIn("绛色浮子", encode(result))
        self.assertNotIn("蓝织带", encode(result))
        self.request(board, API, dict(id=key, action="mark", rev=state["rev"],
                                      label="蓝织带只能给一号。"), status=400)
        self.request(board, API, dict(id=key, action="mark", rev=state["rev"], label="浮台"))
        forked = self.request(stand, API, dict(id=key, action="fork", rev=state["rev"], checkpoint=1))["id"]
        self.assertEqual(self.request(board, API + "?id=" + forked)["game"],
                         dict(state["game"], title=state["game"]["title"] + " · 分支"))
        choice = state["game"]["pf"]["choices"][0]["id"]
        advanced = self.advance(board, forked, "act", 1, choice=choice, request_id="local-proof")
        self.assertEqual(advanced["game"]["turn"], 1)
        self.assertEqual(self.request(stand, API + "?id=" + key)["game"], state["game"])

    def test_guest_and_anonymous_endpoints_never_open_the_shelf(self):
        host = self.local()
        item = self.add(host, sample())
        gateway = host.workspace.online
        guest = fixtures.Guests(("127.0.0.1", 0), fixtures.PlayerHandler)
        guest.network = ip_network("127.0.0.1/32")
        guest.gateway, guest.check = gateway, "local-only"
        gateway.http, gateway.phase = guest, "ready"
        gateway.origin = f"http://127.0.0.1:{guest.server_port}"
        gateway.invite = fixtures.token()
        self.serve(guest)
        joined = self.request(guest, "/join", dict(name="访客", invite=gateway.invite))
        for headers in ({}, {"X-Seat": joined["session"]}):
            self.request(guest, UPLOAD, headers=headers, status=404)
            self.request(guest, UPLOAD, sample(), headers=headers, status=404)
            for action in (dict(action="book_list"), dict(action="book_preview", **ref(item)),
                           dict(action="book_edit", **ref(item), remove=True)):
                self.request(guest, API, action, headers=headers, status=404)
        self.assertEqual(self.request(host, API, dict(action="book_list"))["books"], [item])

    def test_wrong_revision_and_unknown_create_shapes_do_not_publish_campaigns(self):
        http = self.local(standalone=True)
        item = self.add(http, sample())
        self.request(http, API, dict(action="book_edit", active=False, **ref(item)))
        for selected in (None, False, [], [{}], ["book.json"], [ref(item)],
                         [dict(**ref(item), gm=True)], [dict(**ref(item), body={})]):
            self.request(http, API, dict(fixtures.DEMO, worldbooks=selected), status=400)
        self.assertFalse(self.request(http, API)["archives"])
        staged = self.request(http, UPLOAD, sample())
        self.assertTrue(staged["token"])
        service = http.workspace.campaigns[API]
        service.shutdown()
        self.assertFalse(service.shelf._drafts)
        self.request(http, UPLOAD, sample(), status=400)
        self.request(http, API, dict(action="book_list"), status=400)

    def test_recover_from_a_migrated_checkpoint_without_original_files_or_library(self):
        from test_pf_campaign import DEMO
        board = self.local()
        item = self.add(board, book(dict(key=["白鹭"], content="浅湾漂着鹅毛。"),
                                    dict(actor="p1", constant=True, content="此为船主的私人账簿。")))
        archive = board.workspace.campaigns[API].archive
        self.db = self.db.with_name("relocated.db")
        moved = Path(str(self.db) + ".campaigns")
        moved.mkdir()
        fresh, mini = self.local(), self.local(standalone=True)
        for options in (fixtures.DEMO, DEMO):
            command = dict(options, seats=[None, "demo"], worldbooks=[ref(item)])
            key = self.request(board, API, command)["id"]
            original = self.advance(board, key, "prepare", 1)
            self.request(board, API, dict(action="mark", id=key, rev=original["rev"], label="泊岸"))
            file = moved / (key + ".sqlite3")
            shutil.copy2(archive.path(key), file)
            with closing(sqlite3.connect(file)) as db, db:
                db.execute("UPDATE current SET body='{}'")
            damaged = file.read_bytes()
            home = self.request(fresh, API)
            point = next(r for r in home["recovery"] if r["id"] == key)["checkpoints"][0]
            self.assertEqual(point["label"], "泊岸")
            self.assertNotIn("私人账簿", encode(home))
            new = self.request(mini, API, dict(action="recover", id=key, rev=point["rev"],
                                               checkpoint=point["id"]))["id"]
            game = self.request(fresh, API + "?id=" + new)["game"]
            self.assertEqual(game, dict(original["game"], title=original["game"]["title"] + " · 恢复"))
            self.assertIn("鹅毛", encode(self.request(mini, API, dict(action="lookup_lore", id=new, query="白鹭"))))
            move = dict(choice="barrage.2") if "pf" in game else dict(text="我留意附近的船只。")
            self.assertEqual(self.advance(fresh, new, "act", 1, **move)["game"]["turn"], 1)
            self.assertEqual(file.read_bytes(), damaged)
        self.assertFalse((moved / ".worldbooks").exists())
