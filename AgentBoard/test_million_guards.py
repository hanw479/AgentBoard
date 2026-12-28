"""Exercise interrupted games and review settlement without a server or model."""
from copy import deepcopy
import json
import sqlite3
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from game_service import Games
from game_rules import REVIEW_RULES, RULES, play_tool
from openai_model import OpenAIModel
from game_review import transferable
from test_game_catalog import table_db, team_of


STRATEGY = "护航落选时可回款，资金短缺时优先考虑。"


class MillionGuards(unittest.TestCase):
    def setUp(self):
        self.db = table_db(self)
        self.ws = SimpleNamespace(lock=RLock(), conn=lambda: self.db, config=team_of)
        blocker = patch.object(Games, "start")
        blocker.start()
        self.addCleanup(blocker.stop)
        self.g = Games(self.ws)

    def new(self, seats=None):
        return self.g.change(dict(action="new", game_type="millions", seats=seats or list(team_of())[:3]))["room"]

    def saved(self, room):
        return json.loads(self.db.execute("SELECT data FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0])

    def run_to_reviews(self, handler):
        def model(team, controller, payload, cancel):
            op = payload["action"]["op"]
            if op == "review":
                return handler(payload["seat"], cancel)
            return dict(choice="领航:0" if op == "seal" else "stay")
        with patch("game_service.play", side_effect=model):
            self.g.loop()

    def test_skip_after_error_is_atomic_preserves_ranking_and_saves_only_completed_reviews(self):
        room = self.new()
        skip = dict(action="skip_review", room=room)
        with self.assertRaises(ValueError):
            self.g.change(skip)

        def review(seat, cancel):
            if seat == 1:
                return dict(choice="review", round=1, suggestion=STRATEGY)
            raise RuntimeError("offline")

        self.run_to_reviews(review)
        before = self.saved(room)
        self.assertTrue(before["paused"])
        self.assertEqual(before["rated"], 1)
        keys = [p["agent"] for p in before["players"]]
        with self.assertRaises(ValueError):
            self.g.change(skip, peer="guest")
        with self.assertRaises(ValueError):
            self.g.change(dict(skip, room=room + 1))
        self.db.execute("""CREATE TRIGGER reject_end BEFORE UPDATE ON wolf_rooms
                           WHEN NEW.status='ended' BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        with self.assertRaises(sqlite3.Error):
            self.g.change(skip)
        self.assertEqual(vars(self.g.table), before)
        self.assertEqual(self.saved(room), before)
        self.assertFalse(self.g.cancel.is_set())
        self.assertFalse(self.g.state()["reviews"])
        self.db.execute("DROP TRIGGER reject_end")
        self.g = Games(self.ws)
        self.g.change(skip)
        after = self.saved(room)
        self.assertTrue(self.g.cancel.is_set())
        self.assertEqual((after["status"], after["queue"], after["paused"], after["error"]), ("ended", [], False, ""))
        for field in ("summary", "result", "ledger", "rated", "report_end"):
            self.assertEqual(after[field], before[field])
        self.assertRegex(after["log"][-1]["text"], r"跳过.*2")
        self.assertEqual(after["minds"], before["minds"])
        self.assertEqual(self.g.state()["reviews"],
                         [dict(room=room, agent=keys[0], round=1, body=STRATEGY, rev=1)])
        self.assertNotIn(STRATEGY, json.dumps(after, ensure_ascii=False))
        self.assertFalse(self.db.execute("SELECT 1 FROM notes").fetchone())
        with self.assertRaises(ValueError):
            self.g.change(skip)
        self.g = Games(self.ws)
        self.assertEqual(vars(self.g.table), after)
        self.g.change(dict(action="new", seats=list(team_of())[:9]))
        self.g.change(dict(action="finish", room=self.g.id))
        self.assertEqual(self.g.table.status, "scoring")
        wolf = deepcopy(vars(self.g.table))
        with self.assertRaises(ValueError):
            self.g.change(dict(skip, room=self.g.id))
        self.assertEqual(vars(self.g.table), wolf)

    def test_skip_cancels_pending_review_and_ignores_late_result(self):
        room = self.new()
        calls = []

        def pending(seat, cancel):
            calls.append(cancel)
            self.g.change(dict(action="skip_review", room=room))
            return dict(choice="review", round=1, suggestion=STRATEGY)

        self.run_to_reviews(pending)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].is_set())
        self.assertEqual((self.g.table.status, self.g.table.rated), ("ended", 0))
        self.assertFalse(self.g.state()["reviews"])
        self.assertFalse(self.db.execute("SELECT 1 FROM game_review_candidates").fetchone())
        self.assertNotIn(STRATEGY, json.dumps(self.saved(room), ensure_ascii=False))
        self.assertGreater(self.new(), room)

    def test_unexpected_late_error_cannot_pause_next_wolf_game(self):
        room = self.new()

        def old_call(team, controller, payload, cancel):
            self.g.change(dict(action="finish", room=room))
            self.g.change(dict(action="new", seats=[None] + list(team_of())[:8]))
            raise TypeError("old adapter error")

        with patch("werewolf.RNG.shuffle", lambda deck: None), patch("game_service.play", side_effect=old_call):
            self.g.loop()
        self.assertGreater(self.g.id, room)
        self.assertFalse(self.g.table.paused)
        self.assertEqual(self.g.table.rev, self.saved(self.g.id)["rev"])

    def test_retry_limit_is_local_to_one_turn_and_room(self):
        room = self.new(["Beta", None, "Alpha"])
        attempts = {}

        def model(team, controller, payload, cancel):
            current = self.g.id
            attempts[current] = attempts.get(current, 0) + 1
            if attempts[current] == 1:
                raise ValueError("one invalid move")
            if current == room:
                self.g.change(dict(action="finish", room=room))
                self.new(["Beta", None, "Alpha"])
            return dict(choice="领航:0")

        with patch("game_service.play", side_effect=model):
            self.g.loop()
        self.assertEqual(attempts, {room: 2, room + 1: 2})
        self.assertFalse(self.g.table.paused)
        self.assertEqual(self.g.table.queue[0], ["seal", 2])
        self.g.change(dict(action="move", room=self.g.id, rev=self.g.table.rev, choice="领航:0"))
        with patch("game_service.play", side_effect=[ValueError("invalid")] * 2) as call:
            self.g.loop()
        self.assertEqual(call.call_count, 2)
        self.assertTrue(self.g.table.paused)

    def test_resume_retries_the_current_move_independently_of_a_cancelled_generation(self):
        room = self.new()
        calls = []
        turn_key = self.g.table.turn_key

        def invalid(team, controller, payload, cancel):
            calls.append(cancel)
            if len(calls) == 2:
                self.g.change(dict(action="pause", room=room))
                self.g.change(dict(action="resume", room=room))
            if len(calls) > 4:
                raise AssertionError("unbounded retry")
            raise ValueError("invalid")

        with patch("game_service.play", side_effect=invalid):
            self.g.loop()
        self.assertEqual(len(calls), 4)
        self.assertTrue(calls[1].is_set())
        self.assertTrue(self.g.table.paused)
        self.assertEqual(self.g.table.turn_key, turn_key)
        self.assertEqual(self.g.table.queue[0], ["seal", 1])
        self.assertEqual(self.saved(room)["rev"], self.g.table.rev)

    def test_review_rejects_hand_specific_roles_and_example_literals(self):
        self.new()
        for text in ("本局我是领航，拿到了全额收益。", "我拿到的是鉴宝，报价是两百万。",
                     "上轮我选了护航。", "本局我拿的是护航。", "我这轮担任报务。",
                     "我的职位是经纪。", "可复用策略或留空"):
            with self.subTest(text=text):
                self.assertEqual(transferable(text, self.g.table), "")
        for text in (STRATEGY, "如果我是领航，先估算独占委托的机会。", "热门是鉴宝时应计算额外奖励。",
                     "本轮是鉴宝热门时，先计算实际增益。"):
            self.assertEqual(transferable(text, self.g.table), text)
        proposals = ["本局我是领航，拿到了全额收益。", "可复用策略或留空", STRATEGY]
        self.run_to_reviews(lambda seat, cancel: dict(choice="review", round=1, suggestion=proposals[seat - 1]))
        self.assertEqual(self.g.table.status, "ended")
        self.assertEqual(self.g.state()["reviews"],
                         [dict(room=1, agent="member-3", round=1, body=STRATEGY, rev=1)])
        self.new()
        self.assertFalse(self.g.state()["reviews"])
        self.assertNotIn(STRATEGY, self.g.saved.decode("utf8"))

    def test_json_adapter_uses_review_schema_only_for_review(self):
        model = OpenAIModel(model="offline", base_url="http://127.0.0.1", tool_mode="json")
        for rules, op in ((REVIEW_RULES, "review"), (RULES, "award")):
            tool = play_tool(dict(op=op, options={"1":"甲", "2":"乙"}), [dict(round=1)])
            with patch.object(model, "_request") as request:
                model([dict(content=rules), dict(content="input")], [tool])
            prompt = request.call_args.args[0][0]["content"]
            self.assertNotIn("lesson", prompt)
            self.assertEqual("suggestion" in prompt, op == "review")
            self.assertNotIn("可复用策略或留空", prompt)
