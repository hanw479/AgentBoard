"""Run the referee against private SQLite data, test adapters and loopback HTTP."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, RLock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from board import save_note
import bonds
import game_review
from game_service import Games
import member_context
import public_rounds
from server import Workspace
from test_game_catalog import table_db, team_of
from test_openai_model import LoopbackCase, PROFILE, function, response
from test_public_rounds import play_round


class GameWorkerTests(unittest.TestCase):
    def setUp(self):
        self.db = table_db(self)
        self.ws = SimpleNamespace(lock=RLock(), conn=lambda: self.db,
                                  config=Mock(return_value=team_of("Alpha", "Beta")))
        # Keep start() real, so an accidental restart is visible without launching
        # an unbounded chain of threads when the configuration stays unreadable.
        thread = patch("game_service.threading.Thread")
        self.thread = thread.start()
        self.addCleanup(thread.stop)
        model = patch("game_service.model_for", side_effect=AssertionError("live model"))
        self.factory = model.start()
        self.addCleanup(model.stop)
        self.games = Games(self.ws)
        self.room = self.games.change(dict(action="new", game_type="millions",
                                           seats=["Beta", None, "Alpha"]))["room"]

    def run_worker(self, games):
        self.thread.assert_called_once()
        target = self.thread.call_args.kwargs["target"]
        self.assertEqual(target, games.loop)
        self.thread.reset_mock()
        target()
        self.thread.assert_not_called()
        self.assertIsNone(games.worker)

    def saved(self):
        return self.db.execute("SELECT data FROM wolf_rooms WHERE id=?", (self.room,)).fetchone()[0]

    def resume_successfully(self, games):
        games.change(dict(action="resume", room=self.room))
        with patch("game_service.play", return_value=dict(choice="护航:0")) as play:
            self.run_worker(games)
        play.assert_called_once()
        self.assertFalse(games.table.paused)
        self.assertEqual(games.table.error, "")
        self.assertEqual(games.table.queue[0], ["seal", 2])
        self.assertEqual(Games(self.ws).table.queue[0], ["seal", 2])

    def test_queued_worker_checks_snapshot_before_first_model_call(self):
        other = Games(self.ws)
        other.change(dict(action="pause", room=self.room))
        with patch("game_service.play", return_value=dict(choice="护航:0")) as play:
            self.run_worker(self.games)
        play.assert_not_called()
        self.assertIn("重新打开", self.games.table.error)
        self.assertEqual(self.saved().encode("utf8"), other.saved)

    def test_result_change_without_a_new_payload_blocks_the_first_request(self):
        with self.db:
            self.db.execute("UPDATE wolf_rooms SET result='其他窗口的结果' WHERE id=?", (self.room,))
        before = self.saved()
        with patch("game_service.play", return_value=dict(choice="护航:0")) as play:
            self.run_worker(self.games)
        play.assert_not_called()
        self.assertTrue(self.games.table.paused)
        self.assertIn("重新打开", self.games.table.error)
        self.assertEqual(self.saved(), before)
        self.assertEqual(self.db.execute("SELECT result FROM wolf_rooms").fetchone()[0], "其他窗口的结果")

    def test_status_changes_during_inference_block_the_commit(self):
        before = self.saved()

        def close_from_elsewhere(team, agent, payload, cancel):
            with self.db:
                self.db.execute("UPDATE wolf_rooms SET status='ended' WHERE id=?", (self.room,))
            return dict(choice="护航:1", note="延迟结果")

        with patch("game_service.play", side_effect=close_from_elsewhere) as play:
            self.run_worker(self.games)
        play.assert_called_once()
        self.assertEqual(self.db.execute("SELECT status FROM wolf_rooms").fetchone()[0], "ended")
        self.assertEqual(self.saved(), before)
        self.assertTrue(self.games.table.paused)
        self.assertIn("重新打开", self.games.table.error)
        self.assertEqual(self.games.table.minds["1"]["note"], "")
        self.assertEqual(self.games.table.player(1)["escrow"], 0)

    def test_queued_worker_stops_when_a_newer_room_exists_even_after_repair(self):
        before = self.saved()
        with self.db:
            self.db.execute("UPDATE wolf_rooms SET status='ended' WHERE id=?", (self.room,))
        other = Games(self.ws)
        self.assertIn(self.room, other.damaged)
        new = other.change(dict(action="new", game_type="millions", seats=[None, "Beta", "Alpha"]))["room"]
        with self.db:
            self.db.execute("UPDATE wolf_rooms SET status='playing' WHERE id=?", (self.room,))
        with patch("game_service.play", return_value=dict(choice="护航:0")) as play:
            self.run_worker(self.games)
        play.assert_not_called()
        self.assertTrue(self.games.table.paused)
        self.assertEqual(self.saved(), before)
        with self.assertRaisesRegex(ValueError, "重新打开"):
            self.games.change(dict(action="resume", room=self.room))
        self.assertEqual(Games(self.ws).id, new)
        self.assertEqual(self.db.execute("SELECT CAST(data AS BLOB) FROM wolf_rooms WHERE id=?",
                                         (new,)).fetchone()[0], other.saved)

    def test_worker_start_failure_is_a_recoverable_local_pause(self):
        self.games.change(dict(action="pause", room=self.room))
        self.run_worker(self.games)
        self.thread.return_value.start.side_effect = RuntimeError("private")
        self.games.change(dict(action="resume", room=self.room))
        self.assertIsNone(self.games.worker)
        self.assertTrue(self.games.table.paused)
        self.assertIn("继续", self.games.table.error)
        self.thread.return_value.start.side_effect = None
        self.thread.reset_mock()
        self.resume_successfully(self.games)

    def test_ignored_new_room_write_does_not_deal_or_start_a_worker(self):
        self.games.change(dict(action="finish", room=self.room))
        self.run_worker(self.games)
        before = self.games.table, self.games.id, self.games.saved
        self.db.execute("""CREATE TRIGGER ignore_room BEFORE INSERT ON wolf_rooms
                           BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.games.change(dict(action="new", game_type="millions", seats=["Beta", None, "Alpha"]))
        self.assertEqual(before, (self.games.table, self.games.id, self.games.saved))
        self.thread.assert_not_called()

    def test_other_manager_cannot_start_a_second_room_from_an_outdated_lobby(self):
        self.games.change(dict(action="finish", room=self.room))
        self.run_worker(self.games)
        other = Games(self.ws)
        create = dict(action="new", game_type="millions", seats=[None, "Beta", "Alpha"])
        live = self.games.change(create)["room"]
        with self.assertRaisesRegex(ValueError, "重新打开"):
            other.change(create)
        self.assertEqual(Games(self.ws).id, live)
        self.assertEqual(other.id, self.room)

    def test_model_failure_before_finish_is_not_misclassified_as_cancelled(self):
        save = self.games.usage.save

        def finish_before_save(ws, attempt):
            self.games.change(dict(action="finish", room=self.room))
            save(ws, attempt)

        with patch("game_service.play", side_effect=RuntimeError("model failure")), \
                patch.object(self.games.usage, "save", side_effect=finish_before_save):
            self.run_worker(self.games)
        stats = self.games.state()["usage"]["total"]
        self.assertEqual((stats["failed"], stats["cancelled"]), (1, 0))

    def test_unreadable_config_after_manual_resume_stops_until_repaired(self):
        self.games.change(dict(action="pause", room=self.room))
        self.run_worker(self.games)
        self.games.change(dict(action="resume", room=self.room))
        self.ws.config.side_effect = OSError("private path")
        self.run_worker(self.games)
        self.factory.assert_not_called()
        self.assertTrue(self.games.table.paused)
        self.assertIn("配置", self.games.table.error)
        self.assertNotIn("private path", self.games.table.error)
        self.ws.config.side_effect = None
        self.resume_successfully(self.games)

    def test_quick_resume_cannot_reuse_cancelled_attempt_inside_same_loop(self):
        def interrupted(team, agent, payload, cancel):
            self.games.change(dict(action="pause", room=self.room))
            self.games.change(dict(action="resume", room=self.room))
            self.ws.config.side_effect = ValueError("broken JSON")
            return dict(choice="护航:0")

        with patch("game_service.play", side_effect=interrupted) as play:
            self.run_worker(self.games)
        play.assert_called_once()
        self.assertTrue(play.call_args.args[3].is_set())
        self.assertTrue(self.games.table.paused)
        self.assertEqual(self.games.table.queue[0], ["seal", 1])
        self.ws.config.side_effect = None
        self.resume_successfully(self.games)

    def test_external_pause_during_valid_move_never_replays_or_overwrites(self):
        self.check_external_pause("护航:0")

    def test_external_pause_blocks_automatic_retry_of_invalid_move(self):
        self.check_external_pause("无效选择")

    def check_external_pause(self, choice):
        other = Games(self.ws)

        def interrupted(team, agent, payload, cancel):
            if play.call_count == 1:
                other.change(dict(action="pause", room=self.room))
            return dict(choice=choice, note="过期行动")

        with patch("game_service.play", side_effect=interrupted) as play:
            self.run_worker(self.games)
        self.assertEqual(play.call_count, 1)
        self.assertTrue(self.games.table.paused)
        self.assertIn("重新打开", self.games.table.error)
        self.assertEqual(self.games.table.queue[0], ["seal", 1])
        self.assertEqual(self.games.table.minds["1"]["note"], "")
        with self.assertRaisesRegex(ValueError, "重新打开"):
            self.games.change(dict(action="resume", room=self.room))
        self.assertEqual(self.saved().encode("utf8"), other.saved)
        self.resume_successfully(Games(self.ws))

    def test_host_write_conflict_stops_a_queued_model_call(self):
        other = Games(self.ws)
        other.change(dict(action="pause", room=self.room))
        with self.assertRaisesRegex(ValueError, "重新打开"):
            self.games.change(dict(action="pause", room=self.room))
        with patch("game_service.play", return_value=dict(choice="护航:0")) as play:
            self.run_worker(self.games)
        self.assertEqual(play.call_count, 0)
        self.assertTrue(self.games.table.paused)
        self.assertIn("重新打开", self.games.table.error)
        self.assertEqual(self.saved().encode("utf8"), other.saved)
        self.resume_successfully(Games(self.ws))

    def test_snapshot_encoding_failure_never_replays_a_valid_move(self):
        before = self.saved()
        with patch("game_service.dump_table", side_effect=ValueError("private snapshot")), \
                patch("game_service.play", return_value=dict(choice="护航:0")) as play:
            self.run_worker(self.games)
        play.assert_called_once()
        self.assertTrue(self.games.table.paused)
        self.assertIn("存储", self.games.table.error)
        self.assertEqual(self.saved(), before)
        self.resume_successfully(self.games)

    def test_adapter_configuration_error_is_not_an_invalid_action(self):
        self.factory.side_effect = ValueError("private provider configuration")
        self.run_worker(self.games)
        self.factory.assert_called_once()
        self.assertTrue(self.games.table.paused)
        self.assertIn("设置", self.games.table.error)
        self.assertNotIn("private provider", self.games.table.error)
        self.resume_successfully(self.games)

    def test_unlocked_call_is_rechecked_under_write_transaction_before_commit(self):
        prepare_context, check_current = member_context.prepare, member_context.current
        prepared = []
        def project(*args, **kwargs):
            prepared.append(prepare_context(*args, **kwargs))
            return prepared[0]

        def call(team, agent, payload, cancel):
            self.assertFalse(self.db.in_transaction)
            self.assertEqual(payload["_identity"], prepared[0].identity)
            self.assertNotIn("role_card", payload)
            self.assertNotIn("shared_history", payload)
            self.ws.config.return_value[agent]["name"] = "已换称呼"
            cancel.on_usage({"input_tokens":32, "output_tokens":8})
            return dict(choice="护航:0", note="过期判断")

        def check(c, profiles, context, members, **policy):
            self.assertTrue(c.in_transaction)
            self.assertIs(context, prepared[0])
            self.assertEqual(members, ["Beta", "Alpha"])
            self.assertEqual(policy, {"restricted":True, "impressions":False})
            return check_current(c, profiles, context, members, **policy)

        before = self.saved()
        with (patch("member_context.prepare", side_effect=project) as prepare,
              patch("member_context.current", side_effect=check) as current,
              patch("game_service.play", side_effect=call) as play):
            self.run_worker(self.games)
        play.assert_called_once()
        prepare.assert_called_once_with(self.db, self.ws.config(), "Beta", ["Beta", "Alpha"],
                                        scene="game", restricted=True, impressions=False)
        current.assert_called_once()
        self.assertTrue(self.games.table.paused)
        self.assertIn("丢弃", self.games.table.error)
        self.assertEqual(self.saved(), before)
        stats = self.games.state(god=True)["usage"]["total"]
        self.assertEqual((stats["calls"], stats["cancelled"], stats["total_tokens"]), (1, 1, 40))
        self.resume_successfully(self.games)

    def test_another_member_disabled_during_call_blocks_retry_of_invalid_move(self):
        before = self.saved()
        def call(team, agent, payload, cancel):
            self.ws.config.return_value["Alpha"]["enabled"] = False
            return dict(choice="无效行动")
        with patch("game_service.play", side_effect=call) as play:
            self.run_worker(self.games)
        play.assert_called_once()
        self.assertEqual(self.saved(), before)
        self.assertIn("第 3 席", self.games.state()["game"]["error"])
        for action in ("resume", "finish"):
            with self.assertRaisesRegex(ValueError, "第 3 席"):
                self.games.change(dict(action=action, room=self.room))
        self.ws.config.return_value["Alpha"]["enabled"] = True
        self.resume_successfully(self.games)

    def test_protected_text_split_across_note_and_judgment_is_not_archived_or_retried(self):
        before = self.saved()
        reply = dict(choice="护航:0", note="个人", reads=[dict(target=2, suspicion=50, judgment="私记")])
        with (patch("member_context.copies", side_effect=lambda text, context: "个人私记" in text),
              patch("game_service.play", return_value=reply) as play):
            self.run_worker(self.games)
        play.assert_called_once()
        self.assertTrue(self.games.table.paused)
        self.assertEqual(self.saved(), before)
        self.assertNotIn("个人私记", self.games.table.error)


