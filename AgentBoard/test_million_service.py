"""Cross-game integration checks using only temporary storage and in-memory guests."""
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from board import encode, save_note
from test_game_catalog import team_of
from online import COOKIE, PlayerHandler, token
from server import Handler, Workspace
from werewolf import Table as WolfTable


MEMBERS = list(team_of())
STRATEGY = "保留足够的现金，先计算承诺成本再决定是否加价。"


class MillionService(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.db = root / "test.db"
        self.profiles = root / "profiles.json"
        team = team_of()
        team["Alpha"].update(personality="甲的性格标记", instructions="不可发往游戏的私人指令")
        self.profiles.write_text(encode(team), encoding="utf-8")
        # Run the worker synchronously only when a test supplies its fake adapter.
        for blocker in (patch("game_service.Games.start"),
                        patch("subprocess.Popen", side_effect=AssertionError("unexpected process")),
                        patch("game_service.model_for", side_effect=AssertionError("unexpected model"))):
            blocker.start()
            self.addCleanup(blocker.stop)
        self.restart()

    def restart(self):
        self.ws = Workspace(self.db, self.profiles)
        self.g, self.o = self.ws.games, self.ws.online

    def deal(self, seats, **options):
        return self.g.change(dict(action="new", game_type="millions", seats=seats, **options))["room"]

    def saved(self, room):
        with self.ws.conn() as c:
            row = c.execute("SELECT data FROM wolf_rooms WHERE id=?", (room,)).fetchone()
        return json.loads(row[0])

    def ready(self):
        self.o.phase = "ready"
        self.o.origin = "https://guest.example"
        self.o.invite = token()

    def join(self, count):
        self.ready()
        sessions = [self.o.join(dict(name=f"朋友{i}", invite=self.o.invite)) for i in range(count)]
        return sessions, ["guest:" + self.o.sessions[s] for s in sessions]

    def test_catalog_and_seat_namespaces(self):
        catalog = self.g.cast(game_type="millions")["players"]
        self.assertCountEqual([p["id"] for p in catalog], MEMBERS)
        self.assertEqual(self.g.cast()["players"], catalog)
        with self.assertRaisesRegex(ValueError, "只能占"):
            self.deal([None, "Beta", "Beta"])
        for old in ([], None, [None, None, None], ["旧卡", None, None]):
            with self.subTest(instances=old), self.assertRaisesRegex(ValueError, "刷新"):
                self.deal(MEMBERS[:3], instances=old)
        with self.assertRaises(ValueError):
            self.g.change(dict(action="new", seats=MEMBERS[:9], instances=[None] * 9))
        with self.assertRaises(ValueError):
            self.g.change(dict(action="new", game_type="unknown", seats=MEMBERS[:9]))
        with self.assertRaises(ValueError):
            self.deal(MEMBERS[:3], no_repeat="false")
        for size in (2, 9):
            with self.assertRaises(ValueError):
                self.deal(MEMBERS[:size])
        self.assertFalse(self.g.state()["rooms"])
        self.deal(MEMBERS[:8], no_repeat=True)
        self.assertEqual([p["agent"] for p in self.g.table.players], MEMBERS[:8])
        self.assertTrue(all("instance" not in p for p in self.g.table.players))

    def test_host_catalog_and_guest_http_boundary_without_a_listener(self):
        sessions, seats = self.join(1)
        with self.ws.conn() as c:
            save_note(c, "Alpha", "私有策略", STRATEGY, "测试", 0, "private", "user")
        room = self.deal([seats[0], None, "Alpha"])

        # Invoke the routers directly. No socket or background server is created.
        def local(path):
            request = SimpleNamespace(path=path, headers={"Host": "127.0.0.1:80"},
                                      server=SimpleNamespace(workspace=self.ws, server_port=80),
                                      respond=lambda data, status=200: data)
            return Handler.handle_api(request, False)

        catalog = local("/api/game-catalog")
        for g in catalog["games"]:
            self.assertCountEqual([p["id"] for p in g["players"]], MEMBERS)
        self.assertIn("刷新", local("/api/cast?instance=old")["error"])
        self.assertNotIn(STRATEGY, encode(catalog))
        self.assertNotIn(STRATEGY, encode(local(f"/api/game?room={room}&god=1")))
        self.assertNotIn(STRATEGY, encode(local(f"/api/game?room={room}")))

        guest = object.__new__(PlayerHandler)
        guest.server = self.o.http = SimpleNamespace(gateway=self.o, network=False, check="local-test")
        guest.reply = Mock()
        guest.headers = Message()
        guest.headers["Host"] = "guest.example"
        guest.headers["Origin"] = self.o.origin
        guest.headers["Cookie"] = f"{COOKIE}={sessions[0]}"
        for path in ("/api/cast?instance=old", "/api/game?god=1", "/api/game-catalog", "/api/afterparty"):
            guest.path = path
            guest.do_GET()
            guest.reply.assert_called_with({}, 404)
        guest.path = "/poll"
        body = encode(dict(room=room, seat=2, god=True, game_type="wolf")).encode()
        guest.headers["Content-Length"] = str(len(body))
        guest.headers["Content-Type"] = "application/json"
        guest.rfile = BytesIO(body)
        guest.do_POST()
        response = guest.reply.call_args.args[0]
        self.assertEqual(response["game"]["me"], 1)
        self.assertEqual(response["game"]["game_type"], "millions")
        self.assertNotIn("minds", response["game"])
        self.assertNotIn(STRATEGY, encode(response))

    def test_legacy_migration_one_live_table_and_cross_game_history(self):
        self.db = self.db.with_name("legacy.db")
        old = WolfTable([dict(agent=None, peer=f"old-{i}", name=f"旧玩家{i}") for i in range(9)])
        old.finish("旧局结束")
        snapshot = vars(old).copy()
        for key in ("game_type", "snapshot_version", "social", "minds"):
            snapshot.pop(key, None)
        with sqlite3.connect(self.db) as c:
            c.execute("""CREATE TABLE wolf_rooms(id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
                       size INTEGER, status TEXT, result TEXT, data TEXT NOT NULL)""")
            c.execute("INSERT INTO wolf_rooms(id,size,status,result,data) VALUES(10,9,?,?,?)",
                      (old.status, old.result, encode(snapshot)))
        c.close()
        self.restart()
        self.assertEqual(self.g.state()["rooms"][0]["game_type"], "wolf")
        room = self.deal([None, "Beta", "Alpha"], no_repeat=True)
        self.assertEqual(self.saved(room)["game_type"], "millions")
        self.assertEqual(self.g.state()["game"]["game_type"], "millions")
        self.assertEqual(self.g.state(selected=10)["game"]["result"], old.result)
        with self.assertRaises(ValueError):
            self.g.change(dict(action="new", seats=MEMBERS[:9]))
        self.g.change(dict(action="finish", room=room))
        self.assertEqual(self.g.table.status, "ended")
        wolf = self.g.change(dict(action="new", seats=MEMBERS[:9]))["room"]
        self.restart()
        history = self.g.state(selected=room)
        self.assertEqual((history["current"], history["room"]), (wolf, room))
        self.assertEqual([r["game_type"] for r in history["rooms"]], ["wolf", "millions", "wolf"])
        self.assertEqual(history["game"]["game_type"], "millions")
        self.assertEqual(history["game"]["status"], "ended")
        self.assertTrue(self.g.state()["game"]["paused"])
        self.assertEqual(self.g.state(selected=10)["game"]["result"], old.result)
        with self.assertRaises(ValueError):
            self.g.change(dict(action="finish", room=room))

    def test_guest_receipt_private_seal_and_next_deal(self):
        sessions, seats = self.join(4)
        room = self.deal(seats[:3])
        seat = self.g.table.queue[0][1]
        active, other = sessions[seat - 1], sessions[seat % 3]
        peer = self.o.sessions[active]
        waiting = sessions[3]
        before = self.o.poll(active)
        self.assertEqual(before["game"]["action"]["op"], "seal")
        self.assertEqual(self.g.state()["game"]["me"], 0)
        self.assertIsNone(self.o.poll(waiting)["game"])
        body = dict(room=room, rev=before["game"]["rev"], choice="护航:1", moveId="b" * 32,
                    action="finish", seat=seat % 3 + 1, god=True, peer=self.o.sessions[other],
                    lesson="伪造经验", note="只记在本人席位")
        with self.assertRaises(PermissionError):
            self.o.poll(waiting, body)
        with self.assertRaises(ValueError):
            self.o.poll(other, body)
        with self.assertRaises(ValueError):
            self.g.change(dict(body, action="move"))
        with patch.object(self.g, "change", wraps=self.g.change) as change:
            moved = self.o.poll(active, body)
            replay = self.o.poll(active, body)
            change.assert_called_once()
        self.assertEqual(moved, replay)
        self.assertEqual(moved["game"]["rev"], body["rev"] + 1)
        self.o.delta(active, {}, replay)
        self.assertEqual(replay["confirmed"], body["moveId"])
        with self.assertRaises(ValueError):
            self.o.poll(active, dict(body, choice="领航:0"))
        self.assertEqual(self.g.table.status, "playing")
        self.assertNotIn(body["lesson"], encode(self.g.state(god=True)))
        self.assertNotIn("minds", moved["game"])
        self.assertEqual(moved["game"]["my_mind"]["note"], body["note"])
        self.assertIn(body["note"], encode(self.g.state(god=True)))
        for visible in (self.g.state()["game"], self.o.poll(other)["game"],
                        self.g.table.view(god=True, peer=self.o.sessions[other])):
            player = visible["players"][seat - 1]
            self.assertEqual((player["role"], player["bid"]), ("", None))
            self.assertEqual(player["cash"], before["game"]["players"][seat - 1]["cash"])
            self.assertNotIn("minds", visible)
            self.assertNotIn(body["note"], encode(visible))
        for visible in (moved["game"], self.g.state(god=True)["game"]):
            player = visible["players"][seat - 1]
            self.assertEqual((player["role"], player["bid"]), ("护航", 1))
        self.assertNotIn(peer, encode(moved))
        self.g.change(dict(action="finish", room=room))
        self.assertNotIn(body["note"], encode(self.o.poll(other)))
        for session in sessions[:3]:
            self.o.join(dict(signup=self.o.poll(session)["signup"], ready=True), session)
        self.deal(seats[:3])
        again = self.o.poll(active)
        self.assertNotEqual(again["draftId"], before["draftId"])
        self.o.delta(active, {}, again)
        self.assertNotIn("confirmed", again)
        self.assertNotIn(body["note"], encode(again))
        with self.assertRaises(ValueError):
            self.o.poll(active, body)

    def test_mixed_seats_disconnect_restart_and_reclaim(self):
        sessions, seats = self.join(2)
        session = sessions[0]
        peer = self.o.sessions[session]
        with self.ws.conn() as c:
            save_note(c, "Alpha", "获准设定", STRATEGY, "测试", 0, "shared", "user")
        room = self.deal([seats[0], None, "Alpha"], no_repeat=True)
        old = self.o.poll(session)["game"]
        self.assertEqual(old["me"], 1)
        self.assertEqual(self.g.state()["game"]["me"], 2)
        self.assertNotIn("instance", old["players"][2])
        self.assertTrue(all(type(p["agent"]) is bool for p in old["players"]))
        self.assertTrue(all(not {"peer", "persona", "lessons", "mind"} & p.keys() for p in old["players"]))
        self.assertNotIn(STRATEGY, encode(old))
        self.assertNotIn(STRATEGY, encode(self.g.state()))
        self.assertNotIn(STRATEGY, encode(self.g.state(god=True)))
        self.assertNotIn(peer, encode(self.g.table.prompt()))
        self.o.change(dict(action="stop"))
        self.assertTrue(self.g.table.paused)
        self.restart()
        self.assertTrue(self.g.table.paused)
        self.assertEqual(self.g.table.game_type, "millions")
        self.assertEqual(set(self.o.members), {peer})
        self.assertFalse(self.o.sessions)
        self.ready()
        with self.assertRaises(ValueError):
            self.g.change(dict(action="resume", room=room))
        with self.assertRaises(PermissionError):
            self.o.poll(session)
        with self.assertRaises(PermissionError):
            self.o.join(dict(invite=self.o.invite, name="新玩家"))
        ticket = self.o.change(dict(action="ticket", peer=peer))["url"].split("#back-")[1]
        fresh = self.o.join(dict(invite=ticket))
        with self.assertRaises(PermissionError):
            self.o.join(dict(invite=ticket))
        restored = self.o.poll(fresh)["game"]
        self.assertEqual(restored["me"], old["me"])
        self.assertTrue(restored["paused"])
        self.assertNotIn(STRATEGY, encode(restored))
        self.g.change(dict(action="resume", room=room))
        resumed = self.o.poll(fresh)["game"]
        self.assertFalse(resumed["paused"])
        self.assertTrue(resumed["no_repeat"])
        self.assertEqual(resumed["action"]["turn_key"], old["action"]["turn_key"])
        self.assertEqual(self.g.table.round, 1)
        self.assertNotIn(STRATEGY, encode(self.g.table.minds["3"]))

    def test_offer_reclaim_and_guest_log_sync_across_round_change(self):
        sessions, seats = self.join(2)
        room = self.deal([None, *seats])
        receiver, witness = sessions

        def host(choice, text=""):
            self.g.change(dict(action="move", room=room, rev=self.g.table.rev, choice=choice, text=text))

        def guest(session, choice):
            self.o.poll(session, dict(room=room, rev=self.g.table.rev, choice=choice))

        host("领航:0")
        guest(receiver, "护航:1")
        guest(witness, "鉴宝:1")
        base = self.o.poll(witness)["game"]
        host("offer:2:1", "接受这笔报价吗？")
        pending = self.o.poll(receiver)["game"]["action"]
        self.assertEqual(pending["op"], "respond")
        self.assertIsNone(self.o.poll(witness)["game"]["action"])
        peer = self.o.sessions[receiver]
        ticket = self.o.change(dict(action="ticket", peer=peer))["url"].split("#back-")[1]
        fresh = self.o.join(dict(invite=ticket))
        with self.assertRaises(PermissionError):
            guest(receiver, "accept")
        self.assertEqual(self.o.poll(fresh)["game"]["action"]["turn_key"], pending["turn_key"])
        guest(fresh, "accept")
        # The witness may have missed the entire negotiation while disconnected.
        for _ in range(2 * len(self.g.table.players)):
            if self.g.table.round != 1:
                break
            actor = self.g.table.queue[0][1]
            if actor == 1:
                host("stay")
            else:
                guest(fresh if actor == 2 else witness, "stay")
        update = self.o.poll(witness)
        self.assertEqual(update["game"]["round"], 2)
        self.o.delta(witness, dict(baseRoom=room, baseSeat=base["me"], revealed=False,
                                   after=len(base["logs"])), update)
        full = self.o.poll(witness)["game"]
        combined = base["logs"][:update.get("offset", 0)] + update["game"]["logs"]
        self.assertEqual(combined, full["logs"])
        self.assertNotIn(peer, encode(update))

    def test_rejected_write_preserves_guest_revision_and_receipt(self):
        sessions, seats = self.join(3)
        room = self.deal(seats)
        active = sessions[self.g.table.queue[0][1] - 1]
        before = self.o.poll(active)
        original = self.saved(room)
        body = dict(room=room, rev=before["game"]["rev"], choice="领航:0", moveId="c" * 32)
        self.fail_writes("playing")
        with self.assertRaises((sqlite3.Error, ValueError, RuntimeError)):
            self.o.poll(active, body)
        self.assertEqual(self.saved(room), original)
        self.assertEqual(self.o.poll(active), before)
        self.allow_writes()
        after = self.o.poll(active, body)
        self.o.delta(active, {}, after)
        self.assertEqual(after["confirmed"], body["moveId"])
        self.assertEqual(after["game"]["rev"], body["rev"] + 1)

    def fail_writes(self, status):
        with self.ws.conn() as c:
            c.execute(f"""CREATE TRIGGER fail_write BEFORE UPDATE ON wolf_rooms
                          WHEN NEW.status='{status}' BEGIN SELECT RAISE(ABORT, 'fixture'); END""")

    def allow_writes(self):
        with self.ws.conn() as c:
            c.execute("DROP TRIGGER fail_write")

    def test_prompts_separate_identity_and_approved_notes_from_all_play_state(self):
        with self.ws.conn() as c:
            save_note(c, "Alpha", "获准设定", STRATEGY, "测试", 0, "shared", "user")
            save_note(c, "Alpha", "私人标记", "不能带出私聊的标记", "测试", 0, "private", "user")
        self.deal(MEMBERS[:3])
        captured = []
        def invoke(messages, tools):
            captured.append((messages, tools))
            if len(captured) > 3:
                raise RuntimeError("fixture stop")
            return dict(name="play", arguments=dict(choice="领航:0", text="", second="", reads=[], note=""))
        with patch("game_service.model_for", return_value=Mock(side_effect=invoke)):
            self.g.loop()
        self.assertEqual(len(captured), 4)
        for seat, (messages, tools) in enumerate(captured[:3], 1):
            rules, payload = messages[0]["content"], json.loads(messages[1]["content"])
            self.assertEqual(seat, payload["seat"])
            self.assertEqual([t["name"] for t in tools], ["play"])
            self.assertEqual(set(tools[0]["parameters"]["properties"]["choice"]["enum"]),
                             set(payload["action"]["options"]))
            self.assertIn("雾港", rules)
            self.assertNotIn("狼人杀", rules)
            self.assertEqual("甲的性格标记" in rules, seat == 1)
            self.assertNotIn(STRATEGY, rules)
            self.assertEqual(STRATEGY in encode(payload), seat == 1)
            for forbidden in ("不能带出私聊的标记", "不可发往游戏的私人指令", "host-only"):
                self.assertNotIn(forbidden, encode(messages))
        self.assertNotIn(STRATEGY, encode(self.saved(self.g.id)))
        self.assertNotIn("甲的性格标记", encode(self.g.state(god=True)))

    def test_review_uses_only_public_rounds_instead_of_votes_or_bids(self):
        self.deal(MEMBERS[:3], no_repeat=False)
        table = self.g.table
        while table.status == "playing":
            op, seat = table.queue[0]
            table.act(seat, "领航:0" if op == "seal" else "stay")
        self.assertEqual(table.prompt()["action"]["op"], "review")
        answer = dict(choice="review", round=1, suggestion=STRATEGY)
        model = Mock(return_value=dict(name="play", arguments=answer))
        with patch("game_service.model_for", return_value=model):
            self.g.loop()
        self.assertEqual(model.call_count, 3)
        self.assertEqual(table.status, "ended", table.error)
        messages, tools = model.call_args.args
        rules = messages[0]["content"]
        self.assertNotIn("MVP", rules)
        self.assertIn("review", rules)
        self.assertNotIn("ledger", encode(messages))
        facts = json.loads(messages[1]["content"])["settlements"]
        self.assertEqual(len(facts), 6)
        self.assertEqual([tool["name"] for tool in tools], ["play"])
        fields = tools[0]["parameters"]["properties"]
        self.assertEqual(fields["choice"]["enum"], ["review"])
        self.assertEqual(fields["round"]["enum"], list(range(1, 7)))
        self.assertEqual(set(fields), set(answer))

    def test_review_and_room_commit_together_then_reload_without_an_automatic_note(self):
        room = self.deal(MEMBERS[:3], no_repeat=False)
        reviews = []

        def automatic(team, agent, payload, cancel):
            op = payload["action"]["op"]
            if op == "review":
                reviews.append(payload["seat"])
                return dict(choice="review", round=1, suggestion=STRATEGY)
            return dict(choice="领航:0" if op == "seal" else "stay")

        self.fail_writes("ended")
        with patch("game_service.play", side_effect=automatic):
            self.g.loop()
            self.assertEqual(self.g.table.status, "scoring")
            self.assertTrue(self.g.table.paused)
            self.assertEqual(len(reviews), 3)
            self.assertEqual(self.g.table.queue, [["review", reviews[-1]]])
            self.assertEqual(self.saved(room)["queue"], self.g.table.queue)
            self.assertFalse(self.g.state()["reviews"])
            with self.ws.conn() as c:
                self.assertEqual(c.execute("SELECT count(*) FROM game_review_candidates").fetchone()[0], 2)
            self.allow_writes()
            self.restart()
            self.g.change(dict(action="resume", room=room))
            self.g.loop()
        self.assertEqual(self.g.table.status, "ended")
        self.assertCountEqual(reviews[:3], [1, 2, 3])
        self.assertEqual(reviews[3:], [reviews[2]])
        self.assertNotIn(STRATEGY, encode(self.g.state(god=True)["game"]))
        candidates = self.g.state()["reviews"]
        self.assertCountEqual([r["agent"] for r in candidates], MEMBERS[:3])
        self.assertTrue(all(r["body"]==STRATEGY and r["room"]==room for r in candidates))
        self.deal(MEMBERS[1:4])
        self.assertFalse(self.g.state()["reviews"])
        self.assertNotIn(STRATEGY, encode(vars(self.g.table)))
        self.assertEqual(self.g.state(selected=room)["reviews"], candidates)
        with self.ws.conn() as c:
            self.assertFalse(c.execute("SELECT 1 FROM notes").fetchone())

    def test_delayed_model_reply_cannot_cross_into_werewolf(self):
        room = self.deal(MEMBERS[:3])

        def late_reply(team, agent, payload, cancel):
            self.g.change(dict(action="finish", room=room))
            self.g.change(dict(action="new", seats=[None] + MEMBERS[:8]))
            return dict(choice="领航:0", note="迟到的竞标回复")

        with patch("werewolf.RNG.shuffle", lambda deck: None), patch("game_service.play", side_effect=late_reply) as call:
            self.g.loop()
        call.assert_called_once()
        self.assertTrue(call.call_args.args[3].is_set())
        self.assertNotEqual(self.g.id, room)
        self.assertFalse(self.g.table.paused)
        self.assertEqual(self.g.table.queue[0], ["plan", 1])
        self.assertNotIn("迟到的竞标回复", encode(self.g.state(god=True)))
        self.assertNotIn("迟到的竞标回复", encode(self.g.state(selected=room, god=True)))
