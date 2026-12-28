"""S6 cross-boundary checks. Only temporary workspaces and synthetic speakers."""

import json
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from ipaddress import ip_network
from unittest.mock import patch

import backup
import test_afterparty_e2e
import test_identity_migration
import test_pf_campaign
import test_social_rounds
import test_trpg_http as http
from board import encode
from online import Guests, PlayerHandler, token
from server import Workspace


class TableBoundaries(unittest.TestCase):
    # The existing harness supplies a disposable database, loopback HTTP clients
    # and a hard stop on unexpected provider, tunnel or subprocess calls.
    Harness = http.CampaignHTTPTests
    setUp = Harness.setUp
    tearDown = Harness.tearDown
    serve = Harness.serve
    request = Harness.request
    local = Harness.local
    advance = Harness.advance
    restore = test_identity_migration.WorkspaceCase.restore

    def lobby(self, count):
        for name in ("ap_host.model_for", "discussion.model_for"):
            blocker = patch(name, side_effect=AssertionError("unexpected call " + name))
            self.blocked.append(blocker.start())
            self.addCleanup(blocker.stop)
        host = self.local()
        self.ws = host.workspace
        self.members = self.request(host, http.API)["agents"]
        self.assertEqual(len(self.members), 2)
        self.turns = []
        self.inputs = []
        if not count:
            return host
        gateway = self.ws.online
        guest = gateway.http = Guests(("127.0.0.1", 0), PlayerHandler)
        guest.network = ip_network("127.0.0.1/32")
        guest.gateway, guest.check = gateway, "s6-loopback"
        gateway.origin = f"http://127.0.0.1:{guest.server_port}"
        gateway.phase, gateway.invite = "ready", token()
        self.guest = self.serve(guest)
        self.headers, self.seats = [], []
        for n in range(count):
            joined = self.request(guest, "/join", {"name": f"来宾{n + 1}", "invite": gateway.invite})
            self.headers.append({"X-Seat": joined["session"]})
            self.seats.append("guest:" + gateway.sessions[joined["session"]])
        return host

    def table_model(self, board):
        def respond(messages, tools):
            data = json.loads(messages[1]["content"])
            op = data["action"]["op"]
            self.turns.append((board.me, op))
            self.inputs.append(encode([messages, tools]))
            return {"name": "play", "arguments": test_identity_migration.move(data)}

        return respond

    def poll(self, index):
        return self.request(self.guest, "/poll", {}, headers=self.headers[index])["game"]

    def move(self, index, choice, **fields):
        view = self.poll(index)
        self.assertIn(choice, view["action"]["options"])
        data = dict(room=self.ws.games.id, rev=view["rev"], choice=choice, **fields)
        return self.request(self.guest, "/move", data, headers=self.headers[index])["game"]

    def test_twelve_seats_wolf_chat_reaches_teammates_but_not_their_notes(self):
        host = self.lobby(9)
        # The first four cards in the unshuffled twelve-person deck are wolves.
        seats = [self.seats[0], *self.members, *self.seats[1:], None]
        for invalid, reason in ((self.members[0], "只能占一个席位"), ("缺席成员", "还缺 1 位")):
            command = {
                "action": "new",
                "game_type": "wolf",
                "seats": [*seats[:2], {"agent": invalid}, *seats[3:]],
            }
            rejected = self.request(host, "/api/game", command, status=400)
            self.assertIn(reason, rejected["error"])
            with self.ws.conn() as c:
                self.assertEqual(c.execute("SELECT count(*) FROM wolf_rooms").fetchone()[0], 0)
        with patch("werewolf.RNG.shuffle", lambda cards: None):
            room = self.request(
                host,
                "/api/game",
                {"action": "new", "agent": self.members[0], "game_type": "wolf", "seats": seats},
            )["room"]
        secret, note = "同队暗号松果", "一席私记云雀"
        self.assertEqual(self.poll(0)["action"]["op"], "plan")
        own = self.move(0, "say", text=secret, note=note)
        self.assertEqual(own["my_mind"]["note"], note)
        calls = []

        def model(board):
            def decide(messages, tools):
                data = json.loads(messages[1]["content"])
                calls.append((board.me, data["seat"], encode([messages, tools])))
                args = test_identity_migration.move(data)
                args.update(text="收到", note="仅本席" + board.me)
                return {"name": "play", "arguments": args}

            return decide

        with patch("game_service.model_for", model):
            self.ws.games.loop()
        self.assertEqual(
            [(who, seat) for who, seat, _ in calls], list(zip(self.members, (2, 3), strict=True))
        )
        for _, _, text in calls:
            self.assertIn(secret, text)
            self.assertNotIn(note, text)
            self.assertNotIn("仅本席", text)
        self.assertIn(secret, encode(self.poll(1)))
        for i in range(1, len(self.seats)):
            view = self.poll(i)
            self.assertEqual(view["me"], i + 3)
            self.assertNotIn(note, encode(view))
            self.assertNotIn("仅本席", encode(view))
            if i > 1:
                self.assertNotIn(secret, encode(view))
        self.assertNotIn(secret, encode(self.request(host, "/api/game")))
        full = self.request(host, "/api/game?god=1")["game"]
        self.assertEqual(full["minds"]["1"]["note"], note)
        self.assertIn(secret, encode(full["logs"]))
        self.assertEqual([p["agent"] for p in full["players"] if p["agent"]], self.members)
        with self.ws.conn() as c:
            saved = json.loads(c.execute("SELECT data FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0])
            self.assertEqual(saved["minds"]["1"]["note"], note)
            self.assertEqual(saved["queue"][0], ["plan", 4])
            self.assertEqual(c.execute("SELECT count(*) FROM bond_memories").fetchone()[0], 0)

        # Under the original table rules, channels are revealed with the result.
        # A private seat note never becomes part of the revealed channels.
        games = self.ws.games
        games.change({"action": "finish", "room": room})
        for phase in ("scoring", "ended"):
            village = self.poll(2)
            self.assertEqual(village["status"], phase)
            self.assertEqual(village["players"][4]["role"], "村民")
            self.assertIn(secret, encode([r for r in village["logs"] if r["ch"] == "wolves"]))
            self.assertNotIn(secret, encode([r for r in village["logs"] if r["ch"] == "public"]))
            self.assertNotIn(note, encode(village))
            self.assertNotIn("仅本席", encode(village))
            if phase == "scoring":
                with patch("game_service.model_for", self.table_model):
                    games.loop()

        result = self.request(
            host, "/api/afterparty", {"action": "candidate.list", "payload": {"room": room}}
        )
        (fact,) = result["data"]["options"]
        self.assertEqual((fact["game_type"], fact["round"], fact["early"]), ("wolf", 1, True))
        self.assertEqual(fact["witnesses"], self.members)
        self.assertIsNone(fact["ref"])
        event = self.request(
            host,
            "/api/bonds",
            {
                "action": "save",
                "kind": "event",
                "agent": self.members[0],
                "source": "game",
                "request_id": "s6-reminder",
                "origin": {"room": room, "round": 1},
                "body": fact["body"],
            },
        )
        self.assertEqual(event["body"], fact["body"])
        self.inputs.clear()
        games.change({"action": "new", "game_type": "beacon", "seats": self.members})
        with patch("game_service.model_for", self.table_model):
            games.loop()
        self.assertEqual(games.table.status, "ended")
        self.assertGreaterEqual(len(self.inputs), 2)
        for first_turn in self.inputs[:2]:
            self.assertIn(fact["body"], first_turn)
        waiting = self.request(self.guest, "/poll", {}, headers=self.headers[2])
        for private in (secret, note, "仅本席"):
            self.assertNotIn(
                private, encode([result, event, self.inputs, waiting, games.state(god=True)["game"]])
            )

    def test_human_only_and_one_ai_can_settle_but_cannot_create_a_shared_experience(self):
        self.lobby(1)
        games = self.ws.games
        for second in (None, self.members[0]):
            with self.subTest(second=second):
                command = {"action": "new", "game_type": "beacon", "seats": [self.seats[0], second]}
                if second:
                    previous = games.id
                    with self.assertRaisesRegex(ValueError, "报名"):
                        games.change(command)
                    self.assertEqual(previous, games.id)
                    headers = self.headers[0]
                    waiting = self.request(self.guest, "/poll", {}, headers=headers)
                    self.assertFalse(waiting["ready"])
                    signup = {"signup": waiting["signup"], "ready": True}
                    joined = self.request(self.guest, "/join", signup, headers=headers)
                    self.assertTrue(joined["ready"])
                room = games.change(command)["room"]
                self.turns.clear()
                for choice, text in (("say", "我来校光"), ("focus", "")):
                    self.move(0, choice, text=text)
                    with patch("game_service.model_for", self.table_model):
                        games.loop()
                    if second is None:
                        host = games.state()["game"]
                        games.change(
                            {
                                "action": "move",
                                "room": room,
                                "rev": host["rev"],
                                "choice": "say" if text else "power",
                                "text": "我来供能" if text else "",
                            }
                        )
                # The second seat opens round two before we close the table.
                self.assertEqual(
                    self.turns, [(second, step) for step in ("talk", "contribute", "talk")] if second else []
                )
                self.assertEqual(len(games.table.ledger), 1)
                games.change({"action": "finish", "room": room})
                self.assertEqual(games.table.status, "ended")
                with self.assertRaises(ValueError):
                    self.ws.bonds({"agent": self.members[0], "room": room})
                result = self.ws.afterparty.handle({"action": "candidate.list", "payload": {"room": room}})
                self.assertEqual(result["error"]["code"], "stale")
                with self.ws.conn() as c:
                    self.assertEqual(c.execute("SELECT count(*) FROM bond_memories").fetchone()[0], 0)
                    self.assertEqual(c.execute("SELECT count(*) FROM ap_job_tasks").fetchone()[0], 0)

    def test_failed_last_review_restart_and_manual_skip_preserve_the_unconfirmed_rounds(self):
        self.lobby(0)
        games = self.ws.games
        room = games.change({"action": "new", "game_type": "beacon", "seats": self.members})["room"]
        query = {"agent": self.members[0], "room": room}
        candidates = {"action": "candidate.list", "payload": {"room": room}}
        self.assertEqual(self.ws.afterparty.handle(candidates)["error"]["code"], "stale")
        with self.assertRaises(ValueError):
            self.ws.bonds(query)
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER reject_final_write AFTER UPDATE OF status ON wolf_rooms
                         WHEN NEW.status='ended' BEGIN SELECT RAISE(ABORT, 'S6-final-marker'); END""")
        with patch("game_service.model_for", self.table_model):
            games.loop()
            games.loop()
        self.assertEqual([agent for agent, op in self.turns if op == "review"], self.members)
        paused = games.state()["game"]
        self.assertEqual((paused["status"], paused["paused"], paused["rated"]), ("scoring", True, 1))
        self.assertNotIn("S6-final-marker", encode(paused))
        with self.ws.conn() as c:
            row = c.execute("SELECT status,data FROM wolf_rooms WHERE id=?", (room,)).fetchone()
            self.assertEqual(row["status"], "scoring")
            self.assertEqual(json.loads(row["data"])["queue"], [["review", 2]])
            self.assertEqual(c.execute("SELECT count(*) FROM bond_memories").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT count(*) FROM ap_feed_ended").fetchone()[0], 0)
            c.execute("DROP TRIGGER reject_final_write")
        # Branch the same verified scoring save. Explicit resume must call only
        # the missing reviewer. A manual skip must not call either reviewer.
        retry = self.restore()
        self.turns.clear()
        with patch.object(retry.afterparty, "on_ended", wraps=retry.afterparty.on_ended) as notify:
            with patch("game_service.model_for", self.table_model):
                retry.games.loop()
                self.assertEqual(self.turns, [])
                retry.games.change({"action": "resume", "room": room})
                retry.games.loop()
                retry.games.loop()
            notify.assert_called_once()
        self.assertEqual(self.turns, [(self.members[1], "review")])
        self.assertEqual(retry.games.table.status, "ended")
        self.assertEqual(len(retry.games.state()["reviews"]), 2)
        restarted = Workspace(self.ws.db, self.ws.profiles)
        self.assertTrue(restarted.games.table.paused)
        self.assertEqual(restarted.afterparty.handle(candidates)["error"]["code"], "stale")
        with self.assertRaises(ValueError):
            restarted.bonds(query)
        skip = {"action": "skip_review", "room": room}
        with patch.object(restarted.afterparty, "on_ended", wraps=restarted.afterparty.on_ended) as notify:
            restarted.games.change(skip)
            with self.assertRaises(ValueError):
                restarted.games.change(skip)
            notify.assert_called_once()
        self.assertEqual(len(restarted.games.state()["reviews"]), 1)
        options = restarted.bonds(query)["options"]
        self.assertEqual(retry.bonds(query)["options"], options)
        self.assertEqual([entry["round"] for entry in options], [1, 2, 3])
        self.assertFalse(any(entry["saved"] for entry in options))
        self.assertNotIn("本轮协商发言", encode(options))
        ended = Workspace(self.ws.db, self.ws.profiles)
        self.assertEqual(ended.bonds(query)["options"], options)
        public = ended.afterparty.handle(candidates)["data"]["options"]
        self.assertEqual([o["round"] for o in public], [1, 2, 3])
        self.assertTrue(all(o["ref"] is None for o in public))
        for workspace in (retry, ended):
            with workspace.conn() as c:
                self.assertEqual(
                    c.execute("SELECT count(*) FROM wolf_rooms WHERE status='ended'").fetchone()[0], 1
                )
                self.assertEqual([r[0] for r in c.execute("SELECT room FROM ap_feed_ended")], [room])
                for table in ("bond_memories", "ap_feed_refs", "ap_job_tasks", "notes"):
                    self.assertEqual(c.execute("SELECT count(*) FROM " + table).fetchone()[0], 0, table)

    def test_both_campaign_variants_stay_out_of_workspace_restore_and_guest_routes(self):
        host = self.lobby(1)
        standalone = self.local(standalone=True)
        for listener, headers in ((self.guest, self.headers[0]), (standalone, {})):
            for path in ("/api/afterparty", "/api/bonds", "/ap_panel.js", "/ap_host.js"):
                self.request(listener, path, status=404, headers=headers)
            self.request(listener, "/api/afterparty", {"action": "feed.list"}, status=404, headers=headers)
        room = self.ws.games.change({"action": "new", "game_type": "beacon", "seats": self.members})["room"]
        marker = "只属于工作台的潮汐记录"
        self.ws.memory(
            {"agent": self.members[0], "action": "save", "key": "潮汐", "body": marker, "scope": "private"}
        )
        before = self.db.read_bytes()
        campaigns = {}
        for command in (http.DEMO, test_pf_campaign.DEMO):
            key = self.request(standalone, http.API, command)["id"]
            state = self.advance(standalone, key, "prepare", 1)
            self.assertEqual(state, self.request(host, http.API + "?id=" + key))
            self.assertNotIn(marker, encode(state))
            self.assertEqual("pf" in state["game"], command is test_pf_campaign.DEMO)
            self.request(self.guest, http.API + "?id=" + key, status=404, headers=self.headers[0])
            path = self.db.parent / (self.db.name + ".campaigns") / (key + ".sqlite3")
            campaigns[path] = path.read_bytes()
        self.assertEqual(len(campaigns), 2)
        self.assertEqual(self.db.read_bytes(), before)
        report = self.ws.backup({"action": "create", "agent": self.members[0]})
        self.assertTrue(report["verified"])
        folder, target = self.db.parent / "backups" / report["id"], self.db.parent / "s6-copy"
        self.assertEqual({f.name for f in folder.iterdir()}, {"manifest.json", "project.db", "profiles.json"})
        backup.restore_backup(folder, target)
        restored = Workspace(target / "project.db", target / "profiles.json")
        self.assertEqual(restored.games.id, room)
        self.assertTrue(restored.games.table.paused)
        self.assertIn(marker, encode(restored.state(self.members[0], 0, "card")["items"]))
        self.assertEqual(restored.campaigns[http.API].state()["archives"], [])
        self.assertEqual(self.db.read_bytes(), before)
        for path, original in campaigns.items():
            self.assertEqual(path.read_bytes(), original)


class ReturningWitness(unittest.TestCase):
    Harness = test_social_rounds.Conversation
    members = Harness.members
    setUp = Harness.setUp
    start = Harness.start
    finish = Harness.finish
    ratings = Harness.ratings

    def notes(self, agent):
        with self.ws.conn() as c:
            return dict(c.execute("SELECT key,body FROM notes WHERE agent=? AND body IS NOT NULL", (agent,)))

    def test_reinvite_after_merge_and_restore_does_not_retroactively_add_a_witness(self):
        a, b, absent = self.members
        common, restricted, merged = "三人同场自记", "仅两人在场的自记", "合并后只适用于两人的心得"
        self.args[1] = {"card_note": common}
        self.start("round", rounds=None, budget=1)
        self.finish()
        self.ratings(2, 4.92341, 4.37236, 1)
        self.args[4]["leave"] = True
        self.args[5] = {"card_note": restricted, "text": "只有两席时才提起的约定"}
        topic = self.start("free")
        pair = self.finish()
        self.assertEqual(pair["room"]["active_members"], [a, b])
        self.assertEqual(pair["items"][1]["witnesses"], [a, b])
        keys = self.notes(a)
        self.assertCountEqual(keys.values(), [common, restricted])
        origin = {"topic": topic, "line": pair["items"][1]["id"]}
        event = self.ws.bonds(
            {
                "agent": a,
                "action": "save",
                "kind": "event",
                "source": "room",
                "origin": origin,
                "body": "二人认可的经历",
            },
            writing=True,
        )
        self.assertEqual(event["witnesses"], [a, b])
        next_call = len(self.calls) + 1
        self.ratings(next_call, 5, 5)
        self.args[next_call + 2] = {"card_note": merged, "targets": list(keys)}
        self.ws.room.change("send", topic, f"@{a} 请整理两条记录", budget=1)
        self.finish()
        self.assertEqual(self.calls[-1][0], a)
        for text in (common, restricted, event["body"]):
            self.assertIn(text, encode(self.calls[-1][1]))
        self.assertEqual(list(self.notes(a).values()), [merged])
        with self.ws.conn() as c:
            row = c.execute(
                "SELECT previous FROM card_events WHERE agent=? AND action='合并'", (a,)
            ).fetchone()
            self.assertEqual({n["key"]: n["body"] for n in json.loads(row["previous"])}, keys)
        report = self.ws.backup({"action": "create", "agent": a})
        self.assertTrue(report["verified"])
        root = self.ws.db.parent
        copy = root / "rejoined"
        backup.restore_backup(root / "backups" / report["id"], copy)
        self.ws = Workspace(copy / "project.db", copy / "profiles.json")
        self.assertEqual(list(self.notes(a).values()), [merged])
        prior = len(self.calls)
        self.ratings(prior + 1, 5, 5, 5)
        self.ws.room.change("send", topic, f"@{absent} 一起聊聊", budget=1)
        returned = self.finish()
        self.assertEqual(returned["room"]["active_members"], self.members)
        self.assertEqual(returned["items"][-1]["author"], absent)
        self.assertEqual(returned["items"][-1]["witnesses"], self.members)
        self.assertEqual(returned["items"][1]["witnesses"], [a, b])
        inputs = [data for member, data, *_ in self.calls[prior:] if member == absent]
        self.assertEqual(len(inputs), 2)  # rating and speech
        self.assertIn("一起聊聊", encode(inputs[-1]))
        for text in (restricted, merged, event["body"], pair["items"][1]["body"], "4.92341", "4.37236"):
            self.assertNotIn(text, encode(inputs))
        self.assertEqual(self.ws.bonds({"agent": absent})["items"], [])
        self.assertEqual(self.ws.bonds({"agent": a})["items"][0]["witnesses"], [a, b])
        with self.assertRaises(ValueError):
            self.ws.bonds(dict(agent=absent, **origin))
        # A still owns the merged note. Its sources constrain who may be present.
        for guest in (absent, b):
            self.start("round", members=[a, guest], rounds=None, budget=1)
            self.finish()
            self.assertEqual(self.calls[-1][0], a)
            self.assertEqual(merged in encode(self.calls[-1][1]), guest == b)


class RestoredReactions(test_identity_migration.WorkspaceCase):
    api = test_afterparty_e2e.AfterpartyFlow.api
    enable = test_afterparty_e2e.AfterpartyFlow.enable
    confirm = test_afterparty_e2e.AfterpartyFlow.confirm

    def test_damaged_origin_is_excluded_from_model_history_as_well_as_the_album(self):
        pair = ["Alpha", "Beta"]
        games = self.ws.games
        games.change({"action": "new", "game_type": "beacon", "seats": pair})
        games.loop()
        damaged = games.id
        old, ref = self.confirm(round_no=2)
        opinion = "仅与原桌相关的河流印象"
        self.ws.bonds(
            {
                "action": "save",
                "agent": pair[0],
                "kind": "impression",
                "peer": pair[1],
                "source": "game",
                "ref": ref,
                "origin": {"room": damaged, "round": 2},
                "body": opinion,
            },
            writing=True,
        )
        games.change({"action": "new", "game_type": "millions", "seats": pair + ["Gamma"]})
        games.loop()
        healthy, current = self.confirm()

        # Corrupt only a restored copy, leaving the original and backup intact.
        trial = self.restore()
        with trial.conn() as c:
            c.execute("UPDATE wolf_rooms SET data='损坏的单局' WHERE id=?", (damaged,))
        self.ws = ws = Workspace(trial.db, trial.profiles)
        self.assertIsNone(ws.games.state(selected=damaged)["game"])
        self.assertEqual([r["room"] for r in self.api("album.list")["items"]], [games.id])
        rejected = ws.afterparty.handle({"action": "candidate.list", "payload": {"room": damaged}})
        self.assertEqual(rejected["error"]["code"], "stale")

        def check_inputs(scene):
            requests, self.calls = self.calls, []
            with self.subTest(scene=scene):
                self.assertTrue(any(healthy["body"] in r.text for r in requests), "Valid history was lost")
                leaked = {
                    name: sum(marker in r.text for r in requests)
                    for name, marker in (("event", old["body"]), ("opinion", opinion))
                }
                self.assertEqual(
                    leaked, {"event": 0, "opinion": 0}, f"Invalid history in {len(requests)} inputs"
                )

        self.calls.clear()
        ws.room.change("send", members=pair, rounds=1, text="只谈可查证的同场经历")
        self.wait_worker(ws.room)
        check_inputs("group")
        draft = self.api(
            "interview.prepare",
            ref=current,
            request_id="s6-question",
            payload={"members": pair, "host": None, "guest": pair[0], "question": "下次怎样协作？"},
        )
        self.api(
            "interview.start", payload={"id": draft["id"]}, expected_rev=draft["rev"], request_id="s6-start"
        )
        self.wait_worker(ws.room)
        check_inputs("interview about the healthy table")
        test_identity_migration.IdentityMigration.private_message(self, "聊聊可见记录")
        check_inputs("private")
        # Two random decks can legitimately yield identical round summaries.
        # The old team chose power. Have the same pair choose focus this time
        # so even the new table's own review prompts are unambiguous.
        answer = self.answer

        def choose_focus(request):
            reply = answer(request)
            if request.tools == ["play"] and request.data["action"]["op"] == "contribute":
                reply["arguments"]["choice"] = "focus"
            return reply

        ws.games.change({"action": "new", "game_type": "beacon", "seats": pair, "social": True})
        with patch.object(self, "answer", choose_focus):
            ws.games.loop()
        self.assertEqual(ws.games.table.status, "ended")
        fresh = self.api("candidate.list", payload={"room": ws.games.id})["options"]
        self.assertNotIn(old["body"], [row["body"] for row in fresh])
        check_inputs("new social table")

    @patch("ap_host.time", wraps=time)
    def test_recovered_like_receipt_cannot_undo_an_unlike_or_resend_a_timed_out_reply(self, clock):
        # Keep the local accounting day fixed even when running across midnight.
        clock.time.return_value = time.time()
        self.enable()
        self.ws.games.change({"action": "new", "game_type": "beacon", "seats": ["Alpha", "Beta"]})
        self.ws.games.loop()
        self.assertEqual(self.ws.games.table.status, "ended")
        room = self.ws.games.id
        secret = "模拟延迟回执的内部标记"
        observed = []

        def model(board):
            def send(messages, tools):
                observed.append((board.me, encode([messages, tools])))
                if len(observed) == 1:
                    send.on_usage({"total_tokens": 9})
                    return {"name": "share", "arguments": {"body": "先看这一轮的目标。", "emoji": "thinking"}}
                raise TimeoutError(secret)

            return send

        stream = StringIO()
        with patch("ap_host.model_for", model), redirect_stderr(stream), redirect_stdout(stream):
            fact, ref = self.confirm()
            (post,) = self.api("feed.list")["items"]
            self.assertEqual(post["ref"], ref)
            self.assertEqual((post["comments"], post["emoji"]), (0, "thinking"))
            like = {
                "request_id": "s6-like",
                "expected_rev": post["rev"],
                "payload": {"id": post["id"], "liked": True},
            }
            self.api("feed.like", **like)
            self.assertEqual(self.api("feed.list")["items"][0]["likes"], 1)
            self.api(
                "feed.like",
                request_id="s6-unlike",
                expected_rev=post["rev"],
                payload={"id": post["id"], "liked": False},
            )
            self.wait_worker(self.ws.afterparty)
            self.assertEqual(len(observed), 2)
            self.ws = self.restore()
            status = self.api("automation.status")
            self.assertTrue(status["paused"])
            self.assertTrue(self.api("feed.like", **like)["replayed"])
            self.api("automation.resume", expected_rev=status["rev"], request_id="s6-resume")
            self.wait_worker(self.ws.afterparty)
        self.assertEqual(len(observed), 2)
        self.assertNotEqual(observed[0][0], observed[1][0])
        for _, prompt in observed:
            self.assertIn(fact["body"], prompt)
            self.assertNotIn("私聊笔记", prompt)
            self.assertNotIn("本局私记", prompt)
        thread = self.api("feed.detail", payload={"id": post["id"]})
        self.assertEqual(
            (thread["post"]["likes"], thread["post"]["liked"], thread["comments"]), (0, False, [])
        )
        report = self.api("automation.status", payload={"room": room})
        self.assertEqual(report["states"], {"done": 1, "uncertain": 1})
        self.assertEqual(report["room"]["attempts"], 2)
        self.assertEqual(report["today"], {"attempts": 2, "known_tokens": 9, "unknown_tokens": 1})
        self.assertNotIn(secret, encode([thread, report, stream.getvalue()]))
        with self.ws.conn() as c:
            self.assertNotIn(secret, "\n".join(c.iterdump()))
