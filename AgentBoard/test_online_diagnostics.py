"""Temporary player listener and synthetic seats only. Never start models or tunnels."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from board import encode
from online import COOKIE, Guests, PlayerHandler, Route, token
from server import Workspace


class OnlineDiagnostics(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        profiles = root / "profiles.json"
        profiles.write_text(encode({k: dict(name=k, task_tools=[], provider="openai",
                                            model="fixture", connection="offline") for k in ("Beta", "Alpha")}), "utf8")
        self.ws = Workspace(root / "test.db", profiles)
        self.games, self.net = self.ws.games, self.ws.online
        for guard in (patch.object(self.games, "start"), patch.object(self.net, "spawn")):
            guard.start()
            self.addCleanup(guard.stop)
        self.select("cloudflare", "https://first.example")
        self.net.invite = token()

    def select(self, provider, origin):
        route = Route(provider, "tested", origin, 53)
        self.net.routes = {provider: route}
        self.net.select(route)

    def deal(self, game="beacon", count=2):
        self.sessions = [self.net.join(dict(name=f"测试员{i}", invite=self.net.invite))
                         for i in range(count + 1)]
        self.peers = [self.net.sessions[s] for s in self.sessions]
        self.games.change(dict(action="new", game_type=game, random_leader=False,
                               seats=["guest:" + p for p in self.peers[:count]]))

    def recover(self, index):
        ticket = self.net.change(dict(action="ticket", peer=self.peers[index]))["url"].split("#back-")[1]
        body = dict(invite=ticket, joinId=f"{index + 1:048x}")
        session = self.net.join(body)
        self.assertEqual(session, self.net.join(body))
        self.assertRaises(PermissionError, self.net.join, dict(invite=ticket))
        self.assertRaises(PermissionError, self.net.poll, self.sessions[index])
        self.sessions[index] = session
        view = self.net.poll(session)
        self.assertEqual(view["game"]["me"], index + 1)
        return view

    def listen(self):
        http = self.net.http = Guests(("127.0.0.1", 0), PlayerHandler)
        http.gateway, http.check = self.net, token()
        Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

    def request(self, path, body=None, session="", origin="https://first.example"):
        conn = HTTPConnection("127.0.0.1", self.net.http.server_port, timeout=4)
        try:
            headers = {"Host": "first.example", "Content-Type": "application/json",
                       "Origin": origin, "Cookie": f"{COOKIE}={session}"}
            conn.request("POST" if body is not None else "GET", path,
                         encode(body).encode() if body is not None else None, headers)
            response = conn.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if body is not None else raw, response.headers
        finally:
            conn.close()

    def block_pauses(self):
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER prevent_pause BEFORE UPDATE ON wolf_rooms
                         BEGIN SELECT RAISE(ABORT, 'private storage failure'); END""")

    def allow_pauses(self):
        with self.ws.conn() as c:
            c.execute("DROP TRIGGER prevent_pause")

    def test_stop_still_pauses_locally_when_the_archive_cannot_be_written(self):
        self.deal()
        before = self.games.saved
        rev = self.games.table.rev
        self.block_pauses()
        self.net.change(dict(action="stop"))
        self.assertEqual(self.net.phase, "off")
        self.assertFalse(self.net.sessions)
        self.assertTrue(self.games.cancel.is_set())
        self.assertTrue(self.games.table.paused)
        self.assertEqual(self.games.table.rev, rev + 1)
        self.assertIn("存储", self.games.table.error)
        self.assertNotIn("private", self.games.table.error)
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT CAST(data AS BLOB) FROM wolf_rooms").fetchone()[0], before)
        self.assertEqual(self.games.saved, before)
        self.allow_pauses()
        self.select("cloudflare", "https://next.example")
        first = self.recover(0)
        self.assertNotIn("存储", first["game"]["error"])
        self.assertNotIn("private", encode(first))
        resume = dict(action="resume", room=self.games.id)
        with self.assertRaisesRegex(ValueError, "重连"):
            self.games.change(resume)
        self.recover(1)
        self.games.change(resume)
        self.assertFalse(self.games.table.paused)
        self.assertFalse(self.games.table.error)
        self.net.poll(self.sessions[0], dict(room=self.games.id, rev=self.games.table.rev,
                                             choice="say", text="继续行动"))
        self.assertEqual(self.games.table.queue[0], ["talk", 2])

    def test_disconnect_during_model_call_never_commits_a_late_move_after_storage_recovers(self):
        session = self.net.join(dict(name="等候席", invite=self.net.invite))
        self.games.change(dict(action="new", game_type="millions", random_leader=False,
                               seats=["Beta", "guest:" + self.net.sessions[session], None]))
        before = self.games.saved
        self.block_pauses()

        def late(team, agent, payload, cancel):
            try:
                self.net.change(dict(action="stop"))
            finally:
                self.allow_pauses()
            return dict(choice="护航:1", note="迟到的判断")

        with patch("game_service.play", side_effect=late) as play:
            self.games.loop()
            self.games.loop()  # A queued worker must exit without another request.
        play.assert_called_once()
        self.assertTrue(play.call_args.args[-1].is_set())
        self.assertTrue(self.games.table.paused)
        self.assertEqual(self.games.saved, before)
        self.assertEqual(self.games.table.queue[0], ["seal", 1])
        self.assertEqual(self.games.table.player(1)["escrow"], 0)
        self.assertFalse(self.games.table.minds["1"]["note"])
        total = self.games.state(god=True)["usage"]["total"]
        self.assertEqual((total["cancelled"], total["succeeded"], total["failed"]), (1, 0, 0))

    def test_reconnected_table_discards_the_old_reply_even_if_already_resumed(self):
        self.sessions = [self.net.join(dict(name="同行", invite=self.net.invite))]
        self.peers = [self.net.sessions[self.sessions[0]]]
        self.games.change(dict(action="new", game_type="millions", random_leader=False,
                               seats=["guest:" + self.peers[0], "Beta", None]))
        self.net.poll(self.sessions[0], dict(room=self.games.id, rev=self.games.table.rev, choice="护航:0"))
        self.block_pauses()

        def reply(team, agent, payload, cancel):
            if play.call_count == 1:
                self.net.change(dict(action="stop"))
                self.allow_pauses()
                self.select("cloudflare", "https://next.example")
                self.recover(0)
                self.games.change(dict(action="resume", room=self.games.id))
                return dict(choice="护航:1", note="过期回复")
            return dict(choice="领航:0", note="重连后的回复")

        with patch("game_service.play", side_effect=reply) as play:
            self.games.loop()
        self.assertEqual(play.call_count, 2)
        self.assertTrue(play.call_args_list[0].args[-1].is_set())
        self.assertFalse(play.call_args_list[1].args[-1].is_set())
        self.assertFalse(self.games.table.paused)
        self.assertEqual(self.games.table.queue[0], ["seal", 3])
        self.assertEqual(self.games.table.player(2)["escrow"], 0)
        self.assertEqual(self.games.table.minds["2"]["note"], "重连后的回复")
        total = self.games.state(god=True)["usage"]["total"]
        self.assertEqual((total["cancelled"], total["succeeded"]), (1, 1))

    def watchdog_ticks(self):
        # Stop after the next iteration. If the first pause kills the watchdog
        # the second tick will never be observed.
        generation = self.net.generation
        self.net.members[self.peers[0]]["seen"] = -121

        def tick(_):
            if wait.call_count >= 2:
                self.net.generation += 1

        with patch("online.time.sleep", side_effect=tick) as wait:
            self.net.watchdog(generation)
        self.assertEqual(wait.call_count, 2)

    def test_watchdog_survives_pause_write_failure_and_can_monitor_again(self):
        self.deal()
        self.block_pauses()
        self.watchdog_ticks()
        self.assertTrue(self.games.table.paused)
        self.assertIn("存储", self.games.table.error)
        self.allow_pauses()
        for session in self.sessions[:2]:
            self.net.poll(session)
        self.games.change(dict(action="resume", room=self.games.id))
        self.watchdog_ticks()
        self.assertTrue(self.games.table.paused)
        self.assertIn("远程玩家", self.games.table.error)
        self.assertNotIn("存储", self.games.table.error)

    def test_watchdog_preserves_the_archive_conflict_reason(self):
        self.deal()
        with self.ws.conn() as c:
            c.execute("UPDATE wolf_rooms SET data='changed'")
        self.watchdog_ticks()
        self.assertIn("重新打开", self.games.table.error)
        self.assertTrue(self.games.cancel.is_set())
        self.assertNotIn("重新打开", self.net.poll(self.sessions[1])["game"]["error"])
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT data FROM wolf_rooms").fetchone()[0], "changed")

    def test_offline_reselection_and_cross_device_retry_preserve_one_receipt(self):
        self.deal()
        first, second, bystander = self.sessions
        before = self.net.poll(first)
        move = dict(room=self.games.id, rev=before["game"]["rev"], choice="say", text="我负责供能",
                    moveId="e" * 32, note="独立笔记")
        with patch("online.time.time", return_value=1740000000):
            sent = self.net.poll(first, move)
        self.assertIn("network", sent)
        self.assertEqual(sent["network"]["receiptAt"], 1740000000000)
        self.assertEqual(self.net.info()["members"][0]["receiptAt"], 1740000000000)
        self.assertFalse(self.net.poll(second)["network"]["receiptAt"])
        self.net.members[self.peers[0]]["seen"] -= 70
        self.assertEqual(self.net.info()["network"]["pendingSeats"], [1])
        self.assertEqual(self.net.poll(second)["network"]["pendingSeats"], [1])
        self.assertFalse(self.net.poll(bystander)["network"]["pendingSeats"])
        self.assertEqual(self.net.poll(first, move), sent)
        self.assertFalse(self.net.info()["network"]["pendingSeats"])
        self.net.lost()
        self.assertTrue(self.games.table.paused)
        self.assertRaises(PermissionError, self.net.poll, first)
        self.select("localrun", "https://next.example")
        host = self.net.info()["network"]
        self.assertEqual((host["previousProvider"], host["provider"]), ("cloudflare", "localrun"))
        self.assertGreater(host["changedAt"], 0)
        self.assertEqual(host["pendingSeats"], [1, 2])
        recovered = self.recover(0)
        self.assertEqual(recovered["network"]["pendingSeats"], [2])
        self.assertEqual(recovered["network"]["receiptAt"], sent["network"]["receiptAt"])
        self.assertEqual(recovered["network"]["changedAt"], host["changedAt"])
        for secret in [*self.peers, first, second, self.net.invite, self.net.origin, "https://first.example"]:
            self.assertNotIn(secret, encode(recovered))
        self.assertRaises(ValueError, self.games.change, dict(action="resume", room=self.games.id))
        self.recover(1)
        self.assertFalse(self.net.info()["network"]["pendingSeats"])
        self.games.change(dict(action="resume", room=self.games.id))
        replay = self.net.poll(self.sessions[0], move)
        self.net.delta(self.sessions[0], {}, replay)
        self.assertEqual(replay["confirmed"], move["moveId"])
        self.assertEqual(sum(x["text"] == move["text"] for x in self.games.table.log), 1)
        self.assertRaises(ValueError, self.net.poll, self.sessions[0], dict(move, text="篡改内容"))
        self.assertNotIn("独立笔记", encode(self.net.poll(self.sessions[1])))

    def test_personal_preference_is_a_separate_filtered_command_and_poll_version(self):
        self.deal("millions", 3)
        self.listen()
        a, b, _, waiting = self.sessions
        before = self.net.poll(a)
        move = dict(room=self.games.id, rev=before["game"]["rev"], choice="护航:0", moveId="a" * 32)
        sent = self.net.poll(a, move)
        other = self.net.poll(b)
        self.assertIn("preference", sent["game"])
        pref = sent["game"]["preference"]
        command = dict(room=self.games.id, round=pref["round"], version=pref["version"], enabled=True)
        body = dict(command, action="finish", god=True, seat=2, peer=self.peers[1], moveId="c"*32, sync=1)
        self.assertEqual(self.request("/preference", body, waiting)[0], 401)
        self.assertEqual(self.request("/preference", body)[0], 401)
        self.assertEqual(self.request("/preference", body, a, "https://other.example")[0], 403)
        with patch.object(self.games, "change", wraps=self.games.change) as update:
            status, value, _ = self.request("/preference", body, a)
            self.assertEqual(status, 200, value)
            update.assert_called_once_with(dict(action="preference", **command), peer=self.peers[0])
        self.assertTrue(value["game"]["preference"]["enabled"])
        self.assertEqual(value["game"]["rev"], sent["game"]["rev"])
        self.assertEqual(value["confirmed"], move["moveId"])
        self.assertEqual(value["network"]["receiptAt"], sent["network"]["receiptAt"])
        self.assertNotEqual(value["version"], sent["version"])
        self.assertEqual(self.request("/poll", dict(version=sent["version"]), a)[1]["version"], value["version"])
        self.assertEqual(self.request("/poll", dict(version=other["version"]), b)[1], {"same": True})
        self.assertFalse(self.net.poll(b)["game"]["preference"]["enabled"])
        self.assertNotIn("preference", encode(self.net.poll(waiting)))
        restored = self.recover(0)
        self.assertEqual(restored["game"]["preference"], value["game"]["preference"])
        close = dict(command, enabled=False, version=value["game"]["preference"]["version"])
        self.assertEqual(self.request("/preference", close, a)[0], 401)
        self.assertFalse(self.request("/preference", close, self.sessions[0])[1]["game"]["preference"]["enabled"])
        self.assertEqual(self.request("/preference", command, self.sessions[0])[0], 400)
        self.assertEqual(self.net.poll(self.sessions[0])["game"]["rev"], sent["game"]["rev"])

    def test_disconnected_identity_changes_even_when_the_number_online_is_constant(self):
        self.deal(count=3)
        a, b, c, waiting = self.sessions
        self.net.members[self.peers[1]]["seen"] -= 70
        first = self.net.poll(a)
        waiting_version = self.net.poll(waiting)["version"]
        self.net.poll(b)
        self.net.members[self.peers[2]]["seen"] -= 70
        next_view = self.net.poll(a)
        self.assertEqual(first["liveCount"], next_view["liveCount"])
        self.assertEqual(first["network"]["pendingSeats"], [2])
        self.assertEqual(next_view["network"]["pendingSeats"], [3])
        self.assertNotEqual(first["version"], next_view["version"])
        self.assertEqual(waiting_version, self.net.poll(waiting)["version"])
        self.net.poll(c)
        self.net.members[self.peers[2]]["ms"] = 152
        self.recover(2)
        self.assertIsNone(self.net.info()["members"][2]["ms"], "new device has no measured latency yet")
        self.net.lost()
        self.select("cloudflare", "https://third.example")
        after = self.recover(0)["network"]
        self.assertEqual(after["previousProvider"], after["provider"])
        self.assertGreater(after["changedAt"], 0)

    def test_guest_receives_a_safe_reason_for_a_paused_all_human_match(self):
        self.deal("wolf", 9)
        table = self.games.table
        table.paused = True
        table.error = "连续三天无人出局，已暂停以节省额度。可继续对局。"
        self.assertIn("无人出局", self.net.poll(self.sessions[0])["game"]["error"])
        table.error = "本地未公开的文件信息"
        text = self.net.poll(self.sessions[0])["game"]["error"]
        self.assertNotIn("文件", text)
        self.assertNotIn("Agent", text)
        self.assertIn("暂停", text)
        table.error = "玩家模型调用失败，检查连接"
        self.assertEqual(self.net.poll(self.sessions[0])["game"]["error"], text)

    def test_wolf_receipt_never_identifies_the_night_actor_and_expires_on_a_new_deal(self):
        with patch("werewolf.RNG.shuffle", lambda deck: None):
            self.deal("wolf", 9)
        first = self.sessions[0]
        self.net.poll(first, dict(room=self.games.id, rev=self.games.table.rev,
                                  choice="say", text="夜间发言", moveId="e"*32))
        info = self.net.info()
        self.assertEqual(info["network"]["receiptAt"], 0)
        self.assertGreater(self.net.poll(first)["network"]["receiptAt"], 0)
        self.assertFalse(any(m["receiptAt"] for m in info["members"]))
        self.assertFalse(self.net.poll(self.sessions[5])["network"]["receiptAt"])
        self.games.change(dict(action="finish", room=self.games.id))
        for session in self.sessions[:2]:
            self.net.join(dict(signup=self.net.poll(session)["signup"], ready=True), session)
        self.games.change(dict(action="new", game_type="beacon", seats=["guest:"+p for p in self.peers[:2]]))
        self.assertFalse(self.net.info()["network"]["receiptAt"])
        self.assertFalse(self.net.poll(first)["network"]["receiptAt"])

    def test_real_pending_offer_stays_manual_and_only_future_equal_offers_auto_reject(self):
        self.deal("millions", 3)
        self.listen()
        sequence = 0
        def move(seat, choice):
            nonlocal sequence
            sequence += 1
            return self.net.poll(self.sessions[seat - 1], dict(room=self.games.id, rev=self.games.table.rev,
                                 choice=choice, moveId=f"{sequence:032x}"))
        for i in range(1, 4):
            move(i, "护航:0")
        move(1, "offer:2:2")
        outstanding = self.net.poll(self.sessions[1])["game"]
        body = dict(room=self.games.id, round=1, version=outstanding["preference"]["version"], enabled=True)
        status, value, _ = self.request("/preference", body, self.sessions[1])
        self.assertEqual(status, 200, value)
        self.assertEqual(value["game"]["action"], outstanding["action"])
        self.assertEqual(value["game"]["offer"], outstanding["offer"])
        result = move(2, "reject")
        self.assertEqual(result["game"]["preference"]["ceiling"], 2)
        move(2, "stay")
        move(3, "offer:2:2")
        updated = self.net.poll(self.sessions[1])
        self.assertIsNone(updated["game"]["offer"])
        self.assertEqual(self.games.table.queue[0][0], "final")
        self.net.delta(self.sessions[1], {}, updated)
        self.assertEqual(updated["confirmed"], f"{6:032x}")
        for i in range(1, 4):
            move(i, "stay")
        reset = self.net.poll(self.sessions[1])["game"]["preference"]
        self.assertEqual((reset["round"], reset["enabled"], reset["ceiling"]), (2, False, 0))
        self.assertEqual(self.request("/preference", body, self.sessions[1])[0], 400)

    def test_hidden_night_activity_does_not_end_a_villager_long_poll(self):
        with patch("werewolf.RNG.shuffle", lambda deck: None):
            self.deal("wolf", 9)
        self.listen()
        session = self.sessions[3]
        start = self.net.poll(session)
        waits = []
        def notified(timeout):
            waits.append(timeout)
            if len(waits) == 1:
                first = self.sessions[0]
                rev = self.net.poll(first)["game"]["rev"]
                self.net.poll(first, dict(room=self.games.id, rev=rev, choice="skip"))
            elif len(waits) == 2:
                self.games.change(dict(action="pause", room=self.games.id))
            else:
                return False
            return True
        with patch.object(self.net.changed, "wait", notified):
            status, response, _ = self.request("/poll", dict(wait=True, version=start["version"]), session)
        self.assertEqual(status, 200)
        self.assertEqual(len(waits), 2)
        self.assertLessEqual(waits[1], waits[0])
        self.assertTrue(response["game"]["paused"])
        self.assertEqual(response["game"]["rev"], start["game"]["rev"] + 1)

    def test_long_poll_wakes_for_another_tab_of_the_same_seat(self):
        self.deal("millions", 3)
        self.listen()
        session = self.sessions[0]
        start = self.net.poll(session)
        waiting, real_wait = Event(), self.net.changed.wait
        def on_wait(*args, **kwargs):
            waiting.set()
            return real_wait(*args, **kwargs)
        with patch.object(self.net.changed, "wait", on_wait), ThreadPoolExecutor(1) as runner:
            poll = runner.submit(self.request, "/poll", dict(wait=True, version=start["version"]), session)
            self.assertTrue(waiting.wait(3))
            cmd = dict(room=self.games.id, round=1, version=0, enabled=True)
            status, setting, _ = self.request("/preference", cmd, session)
            self.assertEqual(status, 200, setting)
            status, response, _ = poll.result(timeout=4)
            self.assertEqual(status, 200, response)
            self.assertEqual(response["version"], setting["version"])
            self.assertEqual(response["game"]["rev"], start["game"]["rev"])
            self.assertTrue(response["game"]["preference"]["enabled"])

    def test_beacon_portraits_probe_and_three_rounds(self):
        self.deal()
        self.listen()
        for path in ("/beacon/b_dragon01.jpg", "/beacon/b_fish06.jpg", "/beacon/../profiles.json", "/beacon/fish01.jpg"):
            self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.request("/beacon/b_fish01.jpg", origin="https://other.example")[0], 404)
        self.assertEqual(self.request("/preference", dict(enabled=True), self.sessions[0])[0], 400)
        for i in range(12):
            seat = self.games.table.queue[0][1]
            session = self.sessions[seat-1]
            view = self.net.poll(session)["game"]
            action = view["action"]
            talk = action["op"] == "talk"
            move = dict(room=self.games.id, rev=view["rev"], moveId=f"{i:032x}", sync=1,
                        choice="say" if talk else "power", text="我来供能" if talk else "",
                        note=f"第{seat}席的个人笔记", reads=[dict(target=3-seat, suspicion=10, judgment="观察")])
            status, result, _ = self.request("/move", move, session)
            self.assertEqual(status, 200, result)
            self.assertEqual(result["confirmed"], move["moveId"])
            self.assertEqual(self.request("/move", move, session)[1], result)
            other = self.net.poll(self.sessions[2-seat])["game"]
            self.assertNotIn(move["note"], encode(other))
            self.assertFalse(other["players"][seat-1]["choice"])
            self.assertFalse(other["players"][seat-1]["specialty"])
            self.assertTrue(all(x["ch"] == "public" or x["to"] == other["me"] for x in other["logs"]))
        self.assertEqual(len(result["game"]["ledger"]), 3)
        self.assertEqual(result["game"]["status"], "ended")
        self.net.phase = "verifying"
        self.net.routes["cloudflare"].state = "verifying"
        status, page, headers = self.request("/?probe=offline")
        self.assertEqual(status, 200)
        self.assertLess(len(page), 65536)
        self.assertIn(b"<!--" + self.net.http.check.encode() + b"-->", page)
        nonce = headers["Content-Security-Policy"].split("'nonce-")[1].split("'")[0]
        self.assertIn(f'<script nonce="{nonce}">'.encode(), page)
        self.assertIn(f'<style nonce="{nonce}">'.encode(), page)
        self.assertEqual(self.request("/beacon/b_fish01.jpg")[0], 403)
