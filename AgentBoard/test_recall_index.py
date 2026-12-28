"""The optimized path and the original token scoring must agree, even across rollback."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from board import Board, encode, tokens


def reference(board, query, limit=5):
    with board.db() as c:
        q = tokens(query)
        matches = []
        for row in c.execute("""SELECT key,body,source,rev,updated FROM notes WHERE agent=?
                            AND body IS NOT NULL ORDER BY updated DESC,rowid DESC""", (board.me,)):
            score = 3 * len(q & tokens(row["key"])) + len(q & tokens(row["body"]))
            if query and query.casefold() in (row["key"] + " " + row["body"]).casefold():
                score += 5
            if score or not query:
                matches.append((score, dict(row)))
        matches.sort(key=lambda pair: -pair[0])
        return [r for _,r in matches[:limit]]


class RecallIndexTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "a.db"
        self.cfg = Path(temp.name) / "p.json"
        self.cfg.write_text(encode({k:{"name":k, "task_tools":["create","claim"]} for k in "ab"}), "utf8")
        self.a = Board(self.db, "a", self.cfg)
        self.b = Board(self.db, "b", self.cfg)

    def test_ignored_epoch_write_cannot_keep_a_live_index_for_a_changed_note(self):
        self.a.remember("色彩", "淡蓝", "原始")
        self.assertTrue(self.a.recall("淡蓝"))
        with self.a.db(True) as c:
            c.execute("""CREATE TRIGGER reject_stamp BEFORE UPDATE ON note_epochs
                         BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.a.remember("色彩", "殷红", "修改", 1)
        self.assertEqual(self.a.recall("淡蓝")[0]["body"], "淡蓝")
        self.assertFalse(self.a.recall("殷红"))
        with self.a.db(True) as c:
            c.execute("DROP TRIGGER reject_stamp")
        self.a.remember("色彩", "殷红", "修改", 1)
        self.assertFalse(self.a.recall("淡蓝"))
        self.assertTrue(self.a.recall("殷红"))

    def test_reference_order_ties_partial_words_punctuation_and_normalization(self):
        with self.a.db(True) as c:
            c.executemany("INSERT INTO notes VALUES(?,?,?,?,?,?)",
                          [("a",f"路径缓存 {i}",["图查询 A_x12; ＡＣ/ＤＣ", "记忆与关键词",
                             "消息 ＧＰＴ", "Straße _test 🚢", "ABcDefgh"][i%5], "中文", 1, f"00:0{i%3}")
                           for i in range(120)])
        for q in ("", "路径缓存", "存", "图查", "ABcDE", "GPT", "keyword", "缓存/图查询", "ＡＣ", "ＡＣ/ＤＣ",
                  "AC/DC", "StraSSe", "_test", "🚢", ";", "5 图查", "12", "未出现"):
            with self.subTest(q=q):
                self.assertEqual(reference(self.a,q), self.a.recall(q))

    def test_warm_calls_across_boards_skip_retokenizing_and_keep_mail_and_tasks_live(self):
        self.a.remember("先前记忆", "灯塔", "test")
        first = self.a.snapshot("灯塔")
        self.b.post("新消息",target="a")
        task = self.b.create("查看灯塔")
        self.a.claim(task["task"])
        again = Board(self.db,"a",self.cfg)
        with patch("board.tokens", wraps=tokens) as count:
            latest = again.snapshot("灯塔")
            self.assertEqual(1,count.call_count)
        self.assertEqual(first["notes"],latest["notes"])
        self.assertEqual(latest["active"]["goal"],"查看灯塔")
        self.assertIn("新消息",[r["body"] for r in latest["inbox"]])

    def test_update_delete_forget_and_same_revision_sql_changes(self):
        self.a.remember("笔记", "雾港", "源")
        self.assertTrue(self.a.recall("雾港"))
        other = Board(self.db,"a",self.cfg)
        other.remember("笔记", "灯塔", "源", 1)
        self.assertFalse(self.a.recall("雾港"))
        self.assertTrue(self.a.recall("灯塔"))
        with self.b.db(True) as c:
            c.execute("UPDATE notes SET body='日出' WHERE key='笔记'")
        self.assertEqual(self.a.recall("日出")[0]["body"],"日出")
        other.forget("笔记",2)
        self.assertEqual(self.a.recall("日出"),[])
        self.assertEqual(self.a.recall(key="笔记")[0]["rev"],3)
        with self.a.db(True) as c:
            c.execute("INSERT INTO notes VALUES('a','风','海浪','源',1,'t')")
        self.assertTrue(self.a.recall("海浪"))
        with self.a.db(True) as c:
            c.execute("UPDATE notes SET agent='b' WHERE key='风'")
        self.assertFalse(self.a.recall("海浪"))
        self.assertTrue(self.b.recall("海浪"))
        with self.b.db(True) as c:
            c.execute("DELETE FROM notes WHERE key='风'")
        self.assertFalse(self.b.recall("海浪"))

    def test_rollback_does_not_reuse_a_later_identical_version(self):
        self.a.remember("航标", "启航", "源")
        with self.assertRaises(RuntimeError), self.a.atomic():
            self.a.remember("航标","落日","源",1)
            self.assertEqual(self.a.recall("落日")[0]["rev"],2)
            raise RuntimeError
        self.a.remember("航标","归港","源",1)
        self.assertFalse(self.a.recall("落日"))
        self.assertTrue(self.a.recall("归港"))

    def test_parallel_boards_databases_and_agents_are_isolated(self):
        boards = [self.a,self.b,Board(self.db.with_name("b.db"),"a",self.cfg)]
        for b,s in zip(boards,"甲乙丙"):
            b.remember("标签","私人"+s,"源")
        def work(i):
            b = boards[i%3]
            self.assertEqual(b.recall("私人")[0]["body"],"私人"+"甲乙丙"[i%3])
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(work,range(45)))

    def test_sql_import_with_ignore_or_replace_always_invalidates_warm_terms(self):
        self.a.remember("引航笔记", "旧观测", "源")
        self.assertTrue(self.a.recall("旧观测"))
        with self.b.db(True) as c:
            c.execute("UPDATE OR IGNORE notes SET body='浓雾',rev=2 WHERE key='引航笔记'")
        self.assertFalse(self.a.recall("旧观测"))
        self.assertEqual(self.a.recall("浓雾")[0]["rev"],2)
        with self.b.db(True) as c:
            c.execute("INSERT OR IGNORE INTO notes VALUES('a','新词','晴朗','源',1,'n')")
        self.assertEqual(self.a.recall("晴朗")[0]["key"],"新词")
        with self.b.db(True) as c:
            c.execute("INSERT OR REPLACE INTO notes VALUES('a','新词','多云','源',1,'n')")
        self.assertTrue(self.a.recall("多云"))
