"""Faults below the private journal must not mint a committed tool receipt."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from board import Board, encode
from runtime import run_turn
from server import Workspace


class TurnSafety(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.db, self.cfg = root/"data.db",root/"profiles.json"
        self.cfg.write_text(encode({k:dict(name=k,task_tools=["create","claim","resolve"])
                                   for k in ("Alpha","Beta")}),"utf8")
        self.ws = Workspace(self.db,self.cfg)
        self.b = Board(self.db,"Alpha",self.cfg)
        self.other = Board(self.db,"Alpha",self.cfg)

    def test_recent_recall_changed_during_decision_cannot_be_posted(self):
        self.b.remember("暗号", "旧纸条", "来源")
        seen = []
        def model(messages, tools):
            p = json.loads(messages[1]["content"])
            seen.append(p)
            if len(seen) == 1:
                return dict(name="recall", arguments={"key": "暗号"})
            if len(seen) == 2:
                self.assertFalse(p["snapshot"]["notes"])
                old = p["recent"][0]["result"][0]["body"]
                self.other.remember("暗号", "新纸条", "来源", 1)
                return dict(name="post", arguments={"body": old})
            return dict(name="finish", arguments=dict(answer="好", progress="好", next_step="无"))
        self.assertEqual(run_turn(self.b, "核对", model, 3), "好")
        self.assertFalse(self.b.feed())
        self.assertFalse(seen[-1]["recent"][-1]["ok"])
        self.assertNotIn("旧纸条", encode(seen[-1]))

    def test_changed_snapshot_rejects_final_step_even_if_text_was_restored(self):
        self.b.remember("潮汐", "核对潮汐", "来源")
        def model(messages, tools):
            self.assertIn("核对潮汐", messages[1]["content"])
            self.other.forget("潮汐", 1)
            self.other.remember("潮汐", "核对潮汐", "来源", 2)
            return dict(name="finish", arguments=dict(answer="好", progress="好", next_step="无"))
        with self.assertRaisesRegex(RuntimeError, "步数上限"):
            run_turn(self.b, "潮汐", model, 1)
        self.assertEqual(self.b.snapshot("")["state"]["rev"], 0)

    def test_changes_outside_prompt_do_not_invalidate_finish(self):
        self.b.write_card("设定", "简洁", "私聊")
        self.b.remember("日期", "周五", "来源")
        teammate = Board(self.db, "Beta", self.cfg)
        def model(messages, tools):
            self.assertIn("简洁", messages[1]["content"])
            self.assertNotIn("周五", messages[1]["content"])
            teammate.write_card("设定", "详细", "私聊")
            self.other.forget("日期", 1)
            return dict(name="finish", arguments=dict(answer="好", progress="好", next_step="无"))
        self.assertEqual(run_turn(self.b, "核对", model, 1), "好")

    def test_after_forget_recent_results_exclude_deleted_text_and_source(self):
        self.b.remember("memo", "廊桥秘密备忘", "廊桥秘密来源")
        seen = []
        def model(messages,tools):
            turn = json.loads(messages[1]["content"])
            seen.append(turn)
            if len(seen) == 1:
                return dict(name="recall",arguments={"key":"memo"})
            if len(seen) == 2:
                return dict(name="forget",arguments={"key":"memo","rev":1})
            return dict(name="finish",arguments=dict(answer="ok",progress="ok",next_step="ok"))
        run_turn(self.b,"核对备忘",model)
        self.assertIn("廊桥秘密备忘",encode(seen[1]["recent"]))
        self.assertNotIn("廊桥秘密",encode(seen[-1]))
        self.assertNotIn("memo",encode(seen[-1]["recent"]))

    def test_concurrent_edit_filters_the_old_value_but_keeps_other_matching_items(self):
        self.b.remember("风向","出发前核对潮汐","来源一")
        self.b.remember("波浪","出发前查看海图","来源二")
        seen = []
        def model(messages,tools):
            turn = json.loads(messages[1]["content"])
            seen.append(turn)
            if len(seen)==1:
                return dict(name="recall",arguments={"query":"出发前"})
            if len(seen)==2:
                self.other.remember("风向","新版资料","更新后",1)
                return dict(name="feed",arguments={})
            return dict(name="finish",arguments=dict(answer="ok",progress="ok",next_step="ok"))
        run_turn(self.b,"复查",model)
        self.assertIn("核对潮汐",encode(seen[1]))
        self.assertNotIn("核对潮汐",encode(seen[2]))
        self.assertIn("查看海图",encode(seen[2]))

    def test_silently_ignored_writes_do_not_create_receipts_or_finish_turn(self):
        def call(name,**arguments):
            return dict(name=name,arguments=arguments)
        finish = call("finish",answer="ok",progress="ok",next_step="ok")
        with self.ws.conn() as c:
            c.execute("INSERT INTO posts(author,body) VALUES('Beta','公开提醒')")
        for table,op in (("tasks",call("create",goal="test")),
                         ("posts",call("create",goal="涉及任务和留言")),
                         ("notes",call("remember",key="abc",body="测试",source="测试")),
                         ("card_meta",call("write_card",key="abc",body="测试",source="测试")),
                         ("receipts",call("ack",post=1)),("states",finish)):
            with self.subTest(table=table):
                with self.ws.conn() as c:
                    c.execute(f"CREATE TRIGGER fail BEFORE INSERT ON {table} BEGIN SELECT RAISE(IGNORE); END")
                script = iter((op,finish))
                class Model:
                    def __call__(self, *_):
                        return next(script)
                try:
                    with patch("server.model_for",return_value=Model()):
                        chat = self.ws.send("Alpha",0,"测试")["chat"]
                        stop = time.monotonic()+4
                        while self.ws.running and time.monotonic()<stop:
                            time.sleep(.005)
                    state = self.ws.state("Alpha",chat,"chat")
                    row = state["items"][0]["turn"]
                    self.assertEqual(row["status"],"failed")
                    self.assertFalse(row["operations"])
                    self.assertFalse(any(m["role"]=="assistant" for m in state["items"]))
                finally:
                    with self.ws.conn() as c:
                        c.execute("DROP TRIGGER fail")
        self.assertFalse(self.b.tasks())
        self.assertFalse(self.b.recall())
        self.assertEqual(len(self.b.inbox()),1)
        self.assertEqual(self.b.snapshot("")["state"]["rev"],0)
