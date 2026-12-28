"""Private chat fault injection. All profiles, models and databases are isolated."""
import json
import sqlite3
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import private_turns
from board import Board, encode
from runtime import run_turn
from server import Workspace


def action(name, **args):
    return {"name": name, "arguments": args}


CREATE = action("create", goal="验收")
FINISH = action("finish", answer="完成", progress="已创建", next_step="核对")


class Model:
    def __init__(self, *script):
        self.script = iter(script)
        self.calls = 0
        self.prompts = []

    def __call__(self, messages, tools):
        self.prompts.append(json.loads(messages[1]["content"]))
        self.calls += 1
        call = next(self.script)
        if isinstance(call, Exception):
            raise call
        return call


class PrivateTurns(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.db = root / "test.db"
        self.profiles = root / "profiles.json"
        self.agent = "Alpha"
        self.profiles.write_text(encode({
            self.agent: {"name": "甲", "task_tools": ["create", "claim", "resolve"], "steps": 16},
            "Beta": {"name": "乙", "task_tools": []}
        }), encoding="utf-8")
        self.ws = Workspace(self.db, self.profiles)
        self.b = Board(self.db, self.agent, self.profiles)

    def wait(self, workspace=None):
        workspace = workspace or self.ws
        end = time.monotonic() + 5
        while time.monotonic() < end:
            with workspace.lock:
                if not workspace.running:
                    return
            time.sleep(.005)
        self.fail("私聊未结束")

    def items(self, chat=1, agent=None):
        return self.ws.state(agent or self.agent, chat, "chat")["items"]

    def test_finish_rolls_back_checkpoint_when_reply_fails(self):
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER fail_reply BEFORE INSERT ON messages
                WHEN NEW.role='assistant' BEGIN SELECT RAISE(ABORT,'private-diagnostic'); END""")
        with patch("server.model_for", return_value=Model(CREATE, FINISH)):
            sent = self.ws.send(self.agent, 0, "创建")
            self.wait()
        self.assertEqual(len(self.b.tasks()), 1)
        self.assertEqual(self.b.snapshot("")["state"]["rev"], 0)
        items = self.items()
        self.assertNotIn("assistant", [m["role"] for m in items])
        self.assertNotIn("private-diagnostic", encode(items))
        turn = items[0]["turn"]
        self.assertEqual((turn["id"], turn["status"]), (sent["request_id"], "failed"))
        self.assertEqual([(o["name"], o["object_id"]) for o in turn["operations"]],
                         [("create", 1)])

    def test_read_steps_do_not_erase_successful_writes(self):
        model = Model(CREATE, action("feed"), action("tasks"), FINISH)
        self.assertEqual(run_turn(self.b, "创建", model), "完成")
        payload = model.prompts[-1]
        self.assertEqual([op["name"] for op in payload["recent"]], ["feed", "tasks"])
        self.assertIn("operations", payload)
        self.assertEqual([op["result"] for op in payload["operations"]],
                         [{"task": 1, "post": 1}])

    def test_forgotten_card_cannot_be_recreated_by_an_inflight_decision(self):
        self.b.write_card("设定", "已撤回的内容", "私聊")
        editor = self.b

        class Edit(Model):
            def __call__(self, messages, tools):
                if not self.calls:
                    editor.forget("设定", 1)
                return super().__call__(messages, tools)

        model = Edit(action("write_card", key="新卡", body="已撤回的内容", source="私聊"), FINISH)
        self.send(model)
        self.assertIn("已撤回的内容", encode(model.prompts[0]))
        self.assertNotIn("已撤回的内容", encode(model.prompts[1]))
        self.assertFalse(model.prompts[1]["recent"][-1]["ok"])
        self.assertEqual(self.b.recall(key="新卡"), [])
        ops = self.items()[0]["turn"]["operations"]
        self.assertEqual([o["name"] for o in ops], ["finish"])

    def test_stale_finish_rolls_back_and_resume_preserves_prior_receipts(self):
        self.b.write_card("设定", "撤回的偏好", "私聊")
        editor = self.b

        class Edit(Model):
            def __call__(self, messages, tools):
                if self.calls == 1:
                    editor.forget("设定", 1)
                return super().__call__(messages, tools)

        model = Edit(CREATE, action("finish", answer="撤回的偏好", progress="撤回的偏好",
                                    next_step="核对"), RuntimeError("离线中断"))
        self.send(model)
        turn = self.items()[0]["turn"]
        self.assertEqual(turn["status"], "failed")
        self.assertEqual([op["name"] for op in turn["operations"]], ["create"])
        self.assertNotIn("撤回的偏好", encode(self.items()))
        self.assertEqual(self.b.snapshot("")["state"]["rev"], 0)
        self.send(Model(CREATE, FINISH), None, 1, resume=True)
        self.assertEqual(len(self.b.tasks()), 1)
        turn = self.items()[0]["turn"]
        self.assertEqual(turn["status"], "completed")
        self.assertEqual([op["name"] for op in turn["operations"]], ["create", "finish"])

    def test_startup_interrupts_only_running_turns_and_versions_the_change(self):
        with self.ws.conn() as c:
            c.execute("INSERT INTO conversations(agent,title) VALUES(?, '旧聊天')", (self.agent,))
            c.executemany("INSERT INTO messages(chat,role,body) VALUES(1,'user',?)",
                          [("升级前",), ("已完成",), ("未完成",)])
            c.executemany("""INSERT INTO private_turns(message,agent,chat,request_id,status)
                             VALUES(?,?,1,?,?)""",
                          [(2, self.agent, "old", "completed"), (3, self.agent, "new", "running")])
            version = c.execute("SELECT max(version) FROM private_turns").fetchone()[0]
        self.ws = Workspace(self.db, self.profiles)
        items = self.items()
        self.assertNotIn("turn", items[0])
        self.assertEqual(items[1]["turn"]["status"], "completed")
        self.assertEqual(items[2]["turn"], {"id": "new", "status": "interrupted", "attempt": 1, "operations": []})
        with self.ws.conn() as c:
            updated = c.execute("SELECT message FROM private_turns WHERE version>?", (version,))
            self.assertEqual([r[0] for r in updated], [3])
            other = [{"id": 3, "role": "user", "chat": 1}]
            private_turns.annotate(c, "Beta", 1, other)
            self.assertNotIn("turn", other[0])

    def test_board_transaction_rolls_back_side_effects_with_its_receipt(self):
        with self.assertRaisesRegex(ValueError, "回执失败"):
            with self.b.atomic() as c:
                self.b.create("事务内")
                self.assertEqual(c.execute("SELECT count(*) FROM posts").fetchone()[0], 1)
                raise ValueError("回执失败")
        self.assertFalse(self.b.tasks())
        self.assertFalse(self.b.feed())
        self.assertEqual(self.b.create("事务后"), {"task": 1, "post": 1})

    def send(self, model, text="创建", chat=0, request_id="r1", *, resume=False, agent=None):
        with patch("server.model_for", return_value=model):
            sent = self.ws.send(agent or self.agent, chat, text, request_id, resume=resume)
            self.wait()
            return sent

    def test_duplicate_send_while_running_and_after_completion(self):
        started, release = threading.Event(), threading.Event()

        class Blocked(Model):
            def __call__(self, messages, tools):
                started.set()
                release.wait(5)
                return super().__call__(messages, tools)

        with patch("server.model_for", return_value=Blocked(CREATE, FINISH)):
            try:
                first = self.ws.send(self.agent, 0, "创建", "r1")
                self.assertTrue(started.wait(3))
                self.assertEqual(self.ws.send(self.agent, 0, "创建", "r1"), first)
                self.assertEqual(self.ws.send(self.agent, 1, "创建", "r1"), first)
                self.assertEqual(self.items()[0]["turn"]["status"], "running")
                self.assertRaises(ValueError, self.ws.send, self.agent, 0, "改了", "r1")
                self.assertRaises(ValueError, self.ws.send, self.agent, 1, "创建", "r2")
            finally:
                release.set()
                self.wait()
        self.assertEqual(self.send(Model(CREATE, FINISH)), first)
        self.assertEqual(self.send(Model(CREATE, FINISH), None, 1, resume=True), first)
        self.assertEqual([m["role"] for m in self.items()], ["user", "assistant"])
        self.assertEqual(self.items()[0]["turn"]["status"], "completed")
        self.assertEqual(len(self.b.tasks()), 1)
        self.send(Model(CREATE, FINISH), chat=1, request_id="r2")
        self.assertEqual(len(self.b.tasks()), 2)
        self.assertEqual([m["body"] for m in self.items()], ["创建", "完成", "创建", "完成"])

    def test_bad_requests_and_agent_isolation(self):
        self.send(Model(CREATE, RuntimeError("private-key")))
        for rid in ("", False, 7, "a b", "x"*129, {"id": 1}):
            with self.subTest(rid=rid), self.assertRaises(ValueError):
                self.ws.send(self.agent, 1, "创建", rid)
        for agent, chat, text, rid in (("Beta", 1, None, "r1"), ("Beta", 0, "", "r1"),
                                       (self.agent, 0, None, "r1"), (self.agent, 2, None, "r1"),
                                       (self.agent, 1, "改了", "r1"), (self.agent, 1, "", "r2"),
                                       (self.agent, 1, None, None)):
            with self.subTest(agent=agent, chat=chat, rid=rid), self.assertRaises(ValueError):
                self.ws.send(agent, chat, text, rid, resume=True)
        self.assertRaises(ValueError, self.ws.send, self.agent, 1, "创建", "x", resume=1)
        self.assertRaises(ValueError, self.ws.send, "Beta", 1, "创建", "r1")
        self.assertFalse(self.items(1, "Beta"))
        other = Model(CREATE, action("post", body="乙", author=self.agent), FINISH)
        self.send(other, agent="Beta")
        self.assertFalse(other.prompts[0]["operations"])
        self.assertFalse(other.prompts[-1]["recent"][-1]["ok"])
        self.assertEqual(len(self.b.tasks()), 1)
        self.assertEqual(len(self.b.feed()), 1)
        self.assertEqual(self.items(2, "Beta")[0]["turn"]["operations"][0]["name"], "finish")
        self.assertNotIn("private-key", encode(self.items()))

    def test_numbered_replay_and_deliberate_identical_writes(self):
        model = Model(action("create", goal="验收", operation_id=1), action("tasks"), action("feed"),
                      action("create", operation_id=1, goal="验收"),
                      action("create", operation_id=1, goal="不同操作"),
                      action("create", operation_id=0, goal="零"),
                      action("create", operation_id=9, goal="跳号"),
                      action("create", operation_id=2, goal="验收"), FINISH)
        self.send(model)
        self.assertEqual(model.prompts[3]["operations"][0]["result"], {"task": 1, "post": 1})
        self.assertEqual(model.prompts[4]["recent"][-1]["result"], {"task": 1, "post": 1})
        for i in (5, 6, 7):
            self.assertFalse(model.prompts[i]["recent"][-1]["ok"])
        self.assertEqual([t["goal"] for t in self.b.tasks()], ["验收", "验收"])
        self.assertEqual([(o["id"], o["step"], o["name"]) for o in self.items()[0]["turn"]["operations"]],
                         [(1, 1, "create"), (2, 8, "create"), (3, 9, "finish")])
        self.send(Model(CREATE, CREATE, FINISH), chat=1, request_id="r2")
        self.assertEqual(len(self.b.tasks()), 4)

    def test_explicit_resume_recovers_all_receipts_and_original_history(self):
        self.send(Model(FINISH), "之前", request_id="prior")
        self.send(Model(CREATE, action("post", body="留言"), RuntimeError("internal reasoning")), chat=1)
        self.assertEqual(self.items()[2]["turn"]["status"], "failed")
        self.assertNotIn("internal reasoning", encode(self.items()))
        self.ws = Workspace(self.db, self.profiles)
        self.send(Model(CREATE, FINISH), chat=1)  # Delivery retry only.
        self.assertEqual(self.items()[2]["turn"]["status"], "failed")
        model = Model(action("tasks"), CREATE, action("post", body="留言", operation_id=2), FINISH)
        self.send(model, None, 1, resume=True)
        self.assertEqual([h["content"] for h in model.prompts[0]["history"]], ["之前", "完成"])
        self.assertEqual([o["name"] for o in model.prompts[0]["operations"]], ["create", "post"])
        self.assertEqual(model.prompts[-1]["next_operation_id"], 3)
        self.assertEqual(model.prompts[2]["recent"][-1]["result"], {"task": 1, "post": 1})
        self.assertEqual(len(self.b.tasks()), 1)
        self.assertEqual(len(self.b.feed()), 2)
        self.assertEqual(self.items()[2]["turn"]["status"], "completed")
        self.assertEqual(sum(m["role"] == "user" for m in self.items()), 2)
        self.assertEqual(self.b.snapshot("")["state"]["rev"], 2)

    def test_failure_recording_write_rolls_back_task_and_post(self):
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON private_operations
                BEGIN SELECT RAISE(ABORT,'internal receipt diagnostic'); END""")
        self.send(Model(CREATE, FINISH))
        self.assertFalse(self.b.tasks())
        self.assertFalse(self.b.feed())
        self.assertEqual(self.items()[0]["turn"]["operations"], [])
        self.assertEqual(self.items()[0]["turn"]["status"], "failed")
        self.assertNotIn("internal receipt diagnostic", encode(self.items()))
        with self.ws.conn() as c:
            c.execute("DROP TRIGGER reject_receipt")
        self.send(Model(CREATE, FINISH), "", 1, resume=True)
        self.assertEqual(len(self.b.feed()), 1)
        self.assertEqual(self.items()[0]["turn"]["status"], "completed")

    def test_restart_fences_late_writes_from_previous_attempt(self):
        old, new = self.ws, None
        self.b.write_card("测试", "接管前", "私聊")
        entered, release = threading.Event(), threading.Event()
        resumed, complete = threading.Event(), threading.Event()

        class Old(Model):
            def __call__(self, messages, tools):
                if self.calls:
                    entered.set()
                    release.wait(6)
                return super().__call__(messages, tools)

        class New(Model):
            def __call__(self, messages, tools):
                resumed.set()
                complete.wait(6)
                return super().__call__(messages, tools)

        previous = Old(CREATE, action("post", body="迟到"), FINISH)
        try:
            with patch("server.model_for", return_value=previous):
                old.send(self.agent, 0, "创建", "r1")
                self.assertTrue(entered.wait(3))
            self.ws = new = Workspace(self.db, self.profiles)
            self.assertEqual(self.items()[0]["turn"]["status"], "interrupted")
            self.b.write_card("测试", "接管后", "私聊", 1)
            with patch("server.model_for", return_value=New(CREATE, FINISH)):
                new.send(self.agent, 1, None, "r1", resume=True)
                self.assertTrue(resumed.wait(3))
                release.set()
                self.wait(old)
                self.assertEqual(previous.calls, 2)
                self.assertNotIn("接管后", encode(previous.prompts))
                self.assertEqual(self.items()[0]["turn"]["status"], "running")
                self.assertEqual(len(self.b.feed()), 1)
        finally:
            release.set()
            complete.set()
            self.wait(old)
            if new:
                self.wait(new)
        self.assertEqual([m["role"] for m in self.items()], ["user", "assistant"])
        self.assertEqual(self.items()[0]["turn"]["status"], "completed")
        self.assertEqual(len(self.b.tasks()), 1)
        self.assertEqual(len(self.b.feed()), 1)

    def test_all_write_kinds_record_numbers_without_note_text_or_arguments(self):
        Board(self.db, "Beta", self.profiles).post("提醒", target=self.agent)
        model = Model(action("ack", post=1), CREATE, action("claim", task=1),
                      action("checkpoint", progress="开始", next_step="处理", rev=1),
                      action("post", body="已接手", task=1),
                      action("remember", key="记忆标题", body="隐私内容", source="内部来源"),
                      action("write_card", key="另一标题", body="私聊观察", source="私聊来源"),
                      action("forget", key="记忆标题", rev=1),
                      action("resolve", task=1, result="验收通过"), FINISH)
        self.send(model)
        operations = self.items()[0]["turn"]["operations"]
        self.assertEqual([(o["name"], o["object_id"]) for o in operations], [
            ("ack", 1), ("create", 1), ("claim", 1), ("checkpoint", 2), ("post", 4),
            ("remember", 1), ("write_card", 2), ("forget", 1), ("resolve", 1), ("finish", 4)])
        self.assertEqual([o["post_id"] for o in operations if "post_id" in o], [2, 3, 5])
        with self.ws.conn() as c:
            stored = str([tuple(r) for r in c.execute("SELECT * FROM private_operations")])
            self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())
        for value in ("记忆标题", "隐私内容", "内部来源", "另一标题", "私聊观察", "私聊来源", "已接手"):
            self.assertNotIn(value, encode(operations)+stored)
        self.assertEqual([o["name"] for o in model.prompts[-1]["operations"]],
                         [o["name"] for o in operations[:-1]])

    def test_ignored_receipt_can_never_leave_an_unrecorded_write(self):
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER skip_receipt BEFORE INSERT ON private_operations
                         BEGIN SELECT RAISE(IGNORE); END""")
        self.send(Model(CREATE, FINISH))
        self.assertFalse(self.b.tasks())
        self.assertFalse(self.b.feed())
        self.assertEqual(self.items()[0]["turn"]["status"], "failed")

    def test_ignored_reply_cannot_complete_the_turn(self):
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER skip_reply BEFORE INSERT ON messages
                         WHEN NEW.role='assistant' BEGIN SELECT RAISE(IGNORE); END""")
        self.send(Model(FINISH))
        self.assertEqual(self.b.snapshot("")["state"]["rev"], 0)
        self.assertEqual(self.items()[0]["turn"]["status"], "failed")

    def test_stale_text_callbacks_cannot_resurrect_a_draft(self):
        started, resume = threading.Event(), threading.Event()

        class Stream(Model):
            def __call__(self, messages, tools):
                self.on_text("草稿")
                started.set()
                resume.wait(5)
                return super().__call__(messages, tools)

        model = Stream(FINISH)
        with patch("server.model_for", return_value=model):
            try:
                self.ws.send(self.agent, 0, "测试", "r1")
                self.assertTrue(started.wait(3))
                key = ("chat", 1, self.agent)
                self.assertEqual(self.ws.live.current[key]["text"], "草稿")
                late = model.on_text
            finally:
                resume.set()
                self.wait()
        self.assertNotIn(key, self.ws.live.current)
        late("过期草稿")
        self.assertNotIn(key, self.ws.live.current)

    def test_annotating_one_page_does_not_scan_the_entire_turn_history(self):
        # Count SQLite instructions, so this detects a scan without a timing assertion.
        with self.ws.conn() as c:
            c.execute("INSERT INTO conversations(agent,title) VALUES(?, '长会话')", (self.agent,))

            def append(start, end):
                c.executemany("INSERT INTO messages(id,chat,role,body) VALUES(?,1,'user','消息')",
                              ((i,) for i in range(start, end)))
                c.executemany("""INSERT INTO private_turns(message,agent,chat,request_id,status)
                                 VALUES(?,?,1,?,'completed')""",
                              ((i, self.agent, str(i)) for i in range(start, end)))

            def work():
                items = [dict(id=i, role="user", chat=1) for i in range(1, 81)]
                ticks = []
                c.set_progress_handler(lambda: ticks.append(1), 100)
                try:
                    private_turns.annotate(c, self.agent, 1, items)
                finally:
                    c.set_progress_handler(None, 0)
                self.assertEqual([m["turn"]["id"] for m in items], [str(i) for i in range(1, 81)])
                return len(ticks)

            append(1, 161)
            baseline = work()
            append(161, 5_001)
            self.assertLess(work(), 3*baseline)

    def test_resume_needs_a_new_number_for_deliberate_repeat(self):
        self.send(Model(CREATE, RuntimeError("中断")))
        model = Model(action("create", goal="重新表述"), action("create", operation_id=2, goal="验收"), FINISH)
        self.send(model, "", 1, resume=True)
        self.assertFalse(model.prompts[1]["recent"][-1]["ok"])
        self.assertEqual([t["goal"] for t in self.b.tasks()], ["验收", "验收"])
        self.assertEqual(self.items()[0]["turn"]["status"], "completed")

    def test_thread_launch_failure_is_recoverable_without_resending_the_question(self):
        with patch("private_turns.threading.Thread.start", side_effect=RuntimeError("private detail")):
            result = self.ws.send(self.agent, 0, "创建")
        self.assertFalse(self.ws.running)
        self.assertEqual(self.items()[0]["turn"]["status"], "failed")
        self.assertNotIn("private detail", encode(self.items()))
        self.send(Model(CREATE, FINISH), None, result["chat"], result["request_id"], resume=True)
        self.assertEqual([m["body"] for m in self.items() if m["role"] == "user"], ["创建"])
        self.assertEqual(self.items()[0]["turn"]["status"], "completed")

    def test_decision_loses_authority_if_original_request_changes(self):
        # The database can change on another connection while the model is busy.
        def invalidate(c, sql):
            c.execute("INSERT INTO conversations(agent,title) VALUES('Alpha','另一段')")
            c.execute("INSERT INTO messages(chat,role,body) VALUES(1,'user','创建')")
            c.execute(sql)

        changes = [
            ("UPDATE conversations SET agent='Beta' WHERE id=1", CREATE),
            ("UPDATE conversations SET agent='Beta' WHERE id=1", FINISH),
            ("UPDATE conversations SET agent='Beta' WHERE id=1", RuntimeError("模型失败")),
            ("UPDATE private_turns SET request_id='r2'", CREATE),
            ("UPDATE private_turns SET agent='Beta'", FINISH),
            ("UPDATE private_turns SET message=2", FINISH),
            ("UPDATE private_turns SET chat=2", CREATE),
            ("UPDATE messages SET chat=2 WHERE id=1", FINISH),
            ("UPDATE messages SET role='other' WHERE id=1", CREATE),
            ("UPDATE messages SET body='替代' WHERE id=1", FINISH),
            ("UPDATE messages SET body='替代' WHERE id=1", RuntimeError("模型失败")),
        ]
        for i, (sql, decision) in enumerate(changes):
            with self.subTest(change=sql, decision=decision):
                self.ws = Workspace(self.db.with_name(f"changed-{i}.db"), self.profiles)
                ws = self.ws

                class Changed(Model):
                    def __call__(self, messages, tools):
                        if not self.calls:
                            with ws.conn() as c:
                                invalidate(c, sql)
                        return super().__call__(messages, tools)

                self.send(Changed(decision, FINISH))
                with ws.conn() as c:
                    for table in ("tasks", "posts", "states", "private_operations"):
                        self.assertEqual(c.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
                    self.assertEqual(c.execute("SELECT count(*) FROM messages").fetchone()[0], 2)
                    self.assertEqual(c.execute("SELECT status FROM private_turns").fetchone()[0],
                                     "running")

    def test_failure_message_rechecks_ownership_after_status_write(self):
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER transfer_after_failure AFTER UPDATE OF status ON private_turns
                         WHEN NEW.status='failed' BEGIN
                         UPDATE conversations SET agent='Beta' WHERE id=NEW.chat; END""")
        self.send(Model(RuntimeError("模型诊断")))
        self.assertEqual([m["role"] for m in self.items(1, "Beta")], ["user"])

    def test_invalidated_request_before_thread_launch_cannot_receive_an_error(self):
        def failed_start():
            with self.ws.conn() as c:
                c.execute("UPDATE messages SET body='别的问题' WHERE id=1")
            raise RuntimeError("无法启动")

        with patch("private_turns.threading.Thread.start", side_effect=failed_start):
            self.ws.send(self.agent, 0, "创建", "r1")
        self.assertFalse(self.ws.running)
        self.assertEqual([m["role"] for m in self.items()], ["user"])
        self.assertEqual(self.items()[0]["turn"]["status"], "running")

    def test_note_identity_survives_edits_forgetting_and_restart(self):
        self.send(Model(action("remember", key="  标题  ", body="旧值", source="私聊"),
                        action("write_card", key="标题", body="新值", source="私聊", rev=1),
                        action("forget", key="标题", rev=2), FINISH))
        self.ws = Workspace(self.db, self.profiles)
        self.send(Model(action("remember", key="标题", body="重建", source="私聊", rev=3),
                        FINISH), chat=1, request_id="r2")
        self.send(Model(action("remember", key="标题", body="另一位", source="私聊"), FINISH),
                  agent="Beta")
        notes = [op for m in self.items() if m["role"] == "user"
                 for op in m["turn"]["operations"] if op["name"] != "finish"]
        self.assertEqual(len(notes), 4)
        self.assertEqual(len({op["object_id"] for op in notes}), 1)
        self.assertEqual([op["rev"] for op in notes], [1, 2, 3, 4])
        other = self.items(2, "Beta")[0]["turn"]["operations"][0]
        self.assertNotEqual(other["object_id"], notes[0]["object_id"])
        with self.ws.conn() as c:
            self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())
            self.assertEqual(c.execute("SELECT count(*) FROM private_note_ids").fetchone()[0], 2)
            stored = str([tuple(r) for r in c.execute("SELECT * FROM private_operations")])
        for value in ("标题", "旧值", "新值", "重建", "另一位", "私聊"):
            self.assertNotIn(value, encode(notes)+stored)

    def test_multiple_failures_remain_historical_after_success(self):
        self.send(Model(RuntimeError("诊断信息")))
        self.send(Model(RuntimeError("诊断信息")), None, 1, resume=True)
        self.send(Model(FINISH), None, 1, resume=True)
        items = self.items()
        self.assertEqual(items[0]["turn"]["status"], "completed")
        self.assertEqual([m["role"] for m in items], ["user", "error", "error", "assistant"])
        for attempt, message in enumerate(items[1:3], 1):
            self.assertIn(str(attempt), message["body"])
            self.assertIn("尝试", message["body"])
            self.assertIn("回执", message["body"])
            self.assertNotIn("本轮未完成", message["body"])
            self.assertNotIn("诊断信息", message["body"])

    def test_resume_delivery_retry_keeps_same_attempt_after_a_second_failure(self):
        self.send(Model(RuntimeError("first")))
        self.assertEqual(self.items()[0]["turn"]["attempt"], 1)
        def resume(model, attempt):
            with patch("server.model_for", return_value=model):
                result = self.ws.send(self.agent, 1, None, "r1", resume=True, expected_attempt=attempt)
                self.wait()
                return result
        first = Model(RuntimeError("second"))
        duplicate = Model(FINISH)
        self.assertEqual(resume(first, 1), resume(duplicate, 1))
        self.assertEqual(duplicate.calls, 0)
        self.assertEqual(len(self.items()), 3)
        self.assertEqual(self.items()[0]["turn"]["attempt"], 2)
        for invalid in (True, "2", 3, -1):
            with self.assertRaises(ValueError):
                resume(duplicate, invalid)
        resume(duplicate, 2)
        self.assertEqual(duplicate.calls, 1)
        self.assertEqual(self.items()[0]["turn"]["status"], "completed")

    def test_database_lock_during_failure_does_not_leave_member_busy(self):
        entered, release = threading.Event(), threading.Event()

        class Waiting(Model):
            def __call__(self, messages, tools):
                if self.calls:
                    entered.set()
                    release.wait(5)
                return super().__call__(messages, tools)

        with patch("server.model_for", return_value=Waiting(CREATE, RuntimeError("stop"))):
            self.ws.send(self.agent, 0, "创建", "r1")
            try:
                self.assertTrue(entered.wait(3))
                with self.ws.conn() as writer:
                    writer.execute("BEGIN IMMEDIATE")
                    release.set()
                    self.wait()
                    self.assertIn(self.agent, self.ws.pending_failures)
                    self.assertEqual(self.items()[0]["turn"]["status"], "running")
            finally:
                release.set()
        self.assertEqual(self.items()[0]["turn"]["status"], "failed")
        self.assertNotIn(self.agent, self.ws.pending_failures)
        self.send(Model(CREATE, FINISH), None, 1, resume=True)
        self.assertEqual(self.items()[0]["turn"]["status"], "completed")
        self.assertEqual(len(self.b.tasks()), 1)

    def test_unreadable_receipt_isolated_to_one_message_and_never_replayed(self):
        self.send(Model(CREATE, RuntimeError("stop")))
        self.send(Model(FINISH), "下一个问题", 1, "r2")
        for bad in ("result='{'", "result='[]'", "result=CAST(x'ff' AS TEXT)",
                    "result='{\"task\":99,\"post\":1}'", "step=-1"):
            with self.subTest(bad=bad):
                with self.ws.conn() as c:
                    c.execute("UPDATE private_operations SET result=?,step=1 WHERE message=1",
                              (encode(dict(task=1, post=1)),))
                    c.execute("UPDATE private_operations SET " + bad + " WHERE message=1")
                items = self.items()
                self.assertEqual(items[0]["turn"]["status"], "damaged")
                self.assertEqual(items[0]["turn"]["operations"], [])
                self.assertEqual(items[2]["turn"]["status"], "completed")
                with self.assertRaisesRegex(ValueError, "回执"):
                    self.ws.send(self.agent, 1, None, "r1", resume=True)
        self.assertEqual(len(self.b.tasks()), 1)

    def test_ignored_resume_cannot_start_a_worker_or_report_success(self):
        self.send(Model(RuntimeError("failed")))
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER block BEFORE UPDATE OF attempt ON private_turns
                         BEGIN SELECT RAISE(IGNORE); END""")
        with patch("private_turns.threading.Thread") as worker:
            with self.assertRaises(sqlite3.IntegrityError):
                self.ws.send(self.agent, 1, "", "r1", resume=True)
            worker.assert_not_called()

    def test_failed_status_write_can_be_recovered_without_restart_or_duplicate_message(self):
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER fail_status BEFORE UPDATE OF status ON private_turns
                WHEN NEW.status='failed' BEGIN SELECT RAISE(ABORT, 'transient write failure'); END""")
        self.send(Model(CREATE, RuntimeError("停下")))
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT status FROM private_turns").fetchone()[0], "running")
            c.execute("DROP TRIGGER fail_status")
        self.assertEqual(self.items()[0]["turn"]["status"], "failed")
        self.assertEqual([r["role"] for r in self.items()], ["user", "error"])
        self.send(Model(CREATE, FINISH), None, 1, resume=True)
        self.assertEqual(len(self.b.tasks()), 1)
        self.assertEqual(self.items()[0]["turn"]["status"], "completed")

    def test_delayed_answer_and_error_refer_to_the_original_question_in_chat_and_history(self):
        self.send(Model(RuntimeError("fail")), "问题甲")
        self.send(Model(FINISH), "问题乙", 1, "r2")
        self.send(Model(FINISH), None, 1, resume=True)
        items = self.items()
        self.assertEqual([r["role"] for r in items], ["user", "error", "user", "assistant", "assistant"])
        self.assertEqual(items[1]["reply_to"], items[0]["id"])
        self.assertEqual(items[4]["reply_to"], items[0]["id"])
        self.assertEqual(items[0]["turn"]["operations"][-1]["message_id"], items[4]["id"])
        model = Model(FINISH)
        self.send(model, "问题丙", 1, "r3")
        recent = model.prompts[0]["history"]
        self.assertEqual(recent[-1]["reply_to"], recent[0]["id"])
        self.assertEqual(recent[-2]["reply_to"], recent[1]["id"])
        self.assertEqual(recent[-1]["content"], "完成")

    def test_ambiguous_legacy_replay_requires_original_operation_number(self):
        self.send(Model(CREATE, CREATE, RuntimeError("中断")))
        model = Model(CREATE, action("create", goal="验收", operation_id=2),
                      action("create", goal="验收", operation_id=1), FINISH)
        self.send(model, None, 1, resume=True)
        ambiguous = model.prompts[1]["recent"][-1]
        self.assertFalse(ambiguous["ok"])
        self.assertIn("编号", ambiguous["error"])
        self.assertEqual(model.prompts[2]["recent"][-1]["result"], {"task": 2, "post": 2})
        self.assertEqual(model.prompts[3]["recent"][-1]["result"], {"task": 1, "post": 1})
        self.assertEqual(len(self.b.tasks()), 2)
        self.assertEqual(len(self.b.feed()), 2)
        self.assertEqual(self.items()[0]["turn"]["status"], "completed")
