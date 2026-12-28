"""Offline tests for incremental display, unlimited mode, and stopping."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from live_text import LiveText
from server import Workspace
from streaming import visible


class StreamTest(unittest.TestCase):
    def test_deltas_and_partial_escapes(self):
        start = '{"text":"'
        self.assertEqual(visible(start + "茶", True), "茶")
        self.assertEqual(visible(start + '茶\\', True), "茶")
        self.assertEqual(visible(start + r'茶\u6c', True), "茶")
        self.assertEqual(visible(start + r'茶\u6c34\"好\"', True), '茶水"好"')
        self.assertEqual(visible(start + r'\ud83d\udc0b","done":false}', True), "🐋")
        self.assertEqual(visible('{"name":"speak","arguments":{"text":"一二三', True), "一二三")
        self.assertEqual(visible('{"name":"finish","arguments":{"answer":"第一行\\n二', False), "第一行\n二")
        self.assertEqual(visible('{"name":"finish","answer":"正文","arguments_json":"{}"}', False), "正文")

    def test_no_unrelated_content(self):
        for value in ['{"name":"remember","arguments":{"answer":"本地笔记"}}',
                      '{"thinking":"隐藏内容"}', '{"name":"finish","arguments":{"progress":"步骤"}}',
                      '诊断信息 {"text":"内容"}']:
            for group in (False, True):
                self.assertEqual(visible(value,group),"")

    def test_separate_channels_and_reconnect(self):
        live = LiveText()
        room,private = ("room",1,""),("chat",1,"Beta")
        live.publish(private,{"text":"私聊"})
        feed=live.listen(room)
        self.assertIsNone(next(feed)["text"])
        live.publish(room,{"text":"公"})
        self.assertEqual(next(feed)["text"], "公")
        live.publish(room,{"text":"公开"})
        self.assertEqual(next(live.listen(room))["text"], "公开")
        live.publish(room,None)
        self.assertIsNone(next(feed)["text"])
        self.assertEqual(next(live.listen(private))["text"], "私聊")


class RoundsTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.w=Workspace(Path(tmp.name)/"test.db")
        self.room=self.w.room

    def test_invalid_rounds(self):
        for n in (0,-1,True,0.5,"3",2**53):
            with self.assertRaises(ValueError):
                self.room.change("auto",rounds=n)
        with self.assertRaises(ValueError):
            self.room.change("auto",unlimited="false")

    def test_unlimited_continues_until_both_members_are_done(self):
        replies = [("说完了", True), ("我还有一点", False), ("这点值得展开", False),
                   ("我说完了", True), ("那就先到这儿", True)]
        previous = []

        def exchange(board, topic, lines, publish, cancel):
            previous.append(bool(topic["ready"]))
            if topic["count"] >= len(replies):  # Bound the test if agreement is ignored.
                self.room.change("stop", topic["id"])
                return "不应发布", False
            publish("正在回复")
            return replies[topic["count"]]

        with patch("discussion.response", side_effect=exchange):
            t = self.room.change("auto", unlimited=True)["topic"]
            worker = self.room.worker
            if worker:
                worker.join(3)
                self.assertFalse(worker.is_alive())
            data = self.w.state("Beta", t, "room")
            self.assertEqual(previous, [False, True, False, False, True])
            self.assertEqual(data["room"]["status"], "ended")
            self.assertEqual(data["room"]["reason"], "双方都已聊完")
            self.assertEqual([m["body"] for m in data["items"]], [body for body, _ in replies])
            self.assertFalse(self.w.live.current)

    def test_unlimited_pause_and_stop_clear_drafts(self):
        first,second=Event(),Event()
        def exchange(board,topic,lines,publish,cancel):
            if topic["count"]>=86:
                publish("未完成")
                (second if first.is_set() else first).set()
                cancel.wait(4)
                return "过期内容",True
            return "完成",False
        with patch("discussion.response",side_effect=exchange):
            t=self.room.change("auto",unlimited=True)["topic"]
            thread=self.room.worker
            try:
                self.assertTrue(first.wait(8))
                s=self.w.state("Alpha",0,"room")
                self.assertEqual((s["room"]["count"],s["room"]["budget"]),(86,0))
                self.assertEqual(len(s["items"]),80)
                self.assertTrue(s["more"])
                self.assertEqual(len(self.w.state("Alpha",t,"room",160)["items"]),86)
                self.room.change("pause",t)
                thread.join(4)
                self.assertFalse(thread.is_alive())
                self.assertFalse(self.w.live.current)
                self.room.change("resume",t)
                self.assertTrue(second.wait(3))
            finally:
                worker=self.room.worker
                self.room.change("stop",t)
                if worker:
                    worker.join(4)
            s=self.w.state("Beta",0,"room")
            self.assertEqual(s["room"]["count"],86)
            self.assertEqual(s["room"]["status"],"ended")
            self.assertFalse(self.w.live.current)
            self.assertNotIn("过期内容",str(s["items"]))

    def test_finite_continuation(self):
        with patch("discussion.response",return_value=("OK",False)):
            t=self.room.change("auto",rounds=1)["topic"]
            self.room.worker.join(3)
            self.assertEqual(self.w.state("Beta",0,"room")["room"]["count"],2)
            self.room.change("resume",t,rounds=3)
            self.room.worker.join(3)
            s=self.w.state("Beta",t,"room")
            self.assertEqual(s["room"]["count"],6)
            self.assertEqual(len(s["items"]),8)