class GameDispatchTests(LoopbackCase):
    """Use the real worker and adapter, with only the local HTTP connection held."""

    def setUp(self):
        super().setUp()
        self.profiles = self.root / "profiles.json"
        self.team = team_of("Alpha", "Beta", "Gamma")
        for profile in self.team.values():
            profile.update(PROFILE)
        self.profiles.write_text(json.dumps(self.team), encoding="utf8")
        self.ws = Workspace(self.root / "test.db", self.profiles)
        self.games = self.ws.games
        with self.ws.conn() as c:
            save_note(c, "Alpha", "测试策略", "先核对竞标人数", "测试", 0, "shared", "user")
        start = patch.object(Games, "start")
        start.start()
        self.addCleanup(start.stop)
        # The human second seat stops the worker after one successful call.
        self.games.change(dict(action="new", game_type="millions", social=True,
                               seats=["Alpha", None, "Beta", "Gamma"]))
        self.before = self.games.saved
        move = dict(choice="护航:0", text="", second="", reads=[], note="")
        self.reply = response(calls=[function("play", move)])

    def withdraw(self):
        with self.ws.conn() as c:
            save_note(c, "Alpha", "测试策略", "先核对竞标人数", "测试", 1, "private", "user")

    def during_connect(self, change):
        ready, resume = Event(), Event()
        connect = HTTPConnection.connect

        def hold(conn):
            connect(conn)
            ready.set()
            if not resume.wait(5):
                raise TimeoutError

        with patch.object(HTTPConnection, "connect", hold), ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(self.games.loop)
            try:
                self.assertTrue(ready.wait(3))
                self.assertTrue(self.ws.lock.acquire(timeout=1), "发送时占用了工作台锁")
                try:
                    change()
                finally:
                    self.ws.lock.release()
            finally:
                resume.set()
            pending.result(6)

    def assert_unsent(self):
        self.assertEqual(len(self.requests), 0)
        self.assertTrue(self.games.table.paused)
        self.assertEqual(self.games.table.queue[0], ["seal", 1])
        stats = self.games.state(god=True)["usage"]["total"]
        self.assertEqual((stats["calls"], stats["retries"], stats["total_tokens"]), (0, 0, None))

    def test_current_request_posts_once_and_accounts_for_the_provider_receipt(self):
        self.during_connect(lambda: None)
        self.assertEqual(len(self.requests), 1)
        body = json.loads(self.requests[0][1]["messages"][1]["content"])
        self.assertEqual(body["role_card"][0]["body"], "先核对竞标人数")
        self.assertEqual(self.games.table.queue[0], ["seal", 2])
        stats = self.games.state(god=True)["usage"]["total"]
        self.assertEqual((stats["calls"], stats["succeeded"], stats["total_tokens"]), (1, 1, 10))

    def test_profile_renamed_while_connecting_blocks_the_old_post(self):
        def rename():
            self.team["Alpha"]["name"] = "新称呼"
            self.profiles.write_text(json.dumps(self.team), encoding="utf8")
        self.during_connect(rename)
        self.assert_unsent()
        self.assertEqual(self.games.saved, self.before)

    def test_memory_withdrawn_while_connecting_blocks_the_old_post(self):
        self.during_connect(self.withdraw)
        self.assert_unsent()
        self.assertEqual(self.games.saved, self.before)

    def test_another_manager_pausing_while_connecting_prevents_dispatch(self):
        other = Games(self.ws)
        self.during_connect(lambda: other.change(dict(action="pause", room=other.id)))
        self.assert_unsent()
        self.assertIn("重新打开", self.games.table.error)
        self.assertEqual(Games(self.ws).saved, other.saved)

    def test_local_pause_during_connect_does_not_count_an_unsent_request(self):
        self.during_connect(lambda: self.games.change(dict(action="pause", room=self.games.id)))
        self.assert_unsent()

    def test_removing_a_seat_during_adapter_setup_prevents_the_first_invocation(self):
        model = Mock()

        def load(board):
            self.team["Beta"]["enabled"] = False
            self.profiles.write_text(json.dumps(self.team), encoding="utf8")
            return model

        with patch("game_service.model_for", side_effect=load) as factory:
            self.games.loop()
        factory.assert_called_once()
        model.assert_not_called()
        self.assert_unsent()
        self.assertIn("第 3 席", self.games.table.error)

    def test_revocation_after_post_preserves_real_usage_but_discards_the_move(self):
        reply = self.reply

        def received(body):
            self.withdraw()
            return reply

        self.reply = received
        self.games.loop()
        self.assertEqual(len(self.requests), 1)
        self.assertTrue(self.games.table.paused)
        self.assertEqual(self.games.saved, self.before)
        stats = self.games.state(god=True)["usage"]["total"]
        self.assertEqual((stats["calls"], stats["cancelled"], stats["total_tokens"]), (1, 1, 10))


