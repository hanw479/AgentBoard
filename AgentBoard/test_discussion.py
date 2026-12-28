"""Offline tests for interruption, privacy and per-provider output handling."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from board import Board, encode
from discussion import SPEAK, response
from server import Workspace
from test_openai_model import LoopbackCase, function, response as chat_reply


def speak(text, done=False):
    return {"name": "speak", "arguments": {"text": text, "done": done}}


class GroupTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.w = Workspace(Path(tmp.name) / "test.db")
        self.room = self.w.room
        self.gate, self.start = Event(), Event()
        self.calls = []
        self.done_on = set()
        self.wait_on = 1
        self.systems = []
        def model(board):
            def decide(messages, tools):
                self.assertEqual(tools, [SPEAK])
                self.systems.append(messages[0]["content"])
                self.calls.append((board.me, json.loads(messages[1]["content"])))
                n = len(self.calls)
                if n == self.wait_on:
                    self.start.set()
                    self.gate.wait(3)
                return speak(f"发言{n}", done=n in self.done_on)
            return decide
        mock = patch("discussion.model_for", model)
        mock.start()
        self.addCleanup(mock.stop)
        self.addCleanup(self.finish)

    def finish(self):
        self.gate.set()
        thread = self.room.worker
        if thread:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        return self.w.state("Alpha", 0, "room")

    def begin(self):
        topic = self.room.change("send", text="测试话题", budget=2)["topic"]
        self.assertTrue(self.start.wait(2))
        return topic

    def test_interruption_discards_old_result_and_targets_mentioned_member(self):
        self.done_on.add(1)
        t = self.begin()
        self.room.change("send", t, "@Beta 新问题")
        data = self.finish()
        self.assertEqual([i["author"] for i in data["items"]], ["我","我","Beta","Alpha"])
        self.assertEqual(data["items"][2]["body"], "发言2")
        self.assertEqual(self.calls[1][1]["user_message"], "@Beta 新问题")
        self.assertEqual(self.calls[2][1]["history"][-1]["body"], "发言2")
        self.assertEqual(data["room"]["count"], 2)
        self.assertEqual(data["room"]["status"], "ended")

    def test_natural_group_voice_on_new_and_resumed_topics(self):
        t = self.room.change("auto", rounds=1)["topic"]
        self.finish()
        self.assertEqual([k for k, _ in self.calls], ["Alpha", "Beta"])
        for system in self.systems:
            self.assertIn("不要为了维持对话", system)
            self.assertIn("需要澄清时才提问", system)
        self.assertIn("自然收尾", self.calls[-1][1]["request"])
        with self.w.conn() as c:
            c.execute("UPDATE discussions SET title=? WHERE id=?", ("旧的自动开场", t))
        self.room.change("resume", t, rounds=1)
        data = self.finish()
        self.assertEqual(data["room"]["title"], "旧的自动开场")
        self.assertEqual(self.calls[2][1]["topic"], self.calls[0][1]["topic"])
        self.assertEqual(self.calls[2][1]["history"][-1]["body"], "发言2")
        for _, payload in self.calls:
            self.assertNotIn("邀请对方回应", payload["request"])
            self.assertNotIn("自主提出一个有新意的相关问题", payload["request"])

    def test_pause_send_resume(self):
        t = self.begin()
        self.room.change("pause", t)
        self.room.change("send", t, "等一下")
        data = self.finish()
        self.assertEqual(data["room"]["status"], "paused")
        self.assertEqual(len(self.calls), 1)
        self.room.change("resume", t)
        self.assertEqual(self.finish()["room"]["count"], 2)
        self.assertEqual(self.calls[1][1]["user_message"], "等一下")

    def test_stop_and_new_topic(self):
        t = self.begin()
        with self.assertRaises(ValueError):
            self.room.change("auto")
        self.room.change("stop", t)
        self.room.change("auto", budget=2)
        data = self.finish()
        self.assertEqual([m["author"] for m in data["items"]], ["Alpha","Beta"])
        self.assertFalse(self.calls[1][1]["history"])
        self.assertNotIn("测试话题", encode(self.calls[1]))
        self.assertEqual(len(self.w.state("Alpha", t, "room")["items"]), 1)
        with self.assertRaises(ValueError):
            self.room.change("resume", t)

    def test_personal_memory_and_private_chats_stay_out(self):
        b = Board(self.w.db, "Beta")
        b.remember("测试话题","本地个人信息","手写")
        b.checkpoint("私有进度","未公开计划",0)
        with self.w.conn() as c:
            c.execute("INSERT INTO conversations(agent,title) VALUES('Beta','私聊')")
            c.execute("INSERT INTO messages(chat,role,body) VALUES(1,'user','私聊内容')")
        self.begin()
        self.finish()
        for forbidden in ("本地个人信息","私有进度","私聊内容","未公开计划"):
            self.assertNotIn(forbidden,encode(self.calls))

    def test_exceptions_pause_and_restart_never_autoruns(self):
        with patch("discussion.response", side_effect=RuntimeError("断网")):
            self.room.change("auto")
            state = self.finish()
        self.assertEqual(state["room"]["status"], "paused")
        self.assertIn("断网",state["room"]["reason"])
        with self.w.conn() as c:
            c.execute("UPDATE discussions SET status='active'")
        restarted = Workspace(self.w.db)
        self.assertEqual(restarted.state("Beta",0,"room")["room"]["status"], "paused")
        self.assertIsNone(restarted.room.worker)

    def restart_after_first_agreement(self):
        snapshot = self.w.db.with_name("restart.db")
        self.done_on.update({1, 2, 3, 4})

        def capture(board, *args, **kwargs):
            # The first reply has committed, but the second only reaches the original DB.
            if board.me == "Beta":
                with self.w.conn() as source, closing(sqlite3.connect(snapshot)) as target:
                    source.backup(target)
            return response(board, *args, **kwargs)

        with patch("discussion.response", capture):
            topic = self.room.change("auto", rounds=4)["topic"]
            original = self.finish()
        self.assertEqual([m["body"] for m in original["items"]], ["发言1", "发言2"])

        self.w = Workspace(snapshot, self.w.profiles)
        self.room = self.w.room
        data = self.w.state("Alpha", topic, "room")
        self.assertIsNone(self.room.worker)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(data["room"]["status"], "paused")
        self.assertEqual(data["room"]["reason"], "服务已重启")
        self.assertEqual(data["room"]["count"], 1)
        self.assertTrue(data["room"]["ready"])
        self.assertEqual(data["room"]["speaker"], "Beta")
        self.assertEqual([(m["author"], m["body"]) for m in data["items"]], [("Alpha", "发言1")])
        return topic

    def test_restart_preserves_pending_agreement_on_resume(self):
        topic = self.restart_after_first_agreement()
        self.room.change("resume", topic)
        data = self.finish()
        self.assertEqual([author for author, _ in self.calls[2:]], ["Beta"])
        self.assertEqual([(m["author"], m["body"]) for m in data["items"]],
                         [("Alpha", "发言1"), ("Beta", "发言3")])
        self.assertEqual(data["room"]["count"], 2)
        self.assertEqual(data["room"]["status"], "ended")
        self.assertEqual(data["room"]["reason"], "双方都已聊完")

    def test_interjection_after_restart_requires_two_fresh_agreements(self):
        topic = self.restart_after_first_agreement()
        self.room.change("send", topic, "再补充一点")
        paused = self.w.state("Alpha", topic, "room")["room"]
        self.assertIsNone(self.room.worker)
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["count"], 1)
        self.assertFalse(paused["ready"])
        self.room.change("resume", topic)
        data = self.finish()
        self.assertEqual([author for author, _ in self.calls[2:]], ["Beta", "Alpha"])
        self.assertEqual(self.calls[2][1]["user_message"], "再补充一点")
        self.assertEqual([(m["author"], m["body"]) for m in data["items"]],
                         [("Alpha", "发言1"), ("我", "再补充一点"), ("Beta", "发言3"), ("Alpha", "发言4")])
        self.assertEqual(data["room"]["count"], 3)
        self.assertEqual(data["room"]["status"], "ended")
        self.assertEqual(data["room"]["reason"], "双方都已聊完")

    def test_not_done_breaks_agreement_after_restart_and_interjection(self):
        topic = self.restart_after_first_agreement()
        self.room.change("send", topic, "再补充一点")
        self.done_on = {3, 5, 6}  # Calls 3–6 on the restored DB return True, False, True, True.
        previous = []

        def observe(board, current, *args, **kwargs):
            previous.append((board.me, bool(current["ready"])))
            return response(board, current, *args, **kwargs)

        with patch("discussion.response", observe):
            self.room.change("resume", topic)
            data = self.finish()
        self.assertEqual(previous, [("Beta", False), ("Alpha", True),
                                    ("Beta", False), ("Alpha", True)])
        self.assertEqual([m["body"] for m in data["items"]],
                         ["发言1", "再补充一点", "发言3", "发言4", "发言5", "发言6"])
        self.assertEqual(data["room"]["count"], 5)
        self.assertLess(data["room"]["count"], data["room"]["budget"])
        self.assertEqual(data["room"]["status"], "ended")
        self.assertEqual(data["room"]["reason"], "双方都已聊完")

    def test_both_members_must_finish_again_after_resume_or_send(self):
        self.done_on.update(range(1, 7))
        t = self.room.change("send", text="@Beta 请各说一句", rounds=7)["topic"]
        data = self.finish()
        self.assertEqual([m["author"] for m in data["items"]], ["我", "Beta", "Alpha"])
        self.assertEqual(data["room"]["status"], "ended")
        self.assertEqual(data["room"]["reason"], "双方都已聊完")
        self.assertEqual(data["room"]["count"], 2)
        self.assertEqual(len(self.calls), 2)
        for system in self.systems:
            self.assertIn("done=true", system)
            self.assertIn("独立判断", system)

        self.room.change("resume", t, rounds=3)
        data = self.finish()
        self.assertEqual(data["room"]["reason"], "双方都已聊完")
        self.assertEqual(data["room"]["count"], 2)
        self.assertEqual(self.calls[2][1]["history"][-1]["body"], "发言2")
        self.assertIn("继续讨论", self.calls[2][1]["request"])

        self.room.change("send", t, "再说说细节", rounds=3)
        data = self.finish()
        self.assertEqual(data["room"]["reason"], "双方都已聊完")
        self.assertEqual(data["room"]["count"], 2)
        self.assertEqual(self.calls[4][1]["user_message"], "再说说细节")
        self.assertEqual(len(data["items"]), 8)

    def test_one_member_alone_cannot_end_before_the_limit(self):
        self.done_on.update({1, 3, 5})
        self.room.change("auto", rounds=3)
        data = self.finish()
        self.assertEqual([k for k, _ in self.calls], ["Alpha", "Beta"] * 3)
        self.assertEqual(data["room"]["reason"], "已达发言上限")
        self.assertFalse(data["room"]["ready"])

    def test_interjection_resets_pending_done_and_discards_late_agreement(self):
        self.wait_on = 2
        self.done_on.update({1, 2, 3, 4})
        t = self.room.change("auto", rounds=4)["topic"]
        self.assertTrue(self.start.wait(2))
        self.room.change("send", t, "@Alpha 还有一点")
        data = self.finish()
        self.assertEqual([m["body"] for m in data["items"]],
                         ["发言1", "@Alpha 还有一点", "发言3", "发言4"])
        self.assertEqual([m["author"] for m in data["items"]], ["Alpha", "我", "Alpha", "Beta"])
        self.assertEqual(data["room"]["reason"], "双方都已聊完")

    def test_pause_preserves_only_the_committed_member_signal(self):
        self.wait_on = 2
        self.done_on.update({1, 2, 3})
        t = self.room.change("auto", rounds=4)["topic"]
        self.assertTrue(self.start.wait(2))
        self.room.change("pause", t)
        paused = self.finish()["room"]
        self.assertEqual(paused["status"], "paused")
        self.assertTrue(paused["ready"])
        self.room.change("resume", t)
        data = self.finish()
        self.assertEqual([m["body"] for m in data["items"]], ["发言1", "发言3"])
        self.assertEqual(data["room"]["reason"], "双方都已聊完")

    def test_budget_without_done(self):
        for limit in (0, True, -1, 1.5, 2**63):
            with self.assertRaises(ValueError):
                self.room.change("auto", budget=limit)
        with patch("discussion.response", return_value=("已达成一致", False)):
            self.room.change("auto", rounds=7)
            data=self.finish()
        self.assertEqual(len(data["items"]),14)
        self.assertEqual(data["room"]["reason"],"已达发言上限")

    def test_non_boolean_done_cannot_end_or_publish(self):
        with patch("discussion.model_for", return_value=lambda messages, tools: speak("无效", "true")):
            self.room.change("auto", rounds=1)
            data = self.finish()
        self.assertEqual(data["room"]["status"], "paused")
        self.assertEqual(data["items"], [])
        self.assertIn("格式", data["room"]["reason"])


class SpeechContract(LoopbackCase):
    def test_only_group_tool_is_sent_and_quotes_survive(self):
        msg = speak('他说 "你好"，我说 “你好”')
        messages = [dict(role="system", content="测试"), dict(role="user", content="用户消息")]
        self.reply = chat_reply(calls=[function("speak", msg["arguments"])])
        self.assertEqual(self.load()(messages, [SPEAK]), msg)
        path, body = self.requests[0]
        self.assertNotIn("用户消息", path)
        self.assertEqual(body["messages"], messages)
        self.assertEqual(body["tools"], [dict(type="function", function=SPEAK)])
        self.assertFalse(body["parallel_tool_calls"])

    def test_group_json_decision_does_not_accept_other_actions(self):
        self.configure(tool_mode="json")
        model = self.load()
        messages = [dict(content="测试"), dict(content="输入")]
        self.reply = chat_reply(encode(speak("中文")))
        self.assertEqual(model(messages, [SPEAK]), speak("中文"))
        self.reply = chat_reply(encode(dict(name="post", arguments=dict(body="不得执行"))))
        self.assertIsNone(model(messages, [SPEAK]))
        self.assertEqual(len(self.requests), 2)
