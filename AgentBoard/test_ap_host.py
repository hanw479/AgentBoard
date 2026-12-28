"""AP1 integration tests with a real archive in a disposable SQLite database."""
from pathlib import Path
from copy import deepcopy
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import ap_host
import bonds
from board import encode
from game_archive import dump_table
from public_rounds import options
from server import Workspace
from test_public_rounds import deal, play_round, MARKER


class SourceAndReceiptTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "synthetic.db"
        self.c = c = self.connect()
        self.team = {a: dict(name="同伴", task_tools=[], enabled=True) for a in ("Alpha", "Beta", "C")}
        c.execute("""CREATE TABLE wolf_rooms(id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
                     size INTEGER, status TEXT, result TEXT, data TEXT, game_type TEXT)""")
        bonds.initialize(c)
        ap_host.initialize_receipts(c)
        table = deal("beacon", ["Alpha", "Beta", None])
        for _ in range(3):
            play_round(table)
        table.skip_review()
        c.execute("""INSERT INTO wolf_rooms(id,size,status,result,data,game_type) VALUES(17,?,?,?,?,?)""",
                  (len(table.players), table.status, table.result, dump_table(table), "beacon"))
        self.fact = options(c, self.team, 17)[1]
        self.record = bonds.save(c, kind="event", source="game", origin={"room": 17, "round": 2},
                                 witnesses=self.fact["witnesses"], body=self.fact["body"])
        self.ref = dict(memory_id=self.record["id"], rev=self.record["rev"])
        c.commit()

    def connect(self):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        self.addCleanup(c.close)
        return c

    def test_authorized_result_is_reconstructed_from_the_game(self):
        value = ap_host.resolve(self.c, self.team, self.ref, ["Alpha", "Beta"])
        self.assertEqual(value, dict(self.fact, room=17, game_type="beacon", ref=self.ref))
        self.assertNotIn(MARKER, encode(value))
        self.assertIn("校光", value["body"])
        self.c.execute("UPDATE wolf_rooms SET status='scoring' WHERE id=17")
        with self.assertRaises(ValueError):
            ap_host.resolve(self.c, self.team, self.ref, ["Alpha"])

    def test_unseen_members_wrong_versions_tampered_text_and_forgetting_block_reuse(self):
        for ref, audience in ((self.ref, ["Alpha", "C"]), (self.ref, "Alpha"),
                              (dict(self.ref, rev=True), []), (dict(self.ref, memory_id=True), []),
                              (dict(self.ref, rev=5), []), (dict(self.ref, body="冒充摘要"), [])):
            with self.subTest(ref=ref, audience=audience), self.assertRaises(ValueError):
                ap_host.resolve(self.c, self.team, ref, audience)
        self.team["Beta"]["enabled"] = False
        with self.assertRaises(ValueError):
            ap_host.resolve(self.c, self.team, self.ref, ["Beta"])
        self.team["Beta"]["enabled"] = True
        self.c.execute("UPDATE bond_memories SET body='私信测试标记'")
        with self.assertRaises(ValueError) as caught:
            ap_host.resolve(self.c, self.team, self.ref, [])
        self.assertNotIn("私信测试标记", str(caught.exception))
        self.c.rollback()
        bonds.forget(self.c, self.record["id"], self.record["rev"])
        with self.assertRaises(ValueError):
            ap_host.resolve(self.c, self.team, self.ref, ["Alpha"])

    def test_only_the_quarantined_room_can_use_a_stored_proof_during_backup(self):
        import ap_feed
        c = self.c
        ap_feed.initialize(c)
        ctx = ap_host.Context(c, self.team)
        ap_feed.on_ended(c, 17)
        self.assertTrue(ap_feed.on_confirmed(c, ctx, self.ref)["ok"])
        c.execute("UPDATE wolf_rooms SET data=X'FF00' WHERE id=17")
        for check in (ap_host.Context(c, self.team, restoring=True, damaged={18}),
                      ap_host.Context(c, self.team, damaged={17})):
            with self.assertRaises(ValueError):
                ap_feed.validate(c, check)
        restoring = ap_host.Context(c, self.team, restoring=True, damaged={17})
        ap_feed.validate(c, restoring)
        c.execute("UPDATE bond_memories SET body='与回执不符'")
        with self.assertRaises(ValueError):
            ap_feed.validate(c, restoring)

    def test_retry_uses_the_committed_result_and_never_copies_the_payload(self):
        req = dict(action="new", request_id="fixture-replay-17", current=0, game_type="beacon",
                   seats=[{"agent": "Alpha"}, {"agent": "Beta"}, None], host_name="合成隐私")
        c = self.c
        c.execute("BEGIN IMMEDIATE")
        self.assertIsNone(ap_host.replay(c, "game.new", req))
        ap_host.remember(c, "game.new", req, room=17)
        c.rollback()
        self.assertIsNone(ap_host.replay(c, "game.new", req))
        with c:
            ap_host.remember(c, "game.new", req, room=17)
        other = self.connect()
        self.assertEqual(ap_host.replay(other, "game.new", dict(reversed(list(req.items())))), {"room": 17})
        for op, bad in (("game.new", dict(req, current=17)), ("game.new", dict(req, seats=[None])),
                        ("bonds.save", req)):
            with self.assertRaises(ValueError):
                ap_host.replay(other, op, bad)
        self.assertNotIn("合成隐私", encode([tuple(r) for r in c.execute("SELECT * FROM ap_host_requests")]))
        ap_host.validate_receipts(c)
        c.execute("UPDATE ap_host_requests SET fingerprint='not-the-original'")
        with self.assertRaises(ValueError):
            ap_host.validate_receipts(c)

    def test_acknowledgement_does_not_recreate_a_forgotten_memory(self):
        data = dict(action="save", request_id="test-confirm-17", agent="Alpha", body=self.fact["body"])
        ap_host.remember(self.c, "bonds.save", data, memory=self.record["id"], rev=self.record["rev"])
        self.assertEqual(ap_host.replay(self.c, "bonds.save", data), self.record)
        bonds.forget(self.c, self.record["id"], self.record["rev"])
        with self.assertRaises(ValueError):
            ap_host.replay(self.c, "bonds.save", data)
        self.assertEqual(self.c.execute("SELECT count(*) FROM bond_memories").fetchone()[0], 0)
        ap_host.validate_receipts(self.c)

    def test_receipt_cannot_be_redirected_to_another_members_same_revision(self):
        items = []
        for agent, peer in (("Alpha", "Beta"), ("Beta", "Alpha")):
            payload = dict(kind="impression", source="game", origin=self.record["origin"],
                           body=agent+"的私人看法", peer=peer)
            entry = bonds.save(self.c, **payload, owner=agent, witnesses=self.record["witnesses"])
            request = dict(payload, action="save", request_id="note-"+agent, agent=agent)
            ap_host.remember(self.c, "bonds.save", request, memory=entry["id"], rev=entry["rev"])
            items.append((request, entry))
        first, second = items
        ap_host.validate_receipts(self.c)
        self.assertEqual(ap_host.replay(self.c, "bonds.save", first[0])["body"], first[1]["body"])
        self.c.execute("UPDATE ap_host_requests SET memory=? WHERE request_id=?",
                       (second[1]["id"], first[0]["request_id"]))
        with self.assertRaises(ValueError):
            ap_host.validate_receipts(self.c)
        with self.assertRaises(ValueError):
            ap_host.replay(self.c, "bonds.save", first[0])


