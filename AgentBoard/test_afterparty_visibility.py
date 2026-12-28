"""Follow private facts through real table, guest and afterparty boundaries on loopback."""
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from ipaddress import ip_network
import json
import threading
from unittest.mock import patch

from board import encode
from online import Guests, PlayerHandler, token
from server import Handler
from test_identity_migration import WorkspaceCase, move
import test_workspace_routes as routes


PRIVATE = "仅限私聊的芦苇暗号"
OPINION = "仅甲对乙的清溪印象"
GUEST_NOTE = "访客独记的海盐标记"
JUDGMENT = "仅甲和透视可见的白帆判断"
WOLVES = "狼队夜议松林标记"
BID = "你申报了鉴宝，已托管 2 百万。"
CONTRIBUTION = "你已选择校光"
RATINGS = {"Alpha": 4.635147, "Beta": 4.812739}
SCORES = tuple(map(str, RATINGS.values()))
PERSONAL = (PRIVATE, OPINION, "私聊笔记", *SCORES)
TABLE = (WOLVES, BID, CONTRIBUTION, JUDGMENT, GUEST_NOTE, "本局私记")


class AfterpartyVisibility(WorkspaceCase):
    request = routes.WorkspaceRoutes.request

    def setUp(self):
        super().setUp()
        host = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        host.workspace = self.ws
        self.port = host.server_port
        self.serve(host)
        online = self.ws.online
        guest = online.http = Guests(("127.0.0.1", 0), PlayerHandler)
        guest.network = ip_network("127.0.0.1/32")
        guest.gateway = online
        guest.check = token()
        online.origin = f"http://127.0.0.1:{guest.server_port}"
        online.phase, online.invite = "ready", token()
        self.serve(guest)
        self.session = ""
        self.session = self.guest("/join", dict(name="访客", invite=online.invite))["session"]
        self.seat = "guest:" + online.sessions[self.session]

    def serve(self, http):
        thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

    def guest(self, path, body=None, status=200):
        online = self.ws.online
        with closing(HTTPConnection("127.0.0.1", online.http.server_port, timeout=4)) as client:
            headers = {"Origin": online.origin, "Content-Type": "application/json", "X-Seat": self.session}
            client.request("GET" if body is None else "POST", path,
                           None if body is None else encode(body).encode(), headers)
            response = client.getresponse()
            self.assertEqual(response.status, status, path)
            raw = response.read().decode()
            result = raw if body is None else json.loads(raw)
            self.excludes(result, *PERSONAL, JUDGMENT, "本局私记")
            return result

    def api(self, action, **args):
        result = self.request("afterparty", dict(action=action, **args))
        self.assertTrue(result["ok"], result)
        return result["data"]

    def excludes(self, data, *markers):
        text = encode(data)
        for marker in markers:
            self.assertNotIn(marker, text, f"Unexpected private marker: {marker}")

    def answer(self, r):
        if r.tools == ["rate_interest"]:
            return dict(name="rate_interest", arguments=dict(motivation=RATINGS[r.agent]))
        if r.tools == ["share"]:
            return dict(name="share", arguments=dict(body="桌后回顾标记" + str(len(self.calls))))
        reply = super().answer(r)
        if r.tools == ["play"] and r.agent == "Alpha":
            op, args = r.data["action"]["op"], reply["arguments"]
            if op not in ("review", "award"):
                args["reads"] = [dict(target=2, suspicion=61, judgment=JUDGMENT)]
            if op == "plan":
                args["text"] = WOLVES
            elif op == "negotiate":
                # A withdrawn bid stays hidden even in the final public ledger.
                args["choice"] = "withdraw"
            elif op == "contribute":
                args["choice"] = "focus"
        return reply

    def prepare_conversations(self):
        topic = self.request("room", dict(action="send", agent="Alpha", members=["Alpha", "Beta"],
                                          mode="free", rounds=1, text="群聊公开锚点"))["topic"]
        self.wait_worker(self.ws.room)
        self.assertEqual({r.agent for r in self.calls if r.tools == ["rate_interest"]}, set(RATINGS))
        self.assertEqual([r.agent for r in self.calls if r.tools == ["speak"]], ["Beta", "Alpha"])
        self.excludes([r.text for r in self.calls], *PERSONAL)
        self.room_path = f"state?view=room&agent=Beta&chat={topic}"
        first = self.request(self.room_path)["items"][1]
        self.request("bonds", dict(agent="Alpha", action="save", kind="impression", source="room",
                                   peer="Beta", body=OPINION, origin=dict(topic=topic, line=first["id"])))
        done = threading.Event()
        reply = self.ws.reply

        def notify(*args):
            try:
                reply(*args)
            finally:
                done.set()

        with patch.object(self.ws, "reply", notify):
            chat = self.request("send", dict(agent="Alpha", chat=0, text=PRIVATE))["chat"]
            self.assertTrue(done.wait(5))
        owner = self.calls[-1]
        self.assertIn("finish", owner.tools)
        for marker in (PRIVATE, OPINION, "私聊笔记Alpha"):
            self.assertIn(marker, owner.text)
        self.excludes(owner.text, "私聊笔记Beta", *SCORES)
        self.chat_path = f"state?view=chat&chat={chat}&full=1&agent="
        current = self.api("automation.status")
        self.api("automation.configure", expected_rev=current["rev"], request_id="allow",
                 payload=dict(enabled=True))
        self.wait_worker(self.ws.afterparty)
        self.calls.clear()

    def check_view(self, kind, view, marker):
        # Wolf's complete log becomes public on reveal, never before it.
        if kind != "wolf" or not view["result"]:
            self.excludes(view, marker)
        alpha = view["players"][0]
        if kind == "millions":
            self.assertEqual((alpha["role"], alpha["bid"]), ("", None))
        if kind == "beacon":
            self.assertEqual(alpha["choice"], "")

    def check_table(self, kind, seats):
        room = self.request("game", dict(action="new", game_type=kind, seats=seats, social=True,
                                         random_leader=False))["room"]
        marker = dict(wolf=WOLVES, millions=BID, beacon=CONTRIBUTION)[kind]
        observed = False
        for turn in range(32):
            self.ws.games.loop()
            poll = self.guest("/poll", {})
            game = poll["game"]
            public = self.request("game")["game"]
            host = self.request("game?god=1")["game"]
            self.assertFalse(game["paused"], host["error"])
            self.excludes(host, *PERSONAL)
            self.excludes(public, GUEST_NOTE, *PERSONAL, JUDGMENT, "本局私记")
            self.check_view(kind, public, marker)
            self.check_view(kind, game, marker)
            if game["status"] == "ended":
                break
            if marker in encode(host):
                observed = True
                self.assertIn(JUDGMENT, encode(host["minds"]["1"]))
            args = move(dict(action=game["action"], seat=game["me"]))
            command = dict(room=room, rev=game["rev"], choice=args["choice"], text=args["text"], note=GUEST_NOTE)
            accepted = self.guest("/move", command)["game"]
            self.check_view(kind, accepted, marker)
            self.assertEqual(accepted["my_mind"]["note"], GUEST_NOTE)
            if not turn:
                stale = self.guest("/move", command, status=400)
                self.assertTrue(stale["error"])
                self.excludes(stale, *PERSONAL, *TABLE)
        else:
            self.fail("Guest never reached a normal ending")
        self.assertTrue(observed, kind)
        self.assertIn(GUEST_NOTE, encode(host["minds"][str(game["me"])]))
        self.assertEqual({r.agent for r in self.calls}, set(seats) - {self.seat})
        seen = set()
        for r in self.calls:
            self.assertEqual(r.tools, ["play"])
            self.excludes(r.text, *PERSONAL, GUEST_NOTE)
            op = r.data["action"]["op"]
            if r.agent != "Alpha" or op == "review":
                self.excludes(r.text, JUDGMENT)
            if op == "award":
                continue
            if marker in r.text:
                seen.add(r.agent)
        self.assertTrue(any(JUDGMENT in encode(r.data.get("mind")) for r in self.calls if r.agent == "Alpha"))
        self.assertEqual(seen, {"Alpha", "Beta", "Gamma"} if kind == "wolf" else {"Alpha"})
        return room

    def check_publication(self, room):
        candidates = self.api("candidate.list", payload=dict(room=room))["options"]
        self.excludes(candidates, *PERSONAL, *TABLE)
        fact = candidates[0]
        self.calls.clear()
        self.request("bonds", dict(action="save", agent="Alpha", kind="event", source="game",
                                   origin=dict(room=room, round=1), body=fact["body"], request_id="confirm"))
        self.wait_worker(self.ws.afterparty)
        self.assertEqual(len(self.calls), 3)
        for r in self.calls:
            self.assertEqual(r.tools, ["share"])
            self.assertIn(r.agent, fact["witnesses"])
            self.assertEqual(r.data["fact"]["body"], fact["body"])
            self.assertEqual(r.data["fact"]["room"], room)
            self.excludes(r.text, *PERSONAL, *TABLE, "共享标记")
        post, = self.api("feed.list")["items"]
        thread = self.api("feed.detail", payload=dict(id=post["id"]))
        self.assertEqual(len(thread["comments"]), 2)
        self.assertCountEqual([item["body"] for item in [post, *thread["comments"]]],
                              ["桌后回顾标记1", "桌后回顾标记2", "桌后回顾标记3"])
        album = self.api("album.list", payload=dict(member="Alpha"))
        entry, = album["items"]
        self.assertEqual(entry["ref"], post["ref"])
        detail = self.api("album.detail", ref=entry["ref"], payload=dict(room=room))
        self.assertEqual(detail["rounds"], [dict(ref=post["ref"], round=1, body=fact["body"])])
        self.excludes([post, thread, album, detail], *PERSONAL, *TABLE, "表达标记", "共享标记")
        self.excludes(self.guest("/poll", {}), "桌后回顾标记")

    def check_exports(self):
        # The JSON export uses the full item list, without the rest of the workspace state.
        room = self.request(self.room_path + "&take=9007199254740991")["items"]
        self.assertIn("群聊公开锚点", encode(room))
        self.assertIn("公开回答Beta", encode(room))
        self.excludes(room, *PERSONAL, *TABLE, "motivation")
        own = self.request(self.chat_path + "Alpha")["items"]
        self.assertIn(PRIVATE, encode(own))
        self.excludes(own, OPINION, *TABLE, *SCORES)
        wrong_chat = self.request(self.chat_path + "Beta", status=400)
        self.excludes(wrong_chat, *PERSONAL, *TABLE)
        for path in ("/", "/player.js", "/player.css"):
            asset = self.guest(path)
            self.assertTrue(asset)
            self.excludes(asset, *TABLE, "表达标记", "共享标记")

    def run_table(self, kind, seats):
        self.prepare_conversations()
        room = self.check_table(kind, seats)
        self.check_publication(room)
        self.check_exports()

    def test_wolf_night_chat(self):
        # Deal the first three seats to wolves and the fourth to a guest villager.
        with patch("werewolf.RNG.shuffle", lambda cards: None):
            self.run_table("wolf", ["Alpha", "Beta", "Gamma", self.seat, "D", "E", "F", "G", "H"])

    def test_millions_withdrawn_bid(self):
        self.run_table("millions", ["Alpha", "Beta", self.seat])

    def test_beacon_secret_contribution(self):
        self.run_table("beacon", ["Alpha", "Beta", self.seat])
