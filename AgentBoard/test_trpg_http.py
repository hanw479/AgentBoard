"""Loopback-only integration tests for the board, campaign host and guest listener."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from ipaddress import ip_network
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

from board import encode
from online import Guests, PlayerHandler, token
from server import CampaignHost, Handler, Workspace


API = "/api/campaign"
GET = object()
DEMO = dict(action="create", title="测试用雾灯列车", story="train", mode="demo",
            gm="demo", seats=["demo", "demo"], rounds=1)
ASSETS = {"/trpg": "text/html", "/trpg.js": "text/javascript", "/trpg.css": "text/css",
          "/trpg.svg": "image/svg+xml"}
BOOK_FILES = ("/trpg_library/catalog.json", "/trpg_library/public/flood.json",
              "/trpg_library/private/flood.json", "/trpg_library/private/references.json")
PRIVATE = "local-only-profile-test-marker"


class CampaignHTTPTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.db = root / "临时桌游 & 测试.db"
        self.profiles = root / "fixture.json"
        self.profiles.write_text(encode({
            "Alpha": dict(provider="openai", connection="local", model="fixture", name="主持", instructions=PRIVATE, task_tools=[]),
            "Beta": dict(provider="openai", connection="other", model="fixture", name="玩家", task_tools=[]),
            "off": dict(provider="openai", connection="local", model="fixture", name="未启用", enabled=False, task_tools=[]),
        }), encoding="utf-8")
        self.before_profiles = self.profiles.read_bytes()
        self.blocked = []
        for name in ("trpg.trpg_model.invoke", "game_service.model_for", "server.model_for",
                     "online.Online.launch", "subprocess.Popen"):
            blocker = patch(name, side_effect=AssertionError("unexpected external call: " + name))
            self.blocked.append(blocker.start())
            self.addCleanup(blocker.stop)
        # Keep the regular game stationary while the separate demo actually runs.
        worker = patch("game_service.Games.start")
        worker.start()
        self.addCleanup(worker.stop)

    def tearDown(self):
        self.assertEqual(self.profiles.read_bytes(), self.before_profiles)
        for call in self.blocked:
            call.assert_not_called()

    def serve(self, http):
        self.addCleanup(http.server_close)
        worker = Thread(target=http.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(http.shutdown)
        return http

    def local(self, standalone=False):
        host = (CampaignHost if standalone else Workspace)(self.db, self.profiles)
        host.campaigns[API].demo_delay = 0
        self.addCleanup(host.campaigns[API].shutdown)
        http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        http.workspace = host
        return self.serve(http)

    def request(self, http, path, data=GET, *, status=200, headers=None, mime="application/json"):
        request_headers = {}
        body = None
        if data is not GET:
            body = data if isinstance(data, bytes) else encode(data).encode("utf-8")
            request_headers = {"Origin": f"http://127.0.0.1:{http.server_port}",
                               "Content-Type": "application/json; charset=utf-8"}
        request_headers.update(headers or {})
        conn = HTTPConnection("127.0.0.1", http.server_port, timeout=5)
        try:
            conn.request("GET" if data is GET else "POST", path, body,
                         {k: v for k, v in request_headers.items() if v is not None})
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.status, status, (path, raw[:160]))
            self.assertEqual(response.headers.get_content_type(), mime)
            self.assertNotIn("Access-Control-Allow-Origin", response.headers)
            self.assertNotIn(PRIVATE.encode(), raw)
            if hasattr(http, "workspace"):
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            return json.loads(raw) if mime == "application/json" else raw
        finally:
            conn.close()

    def create(self, http, **changes):
        result = self.request(http, API, dict(DEMO, **changes))
        self.assertEqual(set(result), {"id"})
        self.assertRegex(result["id"], r"^[a-f0-9]{32}$")
        return result["id"]

    def advance(self, http, key, action, rev, **extra):
        job = self.request(http, API, dict(id=key, action=action, rev=rev, **extra))
        self.assertEqual(job["id"], key)
        self.assertTrue(job["job"])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = self.request(http, API + "?id=" + key)
            if not state["job"]:
                self.assertEqual(state["error"], "")
                self.assertFalse(state["running"])
                return state
            time.sleep(.01)
        self.fail("local campaign job did not finish")

    def test_board_games_and_campaigns_can_progress_independently(self):
        http = self.local()
        games = self.request(http, "/api/game")
        lobby = self.request(http, API)
        page = self.request(http, "/", mime="text/html").decode()
        self.assertNotIn('content="classic"', page)
        for name in ("beacon", "usage", "maintenance"):
            for suffix in ("js", "css"):
                self.assertEqual(page.count(f'"/{name}.{suffix}"'), 1)
        self.assertFalse(lobby["standalone"])
        self.assertEqual(lobby["agents"], ["Alpha", "Beta"])
        self.assertEqual(lobby["archives"], [])
        self.assertEqual(lobby["game"], next(g for g in self.request(http, "/api/game-catalog")["campaigns"] if g["key"] == "trpg"))
        self.assertEqual(lobby["game"]["mode"], "campaign")
        self.assertEqual(games["rooms"], [])
        self.assertIn("/trpg.js", self.request(http, "/trpg", mime="text/html").decode())
        new = dict(agent="Alpha", action="new", seats=["Beta"]*9)
        self.request(http, "/api/game", dict(new, game_type="trpg"), status=400)
        self.request(http, "/api/game", new, status=400)
        old = self.request(http, "/api/game", dict(new, game_type="millions", seats=[None, "Beta", "Alpha"]))
        self.request(http, "/api/game", dict(old, agent="Alpha", action="finish"))
        current = self.request(http, "/api/game", dict(new, game_type="beacon",
                                                       seats=[None, {"agent":"Alpha"}, {"agent":"Beta"}]))
        self.assertNotEqual(current, old)
        old_path = "/api/game?room=" + str(old["room"])
        old_room = self.request(http, old_path)
        self.assertEqual(old_room["game"]["status"], "ended")
        live_room = self.request(http, "/api/game")
        self.assertEqual(live_room["game"]["status"], "playing")
        board_bytes = self.db.read_bytes()
        key = self.create(http)
        final = self.advance(http, key, "run", 1)
        self.assertEqual(final["game"]["task"], "ended")
        self.assertEqual(self.request(http, old_path), old_room)
        self.assertEqual(self.request(http, "/api/game"), live_room)
        self.assertEqual(self.db.read_bytes(), board_bytes)
        self.request(http, "/api/game", dict(current, agent="Alpha", action="pause"))
        self.assertEqual(self.request(http, API + "?id=" + key), final)

    def test_writes_require_loopback_host_same_origin_and_json(self):
        for standalone in (False, True):
            http = self.local(standalone)
            for headers in ({"Host": "localhost"}, {"Origin": None}, {"Origin": "null"},
                            {"Origin": "https://other.invalid"}, {"Origin": "http://127.0.0.1:1"},
                            {"Content-Type": "text/plain"}):
                with self.subTest(standalone=standalone, headers=headers):
                    error = self.request(http, API, DEMO, headers=headers, status=403)
                    self.assertEqual(set(error), {"error"})
            self.request(http, API, headers={"Host": "other.invalid"}, status=403)
            self.assertEqual(self.request(http, API)["archives"], [])

    def test_bad_requests_and_get_parameters_never_advance_a_campaign(self):
        http = self.local()
        for body in (b"", b"{", b"\xff", [], None, {}, dict(DEMO, rounds=True),
                     dict(DEMO, seats=[None, None]), dict(DEMO, story="custom"),
                     dict(DEMO, mode="ai", gm="off", seats=["Beta"])):
            with self.subTest(body=body):
                self.assertIn("error", self.request(http, API, body, status=400))
        for key in ("not-an-id", "..%2Ffixture.json", "f"*32):
            error = self.request(http, API + "?id=" + key, status=400)
            self.assertNotIn(str(self.db.parent), str(error))
        self.assertFalse(self.request(http, API)["archives"])
        key = self.create(http)
        url = API + "?id=" + key
        start = self.request(http, url)
        self.assertEqual((start["rev"], start["game"]["task"]), (1, "character"))
        self.assertEqual(self.request(http, url + "&action=run&rev=1"), start)
        for command in (dict(action="run", rev=2), dict(action="run", rev=True),
                        dict(action="act", rev=1, text="跳过开场"), dict(action="delete", rev=1),
                        dict(action="fork", rev=1, checkpoint=99)):
            with self.subTest(command=command):
                self.request(http, API, dict(command, id=key), status=400)
        self.assertEqual(self.request(http, url), start)

    def test_unfinished_ai_adventure_is_private_until_explicit_host_reveal(self):
        http = self.local()
        key = self.create(http)
        url = API + "?id=" + key
        ordinary = self.advance(http, key, "prepare", 1)
        game = ordinary["game"]
        self.assertEqual((game["task"], game["owner"], game["revealed"]), ("act", 0, False))
        self.assertEqual((game["truth"], game["missions"]), ("", []))
        self.assertFalse({"goals", "achieved", "hero", "seed", "pending"} & game.keys())
        for query in ("&god=1", "&reveal=true", "&reveal=0"):
            self.assertEqual(self.request(http, url + query), ordinary)
        self.request(http, API, dict(action="mark", id=key, rev=ordinary["rev"], label="出发前"))
        marked = self.request(http, url)
        self.assertEqual(marked["game"], game)
        self.assertEqual(marked["checkpoints"][0]["label"], "出发前")
        full = self.request(http, url + "&reveal=1")["game"]
        self.assertTrue(full["revealed"])
        self.assertTrue(full["truth"])
        self.assertEqual(len(full["missions"]), 2)
        self.assertEqual(self.request(http, url), marked)
        index = self.request(http, API + "?reveal=1")
        self.assertEqual([a["id"] for a in index["archives"]], [key])
        self.assertFalse({"history", "cards", "missions", "truth", "body"} & index["archives"][0].keys())
        for hidden in (full["truth"], *(m["goal"] for m in full["missions"])):
            self.assertNotIn(hidden, encode([marked, index]))

    def test_human_seat_cannot_reveal_other_goals_or_submit_an_action_twice(self):
        http = self.local()
        key = self.create(http, seats=[None, "demo"])
        url = API + "?id=" + key
        waiting = self.advance(http, key, "run", 1)
        game = waiting["game"]
        self.assertEqual((game["task"], game["owner"], game["actor"]), ("human", 1, 1))
        self.assertEqual([m["seat"] for m in game["missions"]], [1])
        self.assertFalse(game["truth"])
        self.assertEqual(self.request(http, url + "&reveal=1"), waiting)
        self.request(http, API, dict(action="run", id=key, rev=waiting["rev"]), status=400)
        text = "我查看车窗上的划痕。"
        acted = self.advance(http, key, "act", waiting["rev"], text=text)
        self.assertEqual(acted["game"]["turn"], 1)
        self.assertEqual(acted["game"]["history"][-2]["text"], text)
        self.request(http, API, dict(id=key, rev=waiting["rev"], action="act", text=text), status=400)
        self.assertEqual(self.request(http, url + "&reveal=1"), acted)
        final = self.advance(http, key, "run", acted["rev"])["game"]
        self.assertEqual(final["task"], "ended")
        self.assertTrue(final["revealed"])
        self.assertEqual(len(final["missions"]), 2)
        self.assertEqual(final["missions"][0]["goal"], game["missions"][0]["goal"])
        self.assertEqual(sum(event["text"] == text for event in final["history"]), 1)
        self.assertNotIn(final["truth"], encode([waiting, acted]))
        self.assertNotIn(final["missions"][1]["goal"], encode([waiting, acted]))

    def test_standalone_chooses_an_unused_loopback_port_and_announces_the_bound_url(self):
        import server
        seen = []

        def capture(http):
            address, port = http.server_address
            self.assertEqual(address, "127.0.0.1")
            self.assertGreater(port, 0)
            self.assertIsInstance(http.workspace, CampaignHost)
            seen.append(f"http://127.0.0.1:{port}/trpg")

        args = ["server.py", "--campaigns-only", "--db", str(self.db)]
        with (patch("sys.argv", args), patch.object(server.ThreadingHTTPServer, "serve_forever", capture),
              patch.object(server, "print", create=True) as output, patch("server.Workspace") as workspace):
            server.main()
        workspace.assert_not_called()
        self.assertEqual(len(seen), 1)
        self.assertIn(seen[0], output.call_args.args[0])
        self.assertFalse(self.db.exists())

    def test_book_files_are_not_static_assets_and_catalog_is_public_metadata_only(self):
        import trpg_lore
        example = trpg_lore.private("flood")["opening_example_six_seats"]
        for standalone in (False, True):
            http = self.local(standalone)
            for path in BOOK_FILES:
                self.request(http, path, status=404)
            info = self.request(http, API)
            self.assertEqual(len(info["worldbooks"]), 10)
            self.assertEqual(len(info["stories"]), 11)
            for field, line in example.items():
                if field != "scene":
                    self.assertNotIn(line, encode(info))

    def test_standalone_exposes_only_campaign_assets_and_api_without_a_board_database(self):
        http = self.local(standalone=True)
        self.assertFalse(self.db.exists())
        lobby = self.request(http, API)
        self.assertTrue(lobby["standalone"])
        self.assertFalse({"rooms", "online", "profiles", "messages", "team"} & lobby.keys())
        for path, mime in ASSETS.items():
            with self.subTest(asset=path):
                self.assertTrue(self.request(http, path, mime=mime))
        for path in ("/", "/app.js", "/games.js", "/online.js", "/wolf/dragon01.jpg",
                     "/millions/m_dragon01.jpg", "/api/game", "/api/cast", "/api/state",
                     "/api/events", "/api/stream", "/api/avatar", "/api/campaign/extra",
                     "/trpg/../app.js", "/fixture.json", "/api/afterparty", "/ap_host.js", "/ap_panel.css"):
            with self.subTest(path=path):
                self.request(http, path, status=404)
        for path in ("/api/game", "/api/room", "/api/online", "/api/settings", "/api/send", "/trpg.js",
                     "/api/afterparty", "/api/bonds"):
            self.request(http, path, dict(agent="Alpha", action="new"), status=404)
        key = self.create(http)
        self.assertEqual(self.advance(http, key, "prepare", 1)["game"]["task"], "act")
        self.assertEqual(self.request(http, API)["archives"][0]["id"], key)
        self.assertFalse(self.db.exists())

    def test_two_local_hosts_share_committed_campaigns_but_not_write_origins(self):
        board = self.local()
        independent = self.local(standalone=True)
        board_bytes = self.db.read_bytes()
        key = self.create(board)
        url = API + "?id=" + key
        initial = self.request(board, url)
        self.assertEqual(self.request(independent, url), initial)
        prepare = dict(action="prepare", id=key, rev=initial["rev"])
        for source, target in ((board, independent), (independent, board)):
            origin = f"http://127.0.0.1:{source.server_port}"
            self.request(target, API, prepare, headers={"Origin": origin}, status=403)
        self.assertEqual(self.request(board, url), initial)
        new = self.advance(independent, key, "prepare", initial["rev"])
        self.assertEqual(self.request(board, url), new)
        self.request(board, API, prepare, status=400)
        self.assertEqual(self.request(independent, url), new)
        self.assertEqual(self.db.read_bytes(), board_bytes)

    def test_valid_guest_session_has_no_campaign_routes_or_visibility(self):
        host = self.local()
        key = self.create(host)
        before = self.advance(host, key, "prepare", 1)
        gateway = host.workspace.online
        guest = Guests(("127.0.0.1", 0), PlayerHandler)
        guest.network = ip_network("127.0.0.1/32")
        guest.gateway = gateway
        guest.check = "local-fixture"
        gateway.http = guest
        gateway.origin = f"http://127.0.0.1:{guest.server_port}"
        gateway.phase = "ready"
        gateway.invite = token()
        self.serve(guest)
        self.assertEqual(self.request(guest, "/ping")["check"], guest.check)
        joined = self.request(guest, "/join", dict(name="测试访客", invite=gateway.invite))
        auth = {"X-Seat": joined["session"]}
        self.assertTrue(auth["X-Seat"])
        url = API + "?id=" + key + "&reveal=1"
        for path in (*ASSETS, *BOOK_FILES, API, url, "/api/game", "/api/game-catalog"):
            with self.subTest(path=path):
                self.assertEqual(self.request(guest, path, headers=auth, status=404), {})
        self.request(guest, API, DEMO, headers=auth, status=404)
        self.request(guest, API, dict(action="run", id=key, rev=before["rev"]), headers=auth, status=404)
        poll = self.request(guest, "/poll", dict(id=key, reveal=1), headers=auth)
        self.assertIsNone(poll["game"])
        self.assertNotIn(key, encode([joined, poll]))
        self.assertNotIn(DEMO["title"], encode([joined, poll]))
        self.assertEqual(self.request(host, API + "?id=" + key), before)
        self.assertEqual(len(self.request(host, API)["archives"]), 1)