class WorkspaceEvents(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        path = root / "profiles.json"
        self.team = {k: dict(name="同伴", task_tools=[], enabled=True, model="offline",
                            provider="openai", connection="fixture", style=k+"的表达",
                            instructions="私有补充不得出现") for k in ("Alpha", "Beta", "Gamma")}
        path.write_text(encode(self.team), "utf-8")
        self.ws = Workspace(root/"test.db", path)
        self.host = self.ws.afterparty
        self.addCleanup(self.wait_worker)
        model = patch("ap_host.model_for", side_effect=self.model)
        self.calls = []
        model.start()
        self.addCleanup(model.stop)

    def model(self, board):
        owner = board.me

        def send(messages, tools):
            self.calls.append((owner, messages, tools))
            send.on_usage({"total_tokens": 13})
            return dict(name="share", arguments={"body":f"第{len(self.calls)}次聊公开校光。", "emoji":"thinking"})
        return send

    def wait_worker(self):
        worker = self.host.worker
        if worker:
            worker.join(5)
            self.assertFalse(worker.is_alive())

    def ended(self, *, announce=True, early=False, partner="Beta"):
        t = deal("beacon", ["Alpha", partner, None])
        if early:
            from game_registry import GAMES
            play_round(t)
            t.finish(GAMES["beacon"].early_end)
        else:
            while t.status == "playing":
                play_round(t)
            t.skip_review()
        with self.ws.conn() as c:
            room = c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                VALUES(?,?,?,?,?)""", (3, t.status, t.result, dump_table(t), "beacon")).lastrowid
            if announce:
                self.host.on_ended(c, room)
                self.host.on_ended(c, room)
            fact = options(c, self.team, room)[0]
        return dict(action="save", kind="event", agent="Alpha", body=fact["body"], source="game",
                    origin=dict(room=room, round=1), request_id=f"confirm-{room}")

    def api(self, action, **extra):
        response = self.host.handle(dict(action=action, **extra))
        self.assertTrue(response["ok"], response)
        return response["data"]

    def enable(self):
        current = self.api("automation.status")
        self.assertFalse(current["enabled"])
        self.api("automation.configure", payload=dict(enabled=True), expected_rev=current["rev"],
                 request_id="enable")

    def test_old_manual_duplicate_and_early_confirmations_cannot_trigger_generation(self):
        first = self.ended()
        saved = self.ws.bonds(first, writing=True)
        self.enable()
        self.assertEqual(self.ws.bonds(first, writing=True), saved)
        self.assertEqual(self.ws.bonds(dict(first, request_id="different"), writing=True), saved)
        for data in (self.ended(announce=False), self.ended(early=True)):
            self.ws.bonds(data, writing=True)
        self.wait_worker()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.api("automation.status")["today"]["attempts"], 0)

    def test_card_links_only_the_confirmed_review_of_this_exact_member_and_version(self):
        games = self.ws.games
        with patch("game_service.Games.start"):
            games.change(dict(action="new", game_type="beacon", seats=["Alpha", "Beta"]))
            t = deepcopy(games.table)
            while t.status == "playing":
                play_round(t)
            games.commit(t)
            with self.ws.conn() as c:
                self.assertEqual(c.execute("SELECT count(*) FROM ap_feed_ended").fetchone()[0], 0)
            with patch("game_service.play", return_value=dict(
                    choice="review", round=1, suggestion="下次先核对每项的缺口，再决定如何分工。")):
                games.loop()
            self.assertEqual(games.table.status, "ended")
            with self.ws.conn() as c:
                self.assertEqual(c.execute("SELECT room FROM ap_feed_ended").fetchone()[0], 1)
            review = dict(action="confirm_review", agent="Alpha", room=1, rev=1, request_id="accept-1")
            saved = games.change(review)
        entry, = self.ws.state("Alpha", 0, "card")["items"]
        self.assertEqual(entry["review_origin"], dict(room=1, round=1, game_type="beacon"))
        self.ws.memory(dict(action="save", agent="Beta", key=saved["key"], body=entry["body"],
                            scope="shared", source=entry["source"]))
        self.assertNotIn("review_origin", self.ws.state("Beta", 0, "card")["items"][0])
        self.ws.memory(dict(action="save", agent="Alpha", rev=saved["rev"], key=saved["key"],
                            body="已经由房主修订", source=entry["source"], scope="shared"))
        self.assertNotIn("review_origin", self.ws.state("Alpha", 0, "card")["items"][0])
        history = self.ws.state("Alpha", 0, "card")["events"]["items"]
        original, = [e for e in history if e["rev"] == saved["rev"]]
        self.assertEqual(original["review_origin"], entry["review_origin"])
        self.assertFalse(any("review_origin" in e for e in history if e["rev"] != saved["rev"]))

    def test_unavailable_queue_head_does_not_hide_another_room(self):
        self.enable()
        self.wait_worker()
        with self.ws.lock:
            self.remember()
            self.ws.bonds(self.ended(partner="Gamma"), writing=True)
            for name in ("Alpha", "Beta"):
                self.api("feed.mute", payload=dict(member=name, muted=True), request_id="mute-"+name)
        self.wait_worker()
        self.assertEqual([name for name, *_ in self.calls], ["Gamma"])
        self.assertEqual(self.api("automation.status")["queued"], 0)

    def test_disabled_witness_preserves_owner_history_without_distribution(self):
        self.enable()
        record = self.ended()
        self.team["Beta"]["enabled"] = False
        self.ws.profiles.write_text(encode(self.team), "utf-8")
        self.assertFalse(self.api("candidate.list", payload={"room": 1})["automatic"])
        saved = self.ws.bonds(record, writing=True)
        self.assertEqual(saved["witnesses"], ["Alpha", "Beta"])
        ref = dict(memory_id=saved["id"], rev=saved["rev"])
        self.wait_worker()
        self.assertEqual(self.api("album.detail", ref=ref)["witnesses"], ["Alpha", "Beta"])
        archived, = self.api("album.list", payload={"member":"Beta"})["items"]
        self.assertEqual(archived["ref"], ref)
        self.assertEqual(self.api("relation.overview")["items"], [])
        self.assertFalse(self.host.handle(dict(action="relation.overview", card_owner="Beta",
                                              payload={"owner":"Beta"}))["ok"])
        self.assertFalse(self.host.handle(dict(action="feed.post", ref=ref, request_id="post",
                                               payload=dict(body="不可发布")))["ok"])
        self.assertFalse(self.calls)

    def test_one_damaged_room_does_not_distort_counts_or_hide_healthy_history(self):
        self.remember()
        self.remember()
        pair = dict(owner="Alpha", peer="Beta")

        def valid_rooms():
            edge, = self.api("relation.overview", payload=pair)["items"]
            events = self.api("relation.timeline", payload=pair)["items"]
            rooms = self.api("album.list")["items"]
            self.assertEqual(len(events), edge["shared_games"])
            self.assertEqual([r["room"] for r in events], [r["room"] for r in rooms])
            return {r["room"] for r in rooms}

        self.assertEqual(valid_rooms(), {1, 2})
        for broken in (1, 2):
            with self.ws.conn() as c:
                data, = c.execute("SELECT data FROM wolf_rooms WHERE id=?", (broken,)).fetchone()
                c.execute("UPDATE wolf_rooms SET data=X'FF00' WHERE id=?", (broken,))
            self.assertEqual(valid_rooms(), {1, 2} - {broken})
            with self.ws.conn() as c:
                c.execute("UPDATE wolf_rooms SET data=? WHERE id=?", (data, broken))
            self.assertEqual(valid_rooms(), {1, 2})

    def test_directory_ids_work_for_source_interview_and_invitation(self):
        partner = "guest:" + "伙伴" * 130 + "🧑‍🚀"
        self.team[partner] = dict(self.team["Beta"])
        self.team["z" * 129] = dict(self.team["Gamma"])
        self.ws.profiles.write_text(encode(self.team), "utf-8")
        saved = self.ws.bonds(self.ended(partner=partner), writing=True)
        ref = dict(memory_id=saved["id"], rev=saved["rev"])
        self.assertEqual(self.api("album.detail", ref=ref)["witnesses"], ["Alpha", partner])
        draft = self.api("interview.prepare", ref=ref, request_id="interview")
        invite = self.api("invite.propose", ref=ref, request_id="propose")
        self.assertEqual(draft["members"], ["Alpha", partner])
        self.assertEqual(invite["config"]["members"], draft["members"])

    def test_author_renamed_while_reply_pending_discards_result_but_keeps_cost(self):
        self.enable()
        self.wait_worker()
        pending, release = threading.Event(), threading.Event()
        def delayed(messages, tools):
            self.calls.append(messages)
            delayed.on_usage({"total_tokens": 9})
            if len(self.calls) == 2:
                pending.set()
                if not release.wait(5):
                    raise TimeoutError()
            return dict(name="share", arguments=dict(body="公开交流"))
        with patch("ap_host.model_for", return_value=delayed):
            try:
                self.remember()
                self.assertTrue(pending.wait(5))
                post, = self.api("feed.list")["items"]
                author = post["author"]
                card = self.ws.state(author, 0, "card")["card"]
                self.ws.save_card(author, dict(card, name="新称呼"), card)
            finally:
                release.set()
                self.wait_worker()
        self.assertEqual(self.api("feed.list")["items"][0]["comments"], 0)
        self.assertEqual(self.api("automation.status")["today"]["known_tokens"], 18)
        self.assertEqual(len(self.calls), 2)

    def test_another_workspace_stops_automation_while_the_adapter_is_being_built(self):
        other = Workspace(self.ws.db, self.ws.profiles)
        self.enable()
        self.wait_worker()
        stopped = []
        def adapter(board):
            current = other.afterparty.handle(dict(action="automation.status"))["data"]
            stopped.append(other.afterparty.handle(dict(action="automation.configure", request_id="stop-2",
                payload={"enabled":False}, expected_rev=current["rev"])))
            return self.model(board)
        with patch("ap_host.model_for", side_effect=adapter):
            self.remember()
            self.wait_worker()
        self.assertEqual([result["ok"] for result in stopped], [True])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.api("automation.status")["today"]["attempts"], 1)
        self.assertFalse(self.api("feed.list")["items"])

    def test_remembering_rejects_a_changed_estimate_before_queueing(self):
        record = dict(self.ended(), automation_rev=self.api("automation.status")["rev"])
        self.enable()
        with self.assertRaises(ValueError):
            self.ws.bonds(record, writing=True)
        with self.ws.conn() as c:
            self.assertFalse(c.execute("SELECT 1 FROM bond_memories").fetchone())
        record["automation_rev"] = self.api("automation.status")["rev"]
        self.ws.bonds(record, writing=True)
        self.wait_worker()
        self.assertEqual(len(self.calls), 3)

    def test_one_command_id_cannot_write_both_a_post_and_an_interview(self):
        ref = self.remember()
        for i, first in enumerate(("feed", "interview")):
            commands = [dict(action="feed.post", payload=dict(body="只发布一次")),
                        dict(action="interview.prepare", ref=ref)]
            if first == "interview":
                commands.reverse()
            result = [self.host.handle(dict(cmd, request_id=f"same-{i}")) for cmd in commands]
            self.assertTrue(result[0]["ok"], result)
            self.assertEqual(result[1].get("error", {}).get("code"), "duplicate")
        self.assertEqual(len(self.api("feed.list")["items"]), 1)
        self.assertEqual(len(self.api("interview.list")["items"]), 1)

    def test_one_confirmation_makes_one_post_two_public_replies_and_no_restart_replay(self):
        self.enable()
        record = self.ended()
        saved = self.ws.bonds(record, writing=True)
        self.assertEqual(self.ws.bonds(record, writing=True), saved)
        self.wait_worker()
        self.assertEqual(len(self.calls), 3)
        self.assertNotEqual(self.calls[0][0], self.calls[1][0])
        for actor, messages, tools in self.calls:
            self.assertEqual([t["name"] for t in tools], ["share"])
            self.assertIn(actor+"的表达", messages[0]["content"])
            self.assertIn(record["body"], messages[1]["content"])
            for hidden in (MARKER,"私有补充","Gamma","fixture","offline","个人贡献值"):
                self.assertNotIn(hidden, encode(messages))
        post, = self.api("feed.list")["items"]
        self.assertEqual(post["comments"], 2)
        self.assertTrue(post["generated"])
        for item in [post, *self.api("feed.detail", payload={"id":post["id"]})["comments"]]:
            self.assertEqual((item["room"], item["round"], item["game_type"]), (1, 1, "beacon"))
            self.assertEqual((item["visibility"], item["committed"], item["authorized"], item["hidden"]),
                             ("public", True, True, False))
            self.assertEqual(item["emoji"], "thinking")
        self.assertEqual(post["ref"], dict(memory_id=saved["id"], rev=1))
        today = self.api("automation.status")["today"]
        self.assertEqual((today["attempts"],today["known_tokens"]), (3,39))
        other = Workspace(self.ws.db, self.ws.profiles)
        self.assertTrue(other.afterparty.handle(dict(action="automation.status"))["data"]["paused"])
        self.assertEqual(len(self.calls), 3)
        self.ws.bonds(dict(action="forget", agent="Beta", id=saved["id"], rev=1,
                           request_id="forget"), writing=True)
        self.assertEqual(self.api("feed.list")["items"], [])
        with self.assertRaises(ValueError):
            self.ws.bonds(record, writing=True)

    def test_ending_lists_verified_public_rounds_without_creating_a_memory_or_running_a_job(self):
        self.enable()
        record = self.ended()
        read = dict(action="candidate.list", payload={"room":1})
        with self.ws.conn() as c:
            before = tuple(c.execute("SELECT count(*) FROM " + table).fetchone()[0]
                           for table in ("ap_feed_refs", "ap_job_tasks", "bond_memories"))
        result = self.host.handle(read)
        self.assertTrue(result["ok"], result)
        options = result["data"]["options"]
        self.assertEqual([o["round"] for o in options], [1,2,3])
        self.assertEqual(options[0]["body"], record["body"])
        for option in options:
            self.assertEqual(option.keys(), {"round","room","body","game_type","witnesses",
                                             "status","early","verified","ref"})
            self.assertEqual(option["witnesses"], ["Alpha","Beta"])
            self.assertEqual((option["verified"], option["status"], option["ref"]), (True,"ended",None))
        self.assertNotIn(MARKER, encode(result))
        with self.ws.conn() as c:
            self.assertEqual(before, tuple(c.execute("SELECT count(*) FROM " + table).fetchone()[0]
                                           for table in ("ap_feed_refs", "ap_job_tasks", "bond_memories")))
        for payload in ({"room":True},{"room":0},{"room":1,"god":True},{"room":1,"witnesses":[]},
                        {"room":2},{"room":"1"}):
            self.assertFalse(self.host.handle(dict(read, payload=payload))["ok"])
        self.assertEqual(self.calls, [])
        first = self.ws.bonds(record, writing=True)
        self.wait_worker()
        found = self.host.handle(read)["data"]["options"]
        self.assertEqual(found[0]["ref"], dict(memory_id=first["id"],rev=first["rev"]))
        self.assertFalse(any(o["ref"] for o in found[1:]))

    def test_pause_or_forget_while_unlocked_discards_the_late_reply_but_counts_its_usage(self):
        self.enable()
        for stop in ("forget", "pause"):
            started, release = threading.Event(), threading.Event()
            def slow(messages, tools):
                started.set()
                release.wait(5)
                slow.on_usage(dict(total_tokens=11))
                return dict(name="share", arguments=dict(body="绝不能出现的迟到结果"))
            with patch("ap_host.model_for", return_value=slow):
                saved = self.ws.bonds(self.ended(), writing=True)
                try:
                    self.assertTrue(started.wait(3))
                    with self.ws.conn() as c:
                        c.execute("PRAGMA busy_timeout=1")
                        c.execute("BEGIN IMMEDIATE")
                    if stop == "forget":
                        self.ws.bonds(dict(action="forget", agent="Alpha", id=saved["id"], rev=saved["rev"]),
                                      writing=True)
                    else:
                        rev = self.api("automation.status")["rev"]
                        self.api("automation.pause", request_id="stop", expected_rev=rev)
                finally:
                    release.set()
                    self.wait_worker()
                self.assertEqual(self.api("feed.list")["items"], [])
        stats = self.api("automation.status")
        self.assertEqual(stats["today"]["attempts"], 2)
        self.assertEqual(stats["today"]["known_tokens"], 22)
        self.assertEqual(stats["uncertain"], 2)


    def remember(self):
        origin = self.ended()
        saved = self.ws.bonds(origin, writing=True)
        return dict(memory_id=saved["id"], rev=saved["rev"])

    def test_owner_and_member_hosts_keep_their_roles_without_replaying_the_worker(self):
        ref = self.remember()
        with patch.object(self.ws.room, "after_interview") as run, \
                patch.object(self.ws.room, "change", wraps=self.ws.room.change) as change:
            for index, host in enumerate((None, "Beta")):
                first = self.api("interview.prepare", ref=ref, request_id=f"prepare-{index}",
                                 payload=dict(members=["Alpha","Beta"], host=host,
                                              guest="Alpha", question="下次先看哪一项？"))
                command = dict(request_id=f"start-{index}", expected_rev=first["rev"],
                               payload=dict(id=first["id"]))
                opened = self.api("interview.start", **command)
                self.assertEqual(opened, self.api("interview.start", **command))
                self.assertEqual(run.call_count, index + 1)
                self.assertEqual(change.call_count, 1)
                self.assertEqual(change.call_args.args, ("interview",))
                topic = opened["topic_id"]
                run.assert_called_with(topic)
                view = self.ws.state("Beta", topic, "room")
                info = view["room"]["interview"]
                self.assertEqual((info["host"], info["guest"], info["ref"]), (host, "Alpha", ref))
                self.assertIn("校光", info["body"])
                self.assertEqual([m["body"] for m in view["items"]], [] if host else ["下次先看哪一项？"])
                self.assertNotIn(MARKER, encode(view["items"]))
                blocked = self.api("interview.prepare", ref=ref, request_id=f"another-{index}")
                self.assertEqual(blocked["blockers"][0]["code"], "topic_busy")
                self.ws.room.change("stop", topic)
                change.reset_mock()

    def test_ignored_host_receipt_never_commits_a_partial_memory(self):
        record = self.ended()
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER no_receipt BEFORE INSERT ON ap_host_requests
                         BEGIN SELECT RAISE(IGNORE);END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.ws.bonds(record, writing=True)
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM bond_memories").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT count(*) FROM ap_feed_refs").fetchone()[0], 0)
            c.execute("DROP TRIGGER no_receipt")
        self.ws.bonds(record, writing=True)

    def hold_connection(self, change):
        import http.client
        from test_openai_model import LoopbackCase

        other = Workspace(self.ws.db, self.ws.profiles)
        self.enable()
        self.wait_worker()
        relay = LoopbackCase()
        self.addCleanup(relay.doCleanups)
        relay.setUp()
        model = relay.load()
        ready, release = threading.Event(), threading.Event()
        connect = http.client.HTTPConnection.connect

        def hold(conn):
            connect(conn)
            ready.set()
            if not release.wait(5):
                raise TimeoutError

        with patch.object(http.client.HTTPConnection, "connect", hold), patch("ap_host.model_for", return_value=model):
            ref = self.remember()
            try:
                self.assertTrue(ready.wait(3))
                self.assertEqual(relay.requests, [])
                change(other, ref)
            finally:
                release.set()
                self.wait_worker()
        self.assertEqual(len(relay.requests), 0)
        self.assertEqual(model.calls, 0)
        self.assertEqual(self.api("feed.list")["items"], [])
        self.assertEqual(self.api("automation.status")["today"]["attempts"], 1)

    def test_pausing_in_another_workspace_during_connect_prevents_the_post(self):
        def pause(ws, ref):
            result = ws.afterparty.handle(dict(action="automation.pause", request_id="elsewhere", expected_rev=2))
            self.assertTrue(result["ok"])
        self.hold_connection(pause)

    def test_forgetting_in_another_workspace_during_connect_prevents_the_post(self):
        def forget(ws, ref):
            ws.bonds(dict(action="forget", agent="Alpha", id=ref["memory_id"], rev=ref["rev"]), writing=True)
        self.hold_connection(forget)

    def test_changing_a_witness_during_connect_prevents_the_post(self):
        def rename(ws, ref):
            profiles = ws.config()
            profiles["Alpha"]["name"] = "改名后的目击者"
            ws.profiles.write_text(encode(profiles), encoding="utf-8")
        self.hold_connection(rename)

    def test_disconnect_after_dispatch_cannot_be_retried_as_a_known_failure(self):
        import ap_jobs
        from test_openai_model import LoopbackCase

        relay = LoopbackCase()
        self.addCleanup(relay.doCleanups)
        relay.setUp()
        self.enable()
        self.wait_worker()
        relay.reply = None
        relay.release.set()
        with patch("ap_host.model_for", return_value=relay.load()):
            self.remember()
            self.wait_worker()
        self.assertEqual(len(relay.requests), 1)
        report = self.api("automation.status")
        self.assertEqual(report["states"], {"uncertain": 1})
        self.assertEqual(report["today"]["attempts"], 1)
        self.assertEqual(report["today"]["unknown_tokens"], 1)
        with self.ws.conn() as c:
            job, = c.execute("SELECT id FROM ap_job_tasks").fetchone()
        with patch.object(self.host, "_generate") as send:
            reply = ap_jobs.step(self.host.transaction, send, retry_of=job)
            send.assert_not_called()
        self.assertEqual(reply["error"]["code"], "conflict")
        self.assertEqual(self.api("feed.list")["items"], [])

    def test_another_writer_delays_only_settlement_and_not_the_workspace(self):
        from contextlib import contextmanager

        self.api("automation.configure", payload=dict(enabled=True, comments=False),
                 expected_rev=1, request_id="only-one-post")
        self.wait_worker()
        ready, returned, writing = (threading.Event() for _ in range(3))
        generate = self.host._generate
        connect = self.ws.conn

        def call(*args):
            reply = generate(*args)
            ready.set()
            if not returned.wait(5):
                raise TimeoutError
            return reply

        @contextmanager
        def observed():
            with connect() as c:
                def trace(sql):
                    if returned.is_set() and sql == "BEGIN IMMEDIATE":
                        writing.set()
                c.set_trace_callback(trace)
                yield c

        with patch.object(self.host, "_generate", side_effect=call), patch.object(self.ws, "conn", observed):
            self.remember()
            self.assertTrue(ready.wait(3))
            with connect() as rival:
                rival.execute("BEGIN IMMEDIATE")
                returned.set()
                self.assertTrue(writing.wait(3))
                # The worker is waiting on a real SQLite write lock. It must
                # let an unrelated foreground action through in the meantime.
                self.assertTrue(self.ws.lock.acquire(timeout=0.8))
                self.ws.lock.release()
            self.wait_worker()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.api("automation.status")["today"]["known_tokens"], 13)
        self.assertEqual(len(self.api("feed.list")["items"]), 1)

    def test_unsettled_charge_reports_a_warning_instead_of_another_wake_up(self):
        calls = []

        def step(*args):
            calls.append(1)
            if len(calls) == 1:
                self.host.notify()
            return {"ok":False, "unsettled":True, "error":{"code":"busy"}}

        with patch("ap_jobs.step", side_effect=step):
            self.host.notify()
            self.wait_worker()
        self.assertEqual(len(calls), 1)
        self.assertIsNone(self.host.worker)
        self.assertIn("用量", self.api("automation.status")["warning"])

    def test_notification_failure_cannot_turn_a_commit_into_a_failed_request(self):
        self.enable()
        self.wait_worker()
        record = self.ended()
        with patch("threading.Thread.start", side_effect=RuntimeError("模拟线程不足")):
            saved = self.ws.bonds(record, writing=True)
        self.assertIsNone(self.host.worker)
        self.assertEqual(self.ws.bonds(record, writing=True), saved)
        self.assertEqual(self.calls, [])
        status = self.api("automation.status")
        self.assertEqual(status["queued"], 1)
        self.assertIn("warning", status)
        self.assertNotIn("模拟线程", status["warning"])
        self.api("automation.pause", payload={}, expected_rev=status["rev"], request_id="pause-again")
        self.api("automation.resume", payload={}, expected_rev=status["rev"]+1, request_id="resume-again")
        self.wait_worker()
        self.assertEqual(len(self.calls), 3)
        self.assertNotIn("warning", self.api("automation.status"))

    def test_atomic_lobby_replacement_retry_and_original_receipts_survive_restart(self):
        ref = self.remember()
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        self.host = self.ws.afterparty
        proposal = self.api("invite.propose", ref=ref, request_id="original-invitation")
        self.assertEqual(proposal["config"]["members"], ["Alpha","Beta"])
        picked = self.api("invite.accept", expected_rev=proposal["rev"], payload={"id":proposal["id"]},
                          request_id="accept-original")
        self.assertTrue(picked["can_confirm"])
        self.assertEqual(self.ws.games.id, 1)
        new = dict(action="new", game_type="millions", invite=dict(id=picked["id"], rev=picked["rev"]),
                   current=1, seats=[None, {"agent":"Alpha"}, {"agent":"Gamma"}], request_id="cross-game")
        with patch("game_service.Games.start"):
            self.api("feed.post", payload={"body":"只发一次"}, request_id="post-id")
            for used in ("post-id", "ap-s2:reserved", "ap-decline:reserved"):
                with self.assertRaises(ValueError):
                    self.ws.games.change(dict(new, request_id=used))
            with patch("ap_actions.consume", side_effect=ValueError("模拟存储中断")), self.assertRaises(ValueError):
                self.ws.games.change(new)
            with self.ws.conn() as c:
                c.execute("""CREATE TRIGGER no_receipt BEFORE INSERT ON ap_host_requests
                             BEGIN SELECT RAISE(IGNORE);END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.ws.games.change(new)
            with self.ws.conn() as c:
                self.assertEqual(c.execute("SELECT count(*) FROM wolf_rooms").fetchone()[0], 1)
                c.execute("DROP TRIGGER no_receipt")
            self.assertEqual(self.ws.games.id, 1)
            self.assertEqual(self.api("invite.list")["items"][0]["status"], "accepted")
            real = self.ws.games.change(new)
            self.assertEqual(real, {"room":2})
            self.assertEqual(self.ws.games.change(new), real)
            with self.assertRaises(ValueError):
                self.ws.games.change(dict(new, request_id="second-button"))
        self.assertEqual(self.api("invite.list")["items"][0]["room_id"], 2)
        self.assertEqual(self.ws.games.change(new), real)
        self.assertEqual(Workspace(self.ws.db, self.ws.profiles).games.change(new), real)
        with self.ws.conn() as c:
            data, = c.execute("SELECT data FROM wolf_rooms WHERE id=2").fetchone()
            self.assertNotIn("不得转存", data)
            self.assertNotIn("校光", data)
            self.assertNotIn("memory_id", data)
            self.assertEqual(c.execute("SELECT count(*) FROM wolf_rooms").fetchone()[0], 2)

        import backup
        import ap_actions
        self.assertTrue(backup.create_local_backup(self.ws.db, self.ws.profiles)["verified"])
        with self.ws.conn() as c:
            # Both receipts are independently valid. Only a cross-check with
            # the consumed invitation can detect the unrelated request ID.
            c.execute("DELETE FROM ap_host_requests WHERE room=2")
            ap_host.remember(c, "game.new", dict(new, request_id="other-new-game"), room=2)
            ap_actions.validate(c)
            ap_host.validate_receipts(c)
        with self.assertRaises(backup.BackupError):
            backup.create_local_backup(self.ws.db, self.ws.profiles)

    def test_auction_replay_prefills_the_recorded_rule_without_reusing_game_state(self):
        for random_leader in (False, True):
            with self.subTest(random_leader=random_leader):
                t = deal("millions", ["Alpha", "Beta", None], random_leader=random_leader)
                while t.status == "playing":
                    play_round(t)
                t.skip_review()
                with self.ws.conn() as c:
                    room = c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                        VALUES(3,'ended',?,?,'millions')""", (t.result, dump_table(t))).lastrowid
                    self.host.on_ended(c, room)
                    choice = options(c, self.team, room)[0]
                saved = self.ws.bonds(dict(action="save", agent="Alpha", kind="event", source="game",
                    body=choice["body"], origin=dict(room=room, round=1), request_id=f"round-{room}"), writing=True)
                ref = dict(memory_id=saved["id"], rev=saved["rev"])
                draft = self.api("invite.propose", ref=ref, request_id=f"again-{room}")
                accepted = self.api("invite.accept", expected_rev=draft["rev"], payload={"id":draft["id"]},
                                    request_id=f"confirm-{room}")
                result = self.api("invite.prefill", expected_rev=accepted["rev"], payload={"id":draft["id"]})
                self.assertEqual(result["config"], dict(game_type="millions", members=["Alpha","Beta"],
                    host=True, guests=0, options=dict(no_repeat=False, random_leader=random_leader)))
                self.assertIs(result["config"]["options"]["random_leader"], random_leader)

    def test_one_invite_can_suggest_a_different_game_with_an_eligible_public_roster(self):
        self.api("automation.configure", payload=dict(enabled=True, invites=True), expected_rev=1,
                 request_id="invite-cross-game")
        def suggest(messages, tools):
            self.calls.append((messages, tools))
            return dict(name="share", arguments=dict(invite=True, invite_game="millions"))
        with patch("ap_host.model_for", return_value=suggest):
            self.remember()
            self.wait_worker()
        self.assertEqual(len(self.calls), 1)
        messages, tools = self.calls[0]
        choices = tools[0]["parameters"]["properties"]["invite_game"]["enum"]
        self.assertCountEqual(choices, ["millions", "beacon"])
        self.assertNotIn("Gamma", encode(messages))
        invitation, = self.api("invite.list")["items"]
        self.assertEqual(invitation["status"], "pending")
        self.assertEqual(invitation["initiator"]["kind"], "member")
        self.assertEqual(invitation["config"], dict(game_type="millions", members=["Alpha","Beta"],
                                                   host=True, guests=0, options={}))
        self.assertEqual(self.api("automation.status")["today"]["attempts"], 1)
        self.assertEqual(self.api("feed.list")["items"], [])
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM wolf_rooms").fetchone()[0], 1)

    def test_an_automatic_proposal_can_be_declined_in_a_normal_reply_without_booking_a_table(self):
        self.api("automation.configure", payload=dict(enabled=True, invites=True), expected_rev=1,
                 request_id="invite-yes")
        def respond(messages, tools):
            self.calls.append((messages, tools))
            props = tools[0]["parameters"]["properties"]
            if "invite" in props:
                return dict(name="share", arguments=dict(body="一起再试一次？", invite=True))
            return dict(name="share", arguments=dict(decline=True))
        with patch("ap_host.model_for", return_value=respond):
            self.remember()
            self.wait_worker()
        self.assertEqual(len(self.calls), 2)
        self.assertIn("decline", self.calls[-1][1][0]["parameters"]["properties"])
        self.assertNotIn("job_id", encode(self.calls))
        self.assertEqual(self.api("invite.list")["items"][0]["status"], "declined")
        self.assertEqual(self.api("automation.status")["today"]["attempts"], 2)
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM wolf_rooms").fetchone()[0], 1)