def beacon_scoring(games, members):
    games.change(dict(action="new", game_type="beacon", seats=members))
    with games.ws.lock:
        draft = deepcopy(games.table)
        while draft.status == "playing":
            play_round(draft)
        games.commit(draft)


class GameWriteTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        profiles = root / "profiles.json"
        profiles.write_text(json.dumps(team_of("Alpha", "Beta")), encoding="utf8")
        self.ws = Workspace(root / "test.db", profiles)
        self.games = self.ws.games
        start = patch.object(Games, "start")
        start.start()
        self.addCleanup(start.stop)

    def test_receipt_for_a_missing_room_rolls_back_the_entire_deal(self):
        record = self.ws.afterparty.record_game

        def missing_room(c, data, seats, room):
            self.assertTrue(c.in_transaction)
            record(c, data, seats, room + 1)

        data = dict(action="new", game_type="beacon", seats=["Alpha", "Beta"],
                    current=0, request_id="deal-receipt")
        with patch.object(self.ws.afterparty, "record_game", missing_room):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "FOREIGN KEY"):
                self.games.change(data)
        self.assertIsNone(self.games.table)
        with self.ws.conn() as c:
            self.assertIsNone(c.execute("SELECT 1 FROM wolf_rooms").fetchone())
            self.assertIsNone(c.execute("SELECT 1 FROM ap_host_requests").fetchone())
        self.assertEqual(self.games.change(data), {"room": 1})
        self.assertEqual(self.games.change(data), {"room": 1})
        with self.ws.conn() as c:
            self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())

    def test_review_save_and_confirmation_enforce_foreign_keys_on_fresh_connections(self):
        beacon_scoring(self.games, ["Alpha", "Beta"])
        checks = []

        def checked(write):
            def run(c, *args):
                enabled = c.execute("PRAGMA foreign_keys").fetchone()[0]
                checks.append((write.__name__, c.in_transaction, enabled))
                return write(c, *args)
            return run

        reply = dict(choice="review", round=1, suggestion="下次先查看缺口再分工。")
        with (patch("game_service.play", return_value=reply),
              patch.object(game_review, "record", checked(game_review.record))):
            self.games.loop()
        self.assertEqual(self.games.table.status, "ended", self.games.table.error)
        data = dict(action="confirm_review", room=self.games.id, agent="Alpha", rev=1, request_id="review-1")
        with patch.object(game_review, "confirm", checked(game_review.confirm)):
            receipt = self.games.change(data)
        self.assertEqual(checks, [("record", True, 1), ("record", True, 1), ("confirm", True, 1)])
        self.assertEqual(self.games.change(data), receipt)
        with self.ws.conn() as c:
            self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())


