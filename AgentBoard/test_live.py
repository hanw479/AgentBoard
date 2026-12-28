"""Offline checks. No subprocess contacts a model."""
import json
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import live
from board import Board, PROFILES, encode
from runtime import run_turn
from test_openai_model import LoopbackCase, PROFILE, function, response


class ModelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "board.db"
        self.board = Board(self.db, "Alpha")

    def test_members(self):
        profiles = json.loads(PROFILES.read_text(encoding="utf-8"))
        self.assertEqual(set(profiles), {"Alpha", "Beta"})
        self.assertEqual(set(self.board.team), {"Alpha","Beta"})
        self.assertIn("Beta", self.board.system)
        other = Board(self.db, "Beta")
        self.board.post("你好", target="Beta")
        self.assertEqual(other.inbox()[0]["body"], "你好")

    @patch("sys.stdout", new_callable=StringIO)
    @patch("live.model_for")
    def test_cli_bad_decisions_reach_bounded_retry(self, factory, output):
        self.board.team[self.board.me]["steps"] = 6
        model = factory.return_value
        decisions = iter([None, [], {}, {"name": [], "arguments": {}},
                          {"name": "private_input", "arguments": {}},
                          {"name": "finish", "arguments": {
                              "answer": "已恢复", "progress": "完成", "next_step": "无"}}])

        def decide(messages, tools):
            model.calls = model.call_count
            if model.calls > 1:
                self.assertFalse(json.loads(messages[1]["content"])["recent"][-1]["ok"])
            return next(decisions)

        model.side_effect = decide
        self.assertEqual(live.run(self.board, "测试", None), "已恢复")
        log = output.getvalue()
        self.assertEqual(log.count("无效调用"), 5)
        self.assertIn("6/6  finish", log)
        self.assertNotIn("private_input", log)
        self.assertFalse(self.board.feed())

    @patch("sys.stdout", new_callable=StringIO)
    @patch("live.model_for")
    def test_cli_explicit_limit_still_applies(self, factory, output):
        model = factory.return_value
        model.calls, model.return_value = 1, None
        with self.assertRaisesRegex(RuntimeError, "步数上限"):
            live.run(self.board, "测试", 1)
        model.assert_called_once()
        self.assertIn("1/1", output.getvalue())
        self.assertEqual(self.board.snapshot("")["state"]["rev"], 0)

    @patch("live.model_for")
    def test_verify_checks_feasibility_before_calling_model(self, factory):
        with patch.object(live, "ROOT", self.db.parent), patch("live.Board", return_value=self.board), \
                patch("sys.stdout", new_callable=StringIO):
            self.board.team[self.board.me]["steps"] = 3
            with self.assertRaisesRegex(ValueError, "至少.*4"):
                live.verify(self.board.me, None)
            self.board.task_tools = frozenset({"create", "claim"})
            with self.assertRaisesRegex(ValueError, "resolve"):
                live.verify(self.board.me, 4)
        factory.assert_not_called()

    @patch("live.model_for")
    def test_verify_completes_with_minimum_budget(self, factory):
        profiles = self.db.with_suffix(".json")
        profiles.write_text(encode({self.board.me: dict(
            name="测试", task_tools=["create", "claim", "resolve"], steps=4)}), encoding="utf-8")
        finish = dict(name="finish", arguments=dict(answer="好", progress="完成", next_step="继续"))
        csv = '城市,备注\n杭州,"东区,一组"'
        factory.return_value.side_effect = [
            dict(name="create", arguments=dict(goal="CSV 样例回读")),
            dict(name="claim", arguments=dict(task=1)),
            dict(name="remember", arguments=dict(key="CSV 样例", body="杭州，东区,一组", source="请求")),
            finish, dict(name="resolve", arguments=dict(task=1, result=csv)), finish,
        ]
        with patch.object(live, "ROOT", self.db.parent), patch("sys.stdout", new_callable=StringIO), \
                patch("live.Board", side_effect=lambda path, agent: Board(path, agent, profiles)):
            folder = live.verify(self.board.me, None)
        self.assertEqual((folder / "sample.csv").read_text(encoding="utf-8-sig"), csv)
        self.assertEqual(factory.call_count, 2)


class LiveDecisions(LoopbackCase):
    def setUp(self):
        super().setUp()
        self.db = self.root / "board.db"
        self.board = Board(self.db, "Alpha")
        self.model = self.load()

    def test_decision_and_recovery(self):
        steps = iter([function("create", dict(goal="中文回读")),
                      function("claim", dict(task=1)),
                      function("finish", dict(answer="已认领", progress="已开始", next_step="写样例"))])
        self.reply = lambda body: response(calls=[next(steps)])
        self.assertEqual(run_turn(self.board, "试运行中文任务", self.model), "已认领")
        restored = Board(self.db, self.board.me).snapshot("")
        self.assertEqual(restored["active"]["owner"], self.board.me)
        self.assertEqual(restored["state"]["next_step"], "写样例")
        self.assertEqual(len(self.requests), 3)
        for path, body in self.requests:
            self.assertEqual(path, "/gateway/v1/chat/completions")
            self.assertEqual(body["model"], PROFILE["model"])
            self.assertNotIn(str(self.db), encode(body))
            self.assertNotIn(self.secret, encode(body))
            self.assertEqual(json.loads(body["messages"][-1]["content"])["request"], "试运行中文任务")

    def test_unlisted_tool(self):
        steps = iter([function("db", {}), function("finish", dict(answer="停止", progress="无", next_step="等待"))])
        self.reply = lambda body: response(calls=[next(steps)])
        self.assertEqual(run_turn(self.board, "试运行", self.model), "停止")
        self.assertFalse(self.board.feed())
        self.assertEqual(len(self.requests), 2)
        recent = json.loads(self.requests[-1][1]["messages"][-1]["content"])["recent"]
        self.assertFalse(recent[-1]["ok"])

    def test_no_retry_or_prompt_leak(self):
        self.code = 400
        self.reply = dict(error=dict(message="private_input"))
        with self.assertRaises(RuntimeError) as caught:
            run_turn(self.board, "private_input", self.model)
        self.assertNotIn("private_input", str(caught.exception))
        self.assertEqual(len(self.requests), 1)

    def test_malformed_output_and_timeout(self):
        self.reply = b"invalid"
        with self.assertRaises(RuntimeError):
            run_turn(self.board, "试运行", self.model)
        with patch("http.client.HTTPConnection.connect", side_effect=TimeoutError) as connect:
            with self.assertRaises(RuntimeError):
                run_turn(self.board, "试运行", self.model)
        connect.assert_called_once()
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.board.feed())
