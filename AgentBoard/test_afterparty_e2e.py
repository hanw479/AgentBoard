"""A completed Beacon table, its witnesses and a rematch in one temporary workspace."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading
from unittest.mock import patch

from board import encode
from game_registry import GAMES
from online import token
from server import Workspace
from test_identity_migration import WorkspaceCase
from test_legacy_tables import historical


def race(left, right, action):
    barrier = threading.Barrier(2)

    def submit(ws):
        barrier.wait(5)
        return action(ws)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return tuple(pool.map(submit, (left, right)))


class AfterpartyFlow(WorkspaceCase):
    def api(self, action, **args):
        result = self.ws.afterparty.handle(dict(action=action, **args))
        self.assertTrue(result["ok"], result)
        return result["data"]

    def answer(self, request):
        if request.tools == ["share"]:
            args = dict(body="这一轮没点亮，下局先确认校光目标吧。" if request.data["may_invite"] else "下次一起核实缺口。")
            if request.data["may_invite"]:
                args["invite"] = True
            return dict(name="share", arguments=args)
        return super().answer(request)

    def enable(self):
        current = self.api("automation.status")
        self.assertFalse(current["enabled"])
        self.api("automation.configure", expected_rev=current["rev"], request_id="enable-interactions",
                 payload=dict(enabled=True, invites=True))
        self.wait_worker(self.ws.afterparty)

    def confirm(self, round_no=1):
        room = self.ws.games.id
        fact = self.api("candidate.list", payload=dict(room=room))["options"][round_no - 1]
        self.assertIsNone(fact["ref"])
        req = dict(action="save", agent="Alpha", kind="event", source="game", origin=dict(room=room, round=round_no),
                   body=fact["body"], request_id=f"save-{room}-{round_no}")
        memory = self.ws.bonds(req, writing=True)
        self.assertEqual(self.ws.bonds(req, writing=True), memory)
        self.wait_worker(self.ws.afterparty)
        return fact, dict(memory_id=memory["id"], rev=memory["rev"])

    def test_resumed_v1_table_only_allows_manual_memories(self):
        players = [dict(agent=k, name=k) for k in ("Alpha", "Beta")]
        old = historical(GAMES["beacon"].create(players, {}))
        with self.ws.conn() as c:
            c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                         VALUES(2,'playing','',?,'beacon')""", (encode(old),))
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.enable()
        games = self.ws.games
        games.change(dict(action="resume", room=games.id))
        games.loop()
        self.assertEqual(games.table.status, "ended", games.table.error)
        self.assertEqual(games.table.snapshot_version, 1)
        self.confirm()
        self.assertEqual(self.api("automation.status")["today"]["attempts"], 0)
        self.assertEqual(self.api("feed.list")["items"], [])
        self.assertEqual(self.api("invite.list")["items"], [])

    def test_multiple_rounds_share_one_game_but_only_the_owner_gets_a_directional_rating(self):
        self.enable()
        room = self.play_beacon()
        _, first = self.confirm()
        _, second = self.confirm(round_no=2)
        self.assertEqual(self.api("automation.status", payload=dict(room=room))["room"]["attempts"], 3)
        private = dict(action="save", agent="Alpha", kind="impression", peer="Beta", source="game",
                       origin=dict(room=room, round=1), ref=first, body="只给甲的方向评价", tags=dict(trust=1))
        saved = self.ws.bonds(private, writing=True)
        pair = dict(owner="Alpha", peer="Beta")
        visible, = self.api("relation.overview", payload=pair)["items"]
        self.assertEqual(visible["shared_games"], 1)
        self.assertEqual(visible["ratings"]["trust"]["value"], "尚不了解")
        self.assertEqual(self.api("album.list", payload=dict(member="Gamma"))["items"], [])
        with self.assertRaises(ValueError):
            self.ws.bonds(dict(agent="Gamma", room=room))
        reverse, = self.api("relation.overview", payload=dict(owner="Beta", peer="Alpha"), card_owner="Beta")["items"]
        self.assertEqual(reverse["ratings"]["trust"]["value"], "尚不了解")
        edge, = self.api("relation.overview", payload=pair, card_owner="Alpha")["items"]
        self.assertEqual(edge["ratings"]["trust"]["value"], 1)
        self.ws.bonds(dict(action="revise", agent="Alpha", id=saved["id"], rev=saved["rev"],
                           body="修订后的私下看法", tags=dict(trust=-1)), writing=True)
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        edge, = self.api("relation.overview", payload=pair, card_owner="Alpha")["items"]
        self.assertEqual(edge["ratings"]["trust"]["value"], -1)
        self.assertEqual(edge["ratings"]["trust"]["ref"], first)
        self.assertNotIn("修订后的私下看法", encode(edge))
        self.assertNotIn("修订后的私下看法", encode(self.ws.bonds(dict(agent="Beta"))))
        self.ws.bonds(dict(action="forget", agent="Beta", id=first["memory_id"], rev=first["rev"]), writing=True)
        self.assertEqual(self.api("feed.list")["items"], [])
        disabled, = self.api("invite.list")["items"]
        self.assertEqual((disabled["status"], disabled["actions"]), ("invalid", []))
        self.assertNotIn("reason", disabled)
        self.assertNotIn("ref", disabled)
        edge, = self.api("relation.overview", payload=pair, card_owner="Alpha")["items"]
        self.assertEqual(edge["shared_games"], 1)
        self.assertEqual(edge["ratings"]["trust"]["value"], "尚不了解")
        item, = self.api("relation.timeline", payload=pair, card_owner="Alpha")["items"]
        self.assertEqual(item["ref"], second)
        self.assertEqual(self.ws.games.state()["game"]["status"], "ended")
        self.ws.bonds(dict(action="forget", agent="Alpha", id=second["memory_id"], rev=second["rev"]),
                      writing=True)
        self.ws = self.restore()
        self.assertEqual(self.api("relation.overview", payload=pair, card_owner="Alpha")["items"], [])
        self.assertEqual(self.api("automation.status", payload=dict(room=room))["room"]["attempts"], 3)

    def play_human_turns(self):
        games = self.ws.games
        for _ in range(6):
            games.loop()
            view = games.state()["game"]
            self.assertEqual(view["status"], "playing")
            self.assertFalse(view["paused"], view["error"])
            action = view["action"]
            speech = action["op"] == "talk"
            games.change(dict(action="move", room=games.id, rev=view["rev"], choice="say" if speech else "power",
                              text="这句只留在牌局" if speech else "", note="房主的局内判断"))

    def play_beacon(self):
        games = self.ws.games
        games.change(dict(action="new", game_type="beacon", seats=[None, "Alpha", "Beta"]))
        self.play_human_turns()
        games.loop()
        self.assertEqual(games.table.status, "ended", games.table.error)
        self.assertIn("房主的局内判断", encode(games.state(god=True)["game"]))
        self.assertEqual(self.api("feed.list")["items"], [])
        self.assertEqual(self.api("automation.status")["today"]["attempts"], 0)
        self.assertEqual(self.ws.bonds(dict(agent="Alpha"))["items"], [])
        return games.id

    def test_beacon_to_public_replies_interview_and_one_durable_rematch(self):
        self.enable()
        room = self.play_beacon()
        self.calls.clear()
        fact, ref = self.confirm()
        self.assertIn("未点亮", fact["body"])
        self.assertEqual(fact["witnesses"], ["Alpha", "Beta"])
        self.assertEqual(len(self.calls), 3)
        self.assertNotEqual(self.calls[0].agent, self.calls[1].agent)
        for r in self.calls:
            self.assertEqual(r.tools, ["share"])
            self.assertIn(fact["body"], r.text)
            self.assertIn("表达标记" + r.agent, r.system)
            self.assertNotIn("共享标记", r.text)
        post, = self.api("feed.list")["items"]
        self.assertEqual(post["ref"], ref)
        thread = self.api("feed.detail", payload=dict(id=post["id"]))
        self.assertEqual(len(thread["comments"]), 2)
        self.assertNotEqual(post["author"], thread["comments"][-1]["author"])
        invite, = self.api("invite.list")["items"]
        self.assertEqual(invite["initiator"], dict(kind="member", id=post["author"]))
        self.assertEqual(invite["reason"], fact["body"])
        self.assertEqual(invite["status"], "pending")

        question = "下次校光要怎样分工？"
        draft = self.api("interview.prepare", ref=ref, request_id="question",
                         payload=dict(members=["Alpha", "Beta"], host=None, guest="Beta", question=question))
        opened = self.api("interview.start", payload=dict(id=draft["id"]), expected_rev=draft["rev"],
                          request_id="begin-interview")
        self.wait_worker(self.ws.room)
        topic = self.ws.state("Alpha", opened["topic_id"], "room")
        self.assertEqual(topic["room"]["status"], "ended")
        self.assertEqual([line["author"] for line in topic["items"]], ["我", "Beta", "Alpha"])
        self.assertEqual(topic["items"][0]["body"], question)
        self.assertEqual([r.tools for r in self.calls[3:]], [["speak"], ["speak"]])
        for r in self.calls[3:]:
            self.assertIn("共享标记" + r.agent, r.text)
            self.assertEqual(r.data["interview"]["settlement"]["body"], fact["body"])
        for secret in ("私聊笔记", "卡内补充专用", "房主的局内判断", "这句只留在牌局",
                       "本局私记", "你已选择供能", "Gamma"):
            self.assertNotIn(secret, encode([r.text for r in self.calls]))
            self.assertNotIn(secret, encode([thread, invite, topic["items"]]))

        accepted = self.api("invite.accept", expected_rev=invite["rev"], payload=dict(id=invite["id"]),
                            request_id="accept-rematch")
        self.assertTrue(accepted["can_confirm"])
        self.assertEqual(self.ws.games.id, room)
        self.assertEqual(accepted["config"]["members"], ["Alpha", "Beta"])
        self.assertTrue(accepted["config"]["host"])
        new = dict(action="new", game_type="beacon", seats=[None, {"agent": "Alpha"}, {"agent": "Beta"}],
                   current=room, invite=dict(id=accepted["id"], rev=accepted["rev"]), request_id="one-rematch")
        other = Workspace(self.ws.db, self.ws.profiles)
        first, retry = race(self.ws, other, lambda ws: ws.games.change(new))
        self.assertEqual(first, retry)
        self.assertGreater(first["room"], room)
        self.ws = self.restore()
        self.assertEqual(self.ws.games.change(new), first)
        self.assertEqual(self.ws.games.id, first["room"])
        replay = self.ws.games.state(god=True)
        self.assertEqual(len(replay["rooms"]), 2)
        self.assertEqual([p["agent"] for p in replay["game"]["players"]], [None, "Alpha", "Beta"])
        self.assertTrue(replay["game"]["paused"])
        self.assertEqual(replay["game"]["ledger"], [])
        self.assertFalse(any(m["note"] or m["reads"] for m in replay["game"]["minds"].values()))
        self.assertNotIn(fact["body"], encode(replay))
        self.assertEqual(self.api("invite.list")["items"][0]["room_id"], first["room"])
        self.assertEqual(self.api("feed.detail", payload=dict(id=post["id"])), thread)
        self.assertTrue(self.api("automation.status")["paused"])
        self.assertEqual(len(self.calls), 5)

    def test_failed_skip_then_racing_confirmations_and_a_card_change_during_publication(self):
        second = Workspace(self.ws.db, self.ws.profiles)
        self.enable()
        games = self.ws.games
        # The last contribution is the host's. The model reviews have not started yet.
        games.change(dict(action="new", game_type="beacon", seats=["Alpha", None, "Beta"]))
        self.play_human_turns()
        self.assertEqual(games.table.status, "scoring")
        query = dict(action="candidate.list", payload=dict(room=games.id))
        self.assertEqual(self.ws.afterparty.handle(query)["error"]["code"], "stale")
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER fail_skip BEFORE UPDATE OF status ON wolf_rooms
                         WHEN NEW.status='ended' BEGIN SELECT RAISE(ABORT, 'storage fault'); END""")
        skip = dict(action="skip_review", room=games.id)
        with self.assertRaises(sqlite3.IntegrityError):
            games.change(skip)
        self.assertEqual(self.ws.afterparty.handle(query)["error"]["code"], "stale")
        self.assertEqual(games.state()["game"]["status"], "scoring")
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM ap_feed_ended").fetchone()[0], 0)
            c.execute("DROP TRIGGER fail_skip")
        games.change(skip)
        fact = self.api(**query)["options"][0]
        command = dict(agent="Beta", action="save", kind="event", source="game", body=fact["body"],
                       origin=dict(room=games.id, round=1), request_id="shared-button")

        started, release = threading.Event(), threading.Event()
        answer = self.answer

        def slow_call(request):
            started.set()
            if not release.wait(10):
                raise TimeoutError
            return answer(request)

        self.calls.clear()
        with patch.object(self, "answer", slow_call):
            try:
                left, right = race(self.ws, second, lambda ws: ws.bonds(command, writing=True))
                self.assertEqual(left, right)
                self.assertTrue(started.wait(5))
                request, = self.calls
                self.assertEqual(request.tools, ["share"])
                card = self.ws.state(request.agent, 0, "card")["card"]
                self.ws.save_card(request.agent, dict(card, style="重新设定的风格"), card)
            finally:
                release.set()
                self.wait_worker(self.ws.afterparty)
                self.wait_worker(second.afterparty)
        self.assertEqual(self.ws.bonds(command, writing=True), left)
        self.assertEqual(self.api("feed.list")["items"], [])
        self.assertEqual(self.api("invite.list")["items"], [])
        usage = self.api("automation.status")
        self.assertEqual(usage["states"], {"discarded": 1})
        self.assertEqual((usage["today"]["attempts"], usage["today"]["known_tokens"]), (1, 11))
        self.assertEqual(len(self.calls), 1)

    def test_busy_table_and_disconnected_guest_preserve_a_cross_game_invitation(self):
        self.play_beacon()
        fact, ref = self.confirm()
        proposal = self.api("invite.propose", ref=ref, request_id="suggest")
        accepted = self.api("invite.accept", request_id="keep", expected_rev=proposal["rev"],
                            payload=dict(id=proposal["id"]))
        games = self.ws.games
        games.change(dict(action="new", game_type="beacon", seats=[None, "Alpha"]))
        held, = self.api("invite.list")["items"]
        self.assertFalse(held["can_confirm"])
        self.assertIn("room_busy", [b["code"] for b in held["blockers"]])
        self.play_human_turns()
        games.loop()
        self.assertEqual(games.table.status, "ended")
        denied = self.ws.afterparty.handle(dict(action="candidate.list", payload=dict(room=games.id)))
        self.assertEqual(denied["error"]["code"], "stale")
        self.assertNotIn("房主的局内判断", encode(denied))
        self.assertEqual(self.api("invite.list")["items"][0]["status"], "accepted")

        # Use the normal guest registration and polling paths in memory, with no listener.
        online = self.ws.online
        online.phase, online.invite = "ready", token()
        session = online.join(dict(invite=online.invite, name="朋友"))
        peer = online.sessions[session]
        online.members[peer]["seen"] = 0
        self.calls.clear()
        new = dict(action="new", current=games.id, request_id="switch-seats", game_type="millions",
                   random_leader=False, social=True, seats=["Alpha", "Gamma", "guest:" + peer],
                   invite=dict(id=accepted["id"], rev=accepted["rev"]))
        with self.assertRaises(ValueError):
            games.change(new)
        self.assertEqual(games.id, new["current"])
        online.poll(session)
        with self.assertRaises(ValueError):
            games.change(dict(new, seats=["Alpha", "Alpha", "guest:" + peer]))
        self.assertEqual(self.api("invite.list")["items"][0]["status"], "accepted")
        # The profiles file belongs to this fixture. Simulate an editor disabling the replacement.
        profiles = self.ws.config()
        profiles["Gamma"]["enabled"] = False
        self.ws.profiles.write_text(encode(profiles), encoding="utf-8")
        with self.assertRaises(ValueError):
            games.change(new)
        self.assertEqual(self.api("invite.list")["items"][0]["status"], "accepted")
        profiles["Gamma"]["enabled"] = True
        self.ws.profiles.write_text(encode(profiles), encoding="utf-8")
        opened = games.change(new)
        games.loop()
        guest = online.poll(session)
        self.assertEqual(guest["game"]["me"], 3)
        self.assertEqual(guest["game"]["action"]["op"], "seal")
        self.assertIsNone(guest["game"]["players"][0]["bid"])
        self.assertEqual(games.state(god=True)["game"]["players"][0]["bid"], 2)
        self.assertEqual([r.agent for r in self.calls], ["Alpha", "Gamma"])
        for secret in (fact["body"], "共享标记", "私聊笔记", "本局私记", "房主的局内判断", "这句只留在牌局"):
            self.assertNotIn(secret, encode(guest))
            for request in self.calls:
                self.assertNotIn(secret, request.text)
        self.assertNotIn("Alpha", encode(guest))
        self.assertEqual(self.api("invite.list")["items"][0]["room_id"], opened["room"])
