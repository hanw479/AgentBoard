"""End-to-end tests on a private loopback workspace. Never launch a real model."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from board import encode
from server import FILES, Handler, Workspace


class WorkspaceRoutes(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        p = root / "profiles.json"
        p.write_text(encode({k: dict(name=k, task_tools=["create"]) for k in ("Alpha", "Beta")}), "utf8")
        self.workspace = Workspace(root / "project.db", p)
        h = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = h.server_port
        h.workspace = self.workspace
        threading.Thread(target=h.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()
        self.addCleanup(h.server_close)
        self.addCleanup(h.shutdown)

    def request(self, path, body=None, status=200, *, origin=None):
        c = HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            h = {"Content-Type": "application/json", "Origin": origin or f"http://127.0.0.1:{self.port}"}
            c.request("GET" if body is None else "POST", "/api/"+path,
                      None if body is None else encode(body).encode(), h)
            r = c.getresponse()
            self.assertEqual(r.status, status, path)
            return json.loads(r.read())
        finally:
            c.close()

    def add_chat(self, count=1):
        with self.workspace.conn() as c:
            chat = c.execute("INSERT INTO conversations(agent,title) VALUES('Alpha','fixture')").lastrowid
            c.executemany("INSERT INTO messages(chat,role,body) VALUES(?,'user',?)",
                          ((chat, '消息'+str(i)) for i in range(count)))
        return chat

    def test_only_the_internal_room_transaction_can_start_an_interview(self):
        with patch.object(self.workspace.room, "change") as room:
            for override in ({"action":"interview"}, {"transaction":True}, {"interview":{}},
                             {"guest":"Beta"}, {"source":{"room":1}}):
                self.request("room", dict({"action":"start", "agent":"Alpha"}, **override), status=400)
            room.assert_not_called()

    def test_state_page_and_delta_are_scoped_to_the_owner(self):
        chat = self.add_chat(175)
        path = f'state?agent=Alpha&view=chat&chat={chat}'
        first = self.request(path)
        self.assertEqual(len(first["items"]), 80)
        self.assertEqual(first["items"][0]["body"], "消息95")
        same = self.request(path + "&" + urlencode({"after":175,"version":first["version"]}))
        self.assertTrue(same["same"])
        self.assertFalse({"items","chats","agents"} & same.keys())
        with self.workspace.conn() as c:
            c.execute("INSERT INTO messages(chat,role,body) VALUES(?,'user','新增消息')", (chat,))
        older = self.request(path + "&before=96")
        delta = self.request(path + "&after=175")
        self.assertEqual(older["items"][-1]["body"], "消息94")
        self.assertEqual([m["body"] for m in delta["items"]], ["新增消息"])
        self.assertEqual(len(self.request(path + "&full=1")["items"]), 176)
        for args in ("full=1", "after=3", "before=70"):
            self.request(path.replace('Alpha', 'Beta') + "&" + args, status=400)
        for args in ("before=-2", "after=-1", "full=maybe"):
            self.request(path + "&" + args, status=400)

    def test_stream_rejects_another_members_chat(self):
        chat = self.add_chat()
        self.request(f"stream?view=chat&agent=Beta&chat={chat}", status=400)

    def test_backup_api_only_operates_on_local_backup_ids(self):
        self.add_chat(3)
        create = {"agent":"Alpha", "action":"create"}
        self.request("backup", create, status=403, origin="https://other.example")
        self.request("backup", dict(create, path=str(self.root / "elsewhere")), status=400)
        data = self.request("backup", create)
        self.assertTrue(data["verified"])
        self.assertIn(data["id"], self.request("backup")["backups"])
        trial = {"agent":"Alpha", "action":"trial", "id":data["id"]}
        result = self.request("backup", trial)
        self.assertTrue(result["verified"])
        self.assertNotIn(str(self.root), str(result))
        self.request("backup", dict(trial, id="../"), status=400)
        self.request("backup", dict(trial, action="restore"), status=400)
        with self.workspace.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM messages").fetchone()[0], 3)
        self.assertFalse((self.root / "elsewhere").exists())

    def test_send_can_be_retried_after_an_unconfirmed_http_response(self):
        class FakeModel:
            calls = 0
            def __call__(self, messages, tools):
                self.calls += 1
                if self.calls == 1:
                    return dict(name="create", arguments={"goal":"只创建一次"})
                return dict(name="finish", arguments={"answer":"已添加","progress":"已保存","next_step":"核对"})

        model = FakeModel()
        command = dict(agent="Alpha", chat=0, text="添加任务", request_id="a"*32)
        with patch("server.model_for", return_value=model):
            first = self.request("send", command)
            stop = time.monotonic()+3
            while self.workspace.running and time.monotonic()<stop:
                time.sleep(.01)
            self.assertFalse(self.workspace.running)
            self.assertEqual(self.request("send", command)["chat"], first["chat"])
            self.request("send", dict(command, text="篡改"), status=400)
        self.assertEqual(model.calls, 2)
        self.assertEqual(len(self.workspace.state("Alpha", 0, "tasks")["items"]),1)
        state = self.request(f'state?view=chat&chat={first["chat"]}&agent=Alpha')
        self.assertEqual(len(state["items"]), 2)
        receipt = state["items"][0]["turn"]
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["id"], "a"*32)
        self.assertEqual(receipt["operations"][0]["name"], "create")

    def test_catalog_uses_only_enabled_cards_without_provider_or_personality(self):
        self.assertTrue(all(not game["players"] for game in self.request("game-catalog")["games"]))
        profiles = self.workspace.config()
        for card in profiles.values():
            card.update(provider="openai", connection="fixture", model="offline", role="不能传给目录")
        profiles["off"] = dict(profiles["Beta"], enabled=False)
        self.workspace._store(profiles)
        groups = self.request("game-catalog")["games"]
        self.assertEqual([g["key"] for g in groups], ["wolf","millions","beacon"])
        for game in groups:
            self.assertEqual(set(game), {"key","name","default","sizes","review","skippable","players"})
            self.assertEqual(game["players"], [
                dict(id=k, name=k, enabled=True, avatar="") for k in ("Alpha", "Beta")])
        with patch("game_service.Games.start"):
            data = dict(action="new", game_type="beacon", current=0, request_id="duplicate",
                        seats=[None, dict(agent="Alpha"), dict(agent="Beta")])
            for key in ("instances", "lesson", "persona"):
                self.assertIn("刷新", self.request("game", {**data, key:[]}, status=400)["error"])
            self.assertEqual(self.request("game", data), {"room":1})
            self.assertEqual(self.request("game", data), {"room":1})
            self.request("game", dict(data, social=True), status=400)
        with self.workspace.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM wolf_rooms").fetchone()[0], 1)

    def test_afterparty_is_a_local_post_only_with_no_client_supplied_actor(self):
        state = self.request("state?agent=Alpha&view=afterparty")
        self.assertEqual(set(state), {"agents", "agent", "revision", "tableSizes"})
        self.assertEqual(state["agents"]["Alpha"], {"name":"Alpha", "enabled":True, "tableEligible":False})
        games = self.request("game-catalog")["games"]
        self.assertEqual(state["tableSizes"], {g["key"]:g["sizes"] for g in games})
        self.request("afterparty", status=404)
        data = dict(action="feed.post", request_id="owner-post-1", payload=dict(body="补光还差一点。"))
        self.request("afterparty", data, status=403, origin="https://other.example")
        for size in (22000, 32000):
            too_long = dict(data, payload=dict(body="长"*size))
            self.assertEqual(self.request("afterparty", too_long, status=400), {"error":"请求长度无效"})
        for fake in ({"agent":"Alpha"}, {"actor":"Alpha"}, {"is_host":True}, {"witnesses":["Alpha"]}):
            self.assertFalse(self.request("afterparty", dict(data, **fake))["ok"])
        self.assertEqual(self.request("afterparty", {"action":"feed.list"})["data"]["items"], [])
        post = self.request("afterparty", data)["data"]
        self.assertGreater(self.request("state?agent=Alpha&view=afterparty")["revision"], state["revision"])
        self.assertTrue(self.request("afterparty", data)["data"]["replayed"])
        collision = self.request("afterparty", dict(data, payload={"body":"篡改"}))
        self.assertEqual(collision["error"]["code"], "duplicate")
        item, = self.request("afterparty", {"action":"feed.list"})["data"]["items"]
        self.assertEqual((item["id"], item["author"], item["body"]), (post["id"],"我","补光还差一点。"))
        self.assertFalse(item["generated"])

    def test_confirmation_under_a_superseded_automation_estimate_is_a_conflict(self):
        current = self.request("afterparty", dict(action="automation.status"))["data"]["rev"]
        self.request("afterparty", dict(action="automation.configure", expected_rev=current,
                    request_id="change-estimate", payload={"posts": False}))
        reply = self.request("bonds", dict(agent="Alpha", action="save", source="game", kind="event",
            origin=dict(room=1, round=1), body="未提交", automation_rev=current, request_id="confirm"), 409)
        self.assertIn("自动互动设置已变化", reply["error"])

    def test_earlier_events_keep_only_the_accepted_members_original_review_link(self):
        import game_review
        from board import save_note
        from game_archive import dump_table
        from public_rounds import personal_options
        from test_public_rounds import deal, play_round

        team = self.workspace.config()
        table = deal("beacon", ["Alpha", "Beta"])
        while table.status == "playing":
            play_round(table)
        table.skip_review()
        with self.workspace.conn() as c:
            room = c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                VALUES(2,'ended',?,?,'beacon')""", (table.result, dump_table(table))).lastrowid
            fact = personal_options(c, team, room, "Alpha")[1]
            game_review.record(c, room, "Alpha", fact, "先核对需要哪些资源")
            source = c.execute("SELECT CAST(data AS BLOB) FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0]
            game_review.seal(c, room, source)
            saved = game_review.confirm(c, team, dict(action="confirm_review", agent="Alpha", room=room,
                                                       rev=1, request_id="review-paged"))
            save_note(c, "Beta", saved["key"], "同名自记", "自记", 0, "self", "agent")
            save_note(c, "Alpha", saved["key"], "房主已修改", "房主", saved["rev"], "private", "user")
            for i in range(40):
                save_note(c, "Alpha", f"笔记{i}", "分页填充", "自记", 0, "self", "agent")
        first = self.request("events?agent=Alpha")
        self.assertTrue(first["more"])
        self.assertFalse(any("review_origin" in e for e in first["items"]))
        earlier, = self.request("events?agent=Alpha&before="+str(first["items"][-1]["id"]))["items"]
        self.assertEqual(earlier["review_origin"], dict(room=room, round=2, game_type="beacon"))
        self.assertNotIn("review_origin", self.request("events?agent=Beta")["items"][0])

    def test_retired_cast_routes_cannot_read_or_write_old_experience(self):
        for payload in (None, {"agent":"Alpha","instance":"old","action":"add","body":"请勿保存"}):
            error = self.request("cast?game_type=wolf", payload, status=410)["error"]
            self.assertIn("刷新", error)
        self.request("cast", {"agent":"Alpha"}, status=403, origin="https://other.example")

    def test_workspace_serves_its_assets_but_no_longer_serves_separate_game_portraits(self):
        def read(path, mime):
            c = HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                c.request("GET", path)
                r = c.getresponse()
                self.assertEqual(r.status, 200, path)
                self.assertEqual(r.headers.get_content_type(), mime, path)
                contents = r.read()
                self.assertTrue(contents, path)
                return contents
            finally:
                c.close()

        for path, (_, mime) in FILES.items():
            read(path, mime)
        html = read("/", "text/html")
        self.assertLess(html.index(b"/ap_reactions.js"), html.index(b"/ap_panel.js"))
        self.assertLess(html.index(b"/ap_panel.js"), html.index(b"/ap_host.js"))
        self.assertNotIn(b'castDialog', html)
        paths = [f"/{game}/{prefix}{series}{i:02}.jpg"
                 for game, prefix, count in (("wolf", "", 12), ("millions", "m_", 8), ("beacon", "b_", 6))
                 for series in ("dragon", "fish") for i in range(1, count+1)]
        self.assertEqual(len(paths), 52)
        for path in paths:
            c = HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                c.request("GET", path)
                r = c.getresponse()
                self.assertEqual(r.status, 404, path)
                self.assertEqual(r.headers.get_content_type(), "application/json", path)
                self.assertIn("error", json.loads(r.read()))
            finally:
                c.close()

    def test_only_existing_owner_can_undo_their_merge(self):
        for body in ({"action":"undo","agent":"Alpha","event":-1},
                     {"action":"forget","agent":"Alpha","event":1},
                     {"action":"undo","agent":"other","event":2},
                     {"action":"undo","agent":"Beta","event":345678}):
            self.request("events",body,status=400)
