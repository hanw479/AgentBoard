"""End-to-end memory checks using a scratch workspace and intercepted adapters."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bench_memory
from board import Board, encode
import growth
from server import Workspace
import trpg


class DiscussionMemory(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profiles = Path(tmp.name) / "profiles.json"
        self.profiles.write_text(encode({a: dict(name=a, task_tools=[]) for a in ("Alpha", "Beta")}),
                                 encoding="utf-8")
        self.db = self.profiles.with_suffix(".db")
        self.ws = Workspace(self.db, self.profiles)
        self.agent = Board(self.db, "Beta", self.profiles)
        self.agent.write_card("个人", "禁止分享", "私聊")
        self.seed(100, 27)
        self.calls = []

        def model(board):
            def decide(messages, tools):
                self.assertNotIn("禁止分享", encode(messages))
                self.calls.append(json.loads(messages[1]["content"]))
                return dict(name="speak", arguments=dict(text="公开发言", done=False))
            return decide
        mock = patch("discussion.model_for", model)
        mock.start()
        self.addCleanup(mock.stop)

    def seed(self, start, count):
        with self.agent.db(True) as c:
            for i in range(start, start + count):
                growth.apply(self.agent, c, dict(id=1, card_note=f"经验{i}"), i)

    def join(self):
        thread = self.ws.room.worker
        if thread:
            thread.join(5)
            self.assertFalse(thread.is_alive())

    def topic(self, budget=1):
        self.ws.room.change("auto", first="Beta", budget=budget)
        self.join()
        self.assertEqual(self.ws.state("Beta", 0, "room")["room"]["status"], "ended")

    def test_upgrade_rolls_back_both_review_and_line_on_failed_commit(self):
        # Re-create a pre-upgrade database with two committed lines for Beta.
        self.topic(budget=4)
        with self.ws.conn() as c:
            c.execute("DROP TABLE card_reviews")
        self.ws = Workspace(self.db, self.profiles)
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER deny_count BEFORE UPDATE OF count ON discussions
                         BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
        topic = self.ws.room.change("auto", first="Beta", budget=1)["topic"]
        self.join()
        with self.ws.conn() as c:
            self.assertEqual(self.ws.room.latest(c)["status"], "paused")
            self.assertIsNone(c.execute("SELECT 1 FROM discussion_lines WHERE topic=?", (topic,)).fetchone())
            c.execute("DROP TRIGGER deny_count")
        self.ws = Workspace(self.db, self.profiles)
        self.ws.room.change("resume", topic)
        self.join()
        failed, retried = self.calls[-2:]
        self.assertEqual(len(failed["review_notes"]), 8)
        self.assertEqual(failed["review_notes"], retried["review_notes"])
        self.topic()
        self.assertNotIn("review_notes", self.calls[-1])

    def test_deleted_boundary_and_owner_edit_cannot_restore_old_notes(self):
        self.topic(budget=5)
        first = self.calls[-1]["review_notes"]
        self.assertEqual(len(first), 8)
        self.ws.memory(dict(agent="Beta", action="delete", key=first[-1]["key"], rev=1))
        self.ws.memory(dict(agent="Beta", action="save", key="群聊心得 #115", rev=1,
                            body="禁止分享", scope="private"))
        self.topic(budget=5)
        self.assertEqual([n["key"] for n in self.calls[-1]["review_notes"]],
                         [f"群聊心得 #{n}" for n in range(114, 106, -1)])

    def test_partial_final_batch_wraps_after_restart(self):
        self.seed(200, 1)
        # 28 entries minus the three newest gives three full pages and one single entry.
        keys = list(range(124, 99, -1))
        expected = [keys[:8], keys[8:16], keys[16:24], keys[24:], keys[:8]]
        for ids in expected:
            self.ws = Workspace(self.db, self.profiles)
            self.topic(budget=5)
            notes = self.calls[-1]["review_notes"]
            self.assertEqual([n["key"] for n in notes], [f"群聊心得 #{i}" for i in ids])


class MemoryBenchmark(unittest.TestCase):
    def test_all_synthetic_cases(self):
        with patch("subprocess.Popen", side_effect=AssertionError("评测不能启动外部进程")), \
                patch("socket.socket.connect", side_effect=AssertionError("评测不能联网")):
            report = bench_memory.benchmark(sizes=(10, 30), samples=3)
        self.assertEqual(report["checks"]["group_coverage"], dict(hits=24, total=24))
        self.assertEqual(report["version"], 2)
        for check in ("card_strategy_reuse", "card_member_isolation", "card_strategy_forget"):
            self.assertEqual(report["checks"][check], dict(hits=1, total=1))
        self.assertEqual(report["checks"]["campaign_6_seats"], dict(hits=54, total=54))
        self.assertEqual(report["campaign_input_chars"]["count"], 189)
        self.assertEqual(report["campaign_input_chars"]["six_seats"]["count"], 54)
        self.assertTrue(report["passed"], report["checks"])
        self.assertEqual([m["notes"] for m in report["snapshot_latency"]], [10, 30])
        for row in report["snapshot_latency"]:
            self.assertLessEqual(row["p50_ms"], row["p95_ms"])

    def test_full_history_and_other_seats_secret_cannot_fake_a_pass(self):
        original = trpg.request

        def overshare(c):
            actor, payload = original(c)
            if payload["task"] == "act" and payload["count"] == 6:
                payload["history"] = c["history"][:]
                payload.pop("earlier", None)
                payload["leak"] = c["goals"][payload["seat"] % 6]
            return actor, payload

        with patch("trpg.request", overshare):
            scores = {}
            bench_memory.campaign_cases(scores)
        self.assertEqual(scores["campaign_6_seats"], (54, 54))
        self.assertFalse(scores["campaign_budget"])
        self.assertFalse(scores["seat_isolation"])