class SocialSeatLabels(unittest.TestCase):
    def social_table(self, *, same_name=False):
        db = table_db(self)
        members = ["owner-id", "friend-id", "another-id"]
        team = team_of(*members)
        if same_name:
            team["friend-id"]["name"] = team["another-id"]["name"] = "同名"
        ws = SimpleNamespace(lock=RLock(), conn=lambda:db, config=lambda:team)
        games = Games(ws)
        beacon_scoring(games, members)
        games.change(dict(action="skip_review", room=games.id))
        with db:
            fact = public_rounds.options(db, team, games.id)[0]
            self.assertEqual(fact["witnesses"], members)
            origin = {"room":games.id, "round":fact["round"]}
            bonds.save(db, source="game", origin=origin, witnesses=members, kind="event", body=fact["body"])
            for owner, peer, body in (("owner-id", "friend-id", "会先核对委托额"),
                                      ("owner-id", "another-id", "会等待第一轮完成"),
                                      ("friend-id", "owner-id", "其他成员的私人看法")):
                bonds.save(db, source="game", origin=origin, kind="impression",
                           witnesses=members, owner=owner, peer=peer, body=body)
        games.change(dict(action="new", game_type="millions", social=True,
                          seats=["owner-id", None, "friend-id", "another-id"]))
        return games

    @patch.object(Games, "start")
    def test_impressions_identify_public_seats_after_same_name_or_rename_and_reload(self, start):
        for same_name in (True, False):
            with self.subTest(same_name=same_name):
                games = self.social_table(same_name=same_name)
                team = games.ws.config()
                # Renaming two cards to the same name cannot move their seats or rewrite the old deal.
                if not same_name:
                    team["friend-id"]["name"] = team["another-id"]["name"] = "新称呼"
                games = Games(games.ws)
                games.change(dict(action="resume", room=games.id))
                third, fourth = (games.table.player(n)["name"] for n in (3,4))
                reply = dict(choice="护航:0", text="", second="", reads=[], note="")
                model = Mock(return_value=dict(name="play", arguments=reply))
                with patch("game_service.model_for", return_value=model):
                    games.loop()
                model.assert_called_once()
                messages, _ = model.call_args.args
                payload = json.loads(messages[1]["content"])
                labels = {r["body"]: r["peer"] for r in payload["shared_history"] if r["kind"] == "impression"}
                self.assertEqual(labels, {"会先核对委托额":f"3 号 · {third}",
                                          "会等待第一轮完成":f"4 号 · {fourth}"})
                for hidden in (*team, "新称呼", "其他成员的私人看法", "seat_labels"):
                    self.assertNotIn(hidden, json.dumps(messages, ensure_ascii=False))
                self.assertFalse(games.table.paused, games.table.error)
                self.assertEqual(games.table.queue[0], ["seal", 2])
                for private in labels:
                    self.assertNotIn(private, games.saved.decode("utf8"))

    @patch.object(Games, "start")
    def test_social_call_discards_a_reply_when_the_public_seat_label_has_changed(self, start):
        games = self.social_table()
        original = games.saved
        def change_label(*args):
            games.table.player(3)["name"] = "临时席名"
            return dict(choice="护航:0", note="已过期")
        with patch("game_service.play", side_effect=change_label) as play:
            games.loop()
        play.assert_called_once()
        self.assertTrue(games.table.paused)
        self.assertEqual(games.saved, original)
        self.assertEqual(Games(games.ws).saved, original)
        self.assertEqual(games.state(god=True)["usage"]["total"]["cancelled"], 1)
