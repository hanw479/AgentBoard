"""Isolated workspace tests. Never start a real model or change the user's config."""
import json
import threading
import time
from unittest.mock import patch

from board import Board, encode
from server import FIELDS, Workspace
from test_openai_model import LoopbackCase, PROFILE


class WebTests(LoopbackCase):
    def setUp(self):
        super().setUp()
        self.db = self.root / "demo.db"
        self.profiles = self.root / "test.json"
        self.agent = "Alpha"
        self.profiles.write_text(encode({
            self.agent: {**PROFILE, "name": self.agent, "model": "demo",
                         "enabled": True, "task_tools": ["create"]},
            "Beta": {"name": "Beta", "enabled": False, "mission": "保留已有配置"}
        }), encoding="utf-8")
        self.workspace = Workspace(self.db, self.profiles)

    def test_edit_disabled_without_enabling(self):
        self.workspace.save("Beta", dict(FIELDS, steps=3, instructions="简洁"))
        config = self.workspace.config()
        self.assertEqual(config["Beta"]["mission"], "保留已有配置")
        self.assertFalse(config["Beta"]["enabled"])
        self.assertEqual(config[self.agent]["model"], "demo")
        with self.assertRaises(ValueError):
            self.workspace.send("Beta", 0, "测试")

    def test_bad_setting_is_not_written(self):
        original = self.profiles.read_bytes()
        for change in ({"steps": 33}, {"steps": True}, {"effort": "unknown"},
                       {"task_tools": ["db"]}, {"timeout": -2}, {"enabled": True}):
            with self.assertRaises(ValueError):
                self.workspace.save(self.agent, dict(FIELDS, model="demo", **change))
        self.assertEqual(self.profiles.read_bytes(), original)

    def test_model_receives_settings(self):
        from live import model_for
        self.workspace.save(self.agent, dict(FIELDS, model=PROFILE["model"], timeout=42,
                                             instructions="只用中文"))
        b = Board(self.db, self.agent, self.profiles)
        self.assertIn("只用中文", b.system)
        self.assertRaises(ValueError, b.create, "test")
        model = model_for(b)
        self.assertEqual((model.timeout, model.model), (42, PROFILE["model"]))
        self.assertEqual(model.generate([dict(content="测试")]), "中文回复")
        self.assertEqual(self.authorized, [True])

    def test_settings_preserve_connection_without_exposing_or_replacing_it(self):
        settings = self.workspace.state(self.agent, 0, "chat")["agents"][self.agent]
        self.assertNotIn("effort", settings)
        for private in ("connection", "base_url", "api_key_env", "api_key"):
            self.assertNotIn(private, settings)
            values = dict(FIELDS, model="demo", **{private: "other"})
            with self.subTest(key=private), self.assertRaises(ValueError):
                self.workspace.save(self.agent, values)
        self.workspace.save(self.agent, dict(FIELDS, model="demo", steps=6))
        profile = self.workspace.config()[self.agent]
        self.assertEqual(profile["connection"], PROFILE["connection"])
        self.assertEqual(profile["steps"], 6)
        self.assertNotIn(self.secret, encode(profile))
        self.assertFalse(self.requests)

    def test_conversations_and_history(self):
        wait = threading.Event()
        prompts = []
        class Fake:
            calls = 0
            def __call__(self, messages, tools):
                prompts.append(json.loads(messages[1]["content"]))
                wait.wait(timeout=2)
                return {"name": "finish", "arguments": {
                    "answer": "收到", "progress": "结束", "next_step": "休息"}}

        def completed(chat):
            for _ in range(200):
                state = self.workspace.state(self.agent, chat, "chat")
                if not state["running"]:
                    return state["items"]
                time.sleep(.01)
            self.fail("未结束")

        with patch("server.model_for", return_value=Fake()):
            chat = self.workspace.send(self.agent, 0, "第一问")["chat"]
            with self.assertRaises(ValueError):
                self.workspace.send(self.agent, chat, "重复")
            wait.set()
            self.assertEqual([m["body"] for m in completed(chat)], ["第一问", "收到"])
            self.workspace.send(self.agent, chat, "第二问")
            self.assertEqual(len(completed(chat)), 4)
            self.assertEqual(prompts[1]["history"][0]["content"], "第一问")
            new = self.workspace.send(self.agent, 0, "新会话")["chat"]
            completed(new)
            self.assertNotIn("history", prompts[2])
            self.assertFalse(self.workspace.state("Beta", chat, "chat")["items"])

    def test_shared_board_and_private_memory(self):
        b = Board(self.db, self.agent, self.profiles)
        b.create("测试任务")
        b.remember("样例", "示例", "测试")
        self.assertEqual(len(self.workspace.state("Beta", 0, "board")["items"]), 1)
        self.assertEqual(len(self.workspace.state("Beta", 0, "tasks")["items"]), 1)
        self.assertEqual(len(self.workspace.state(self.agent, 0, "memory")["items"]), 1)
        self.assertFalse(self.workspace.state("Beta", 0, "memory")["items"])
