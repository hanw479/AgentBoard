"""Offline coverage for committed review positions, source lookup and merge recovery."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import unittest
from unittest.mock import patch

import growth
import room_turns
from board import Board, encode
from server import Workspace


class RevisionTest(unittest.TestCase):
    me, other = "Beta", "Alpha"

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.profiles = Path(folder.name) / "profiles.json"
        self.profiles.write_text(encode({k: {"name": k, "task_tools": []}
                                         for k in (self.me, self.other)}), encoding="utf8")
        self.db = self.profiles.with_suffix(".db")
        self.ws = Workspace(self.db, self.profiles)
        self.board = Board(self.db, self.me, self.profiles)

    def seed(self, member):
        board = Board(self.db, member, self.profiles)
        with board.db(True) as c:
            for i in range(1, 28):
                board._put(c, str(i), member + str(i), "测试", 1, "group_self", "agent")

    def offline(self, on_call=None):
        calls = []

        def model(board):
            def speak(messages, tools):
                payload = json.loads(messages[1]["content"])
                calls.append(payload)
                if on_call:
                    on_call(len(calls))
                return {"name": "speak", "arguments": {"text": "发言", "done": True, "card_note": ""}}
            return speak

        stub = patch("discussion.model_for", model)
        stub.start()
        self.addCleanup(stub.stop)
        return calls

    def join(self):
        worker = self.ws.room.worker
        if worker:
            worker.join(5)
            self.assertFalse(worker.is_alive())

    def short_topic(self, member="Beta"):
        self.ws.room.change("auto", budget=1, first=member)
        self.join()
        with self.ws.conn() as c:
            room = self.ws.room.latest(c)
            self.assertEqual(room["status"], "ended", room["reason"])

    def stale_card(self, *, old=False, private=False):
        # Hold a real generation open while the owner withdraws an input on
        # another connection. An empty targets list is not proof of freshness.
        if old:
            self.seed(self.me)
            with self.ws.conn() as c:
                c.execute("INSERT INTO card_reviews VALUES(?,2,NULL)", (self.me,))
            key, secret = "24", self.me + "24"
        else:
            key, secret = "如约", "不再公开的旧笔记"
            self.ws.memory(dict(action="save", agent=self.me, key=key, body=secret, scope="shared"))
        calls = []
        started, release = Event(), Event()

        def model(board):
            def decide(messages, tools):
                calls.append(json.loads(messages[1]["content"]))
                if len(calls) == 1:
                    started.set()
                    release.wait(5)
                stale = len(calls) == 1
                return dict(name="speak", arguments=dict(text=secret if stale else "重新生成",
                            done=True, card_note=secret if stale else "", card_field="memory", targets=[]))
            return decide

        with patch("discussion.model_for", model):
            result = self.ws.room.change("auto", budget=1, first=self.me)
            try:
                self.assertTrue(started.wait(3))
                if private:
                    self.ws.memory(dict(action="save", agent=self.me, key=key, body=secret,
                                        rev=1, scope="private"))
                else:
                    self.ws.memory(dict(action="delete", agent=self.me, key=key, rev=1))
            finally:
                release.set()
                self.join()
        self.assertIn(secret, encode(calls[0]["review_notes" if old else "role_card"]))
        self.assertEqual(len(calls), 2)
        self.assertNotIn(secret, encode(calls[1]))
        with self.ws.conn() as c:
            lines = c.execute("SELECT body FROM discussion_lines WHERE topic=?", (result["topic"],))
            self.assertEqual([r[0] for r in lines], ["重新生成"])
            self.assertNotIn(secret, encode(growth.history(c, topic=result["topic"])))
            self.assertNotIn(secret, encode(self.board.card_context(c, group=True)))
            self.assertEqual(c.execute("SELECT turns FROM card_reviews WHERE agent=?",
                                       (self.me,)).fetchone()[0], 3 if old else 1)

    def test_shared_note_made_private_cannot_reappear_in_a_new_reflection(self):
        self.stale_card(private=True)

    def test_forgotten_review_input_cannot_reappear_in_a_new_reflection(self):
        self.stale_card(old=True)

    def test_unrelated_private_edits_do_not_repeat_a_call(self):
        self.seed(self.me)
        calls = self.offline(lambda i: self.board.write_card("私聊", "个人笔记", "本机") if i == 1 else None)
        self.short_topic()
        self.assertEqual(len(calls), 1)

    def test_discussion_recovers_when_worker_cannot_start(self):
        with patch("discussion.threading.Thread") as thread:
            thread.return_value.start.side_effect = RuntimeError("thread start")
            topic = self.ws.room.change("auto", budget=1, first=self.me)["topic"]
        self.assertIsNone(self.ws.room.worker)
        with self.ws.conn() as c:
            state = self.ws.room.latest(c)
            self.assertEqual(state["status"], "paused")
            self.assertIn("继续", state["reason"])
        calls = self.offline()
        self.ws.room.change("resume", topic)
        self.join()
        self.assertEqual(len(calls), 1)

    def test_ten_single_turn_topics_and_restart_cover_all_older_notes_per_member(self):
        self.seed(self.me)
        self.seed(self.other)
        calls = self.offline()
        for i in range(10):
            self.short_topic()
            if i in (0, 3, 7):
                self.short_topic(self.other)
            if i == 3:
                self.ws = Workspace(self.db, self.profiles)
        for member, expected in ((self.me, [3, 6, 9]), (self.other, [3])):
            utterances = [p for p in calls if p["speaker"] == member]
            reviews = [p for p in utterances if "review_notes" in p]
            self.assertEqual([i for i,p in enumerate(utterances,1) if "review_notes" in p], expected)
            self.assertEqual([n["body"] for p in reviews for n in p["review_notes"]],
                             [member + str(i) for i in range(24, 24 - 8*len(expected), -1)])
            self.assertTrue(all([n["key"] for n in p["role_card"]] == ["27","26","25"]
                                for p in reviews))

    def test_pause_late_reply_failure_and_rollback_retry_the_same_window(self):
        self.seed(self.me)
        started, release = Event(), Event()

        def interrupt(i):
            if i == 3:
                started.set()
                release.wait(5)
            if i == 4:
                raise ValueError("模拟发言失败")

        calls = self.offline(interrupt)
        self.short_topic()
        self.short_topic()
        topic = self.ws.room.change("auto", budget=1, first=self.me)["topic"]
        try:
            self.assertTrue(started.wait(3))
            self.ws.room.change("pause", topic)
        finally:
            release.set()
            self.join()
        self.ws.room.change("resume", topic)
        self.join()
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER fail_after_note BEFORE UPDATE OF count ON discussions
                         BEGIN SELECT RAISE(ABORT, 'rollback'); END""")
        self.ws.room.change("resume", topic)
        self.join()
        with self.ws.conn() as c:
            c.execute("DROP TRIGGER fail_after_note")
            self.assertEqual(c.execute("SELECT count(*) FROM discussion_lines WHERE topic=?",
                                       (topic,)).fetchone()[0], 0)
        self.ws.room.change("resume", topic)
        self.join()
        for _ in range(3):
            self.short_topic()
        self.assertEqual([i for i,p in enumerate(calls,1) if "review_notes" in p], [3,4,5,6,9])
        for call in calls[2:6]:
            self.assertEqual([n["key"] for n in call["review_notes"]], [str(i) for i in range(24,16,-1)])
        self.assertEqual(calls[8]["review_notes"][0]["key"], "16")

    def test_inserting_new_notes_between_reviews_does_not_displace_the_cursor(self):
        self.seed(self.me)
        calls = self.offline()
        for i in range(9):
            self.short_topic()
            if i in (2, 5):
                with self.board.db(True) as c:
                    for j in range(8):
                        self.board._put(c, f"新{i}-{j}", f"内容{i}-{j}", "测试", 1, "group_self", "agent")
        self.assertEqual([n["key"] for p in calls for n in p.get("review_notes", [])],
                         [str(i) for i in range(24,0,-1)])

    def test_same_speaker_interrupted_by_user_does_not_consume_the_review(self):
        self.seed(self.me)
        started, release = Event(), Event()

        def interrupt(i):
            if i == 3:
                started.set()
                release.wait(5)

        calls = self.offline(interrupt)
        self.short_topic()
        self.short_topic()
        topic = self.ws.room.change("auto", budget=1, first=self.me)["topic"]
        try:
            self.assertTrue(started.wait(3))
            self.ws.room.change("send", topic, "@Beta 补充问题")
        finally:
            release.set()
            self.join()
        self.assertEqual([i for i,p in enumerate(calls,1) if "review_notes" in p], [3,4])
        self.assertEqual(calls[2]["review_notes"], calls[3]["review_notes"])
        self.assertEqual([m["author"] for m in self.ws.state(self.me,topic,"room")["items"]], ["我",self.me])

    def test_message_to_an_already_paused_topic_does_not_start_a_background_reader(self):
        calls = self.offline()
        with self.ws.conn() as c:
            c.execute("INSERT INTO discussions(id,title,status,speaker,budget) VALUES(1,'等待','paused',?,1)",
                      (self.me,))
            room_turns.save(c, 1, [self.me, self.other], "round")
        # Keep the worker from immediately exiting and hiding an unwanted launch.
        with self.ws.lock:
            self.ws.room.change("send", 1, text="@Alpha 暂时留言")
            worker = self.ws.room.worker
        if worker:
            worker.join(5)
        self.assertIsNone(worker)
        self.assertFalse(calls)
        room = self.ws.state(self.me, 1, "room")
        self.assertEqual((room["room"]["status"], room["room"]["speaker"]), ("paused",self.other))

    def test_old_stream_callback_cannot_overwrite_the_next_speaker_or_reopen_a_closed_draft(self):
        callbacks, seen = [], []
        key = ("room", 1, "")

        def model(board):
            def speak(messages, tools):
                callbacks.append(speak.on_text)
                speak.on_text("当前草稿 " + board.me)
                if len(callbacks) == 2:
                    callbacks[0]("上一轮迟到的草稿")
                    seen.append(self.ws.live.current.get(key))
                return {"name":"speak", "arguments":{"text":"正式发言", "done":False}}
            return speak

        with patch("discussion.model_for", model):
            self.ws.room.change("auto", first=self.me, budget=2)
            self.join()
        self.assertEqual(seen, [{"id":2, "author":self.other, "text":"当前草稿 " + self.other}])
        callbacks[-1]("已结束的话题不再接收草稿")
        self.assertNotIn(key, self.ws.live.current)

    def ignored_utterance(self, on):
        with self.ws.conn() as c:
            c.execute(f"CREATE TRIGGER ignore_write BEFORE {on} BEGIN SELECT RAISE(IGNORE); END")

        def model(board):
            return lambda messages, tools: {"name":"speak", "arguments":{
                "text":"发言", "card_note":"有效发言后才能保存", "done":True}}

        with patch("discussion.model_for", model):
            self.ws.room.change("auto", first=self.me, budget=1)
            self.join()
        with self.ws.conn() as c:
            room = self.ws.room.latest(c)
            self.assertEqual((room["status"],room["count"]), ("paused",0))
            for table in ("discussion_lines","card_events","notes","card_meta","card_reviews"):
                self.assertEqual(c.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)

    def test_ignored_history_insert_rolls_back_speech_and_review(self):
        self.ignored_utterance("INSERT ON card_events")

    def test_ignored_speech_insert_cannot_create_a_phantom_note(self):
        self.ignored_utterance("INSERT ON discussion_lines")

    def test_ignored_review_insert_rolls_back_speech_and_note(self):
        self.ignored_utterance("INSERT ON card_reviews")

    def test_ignored_speaker_update_cannot_commit_the_same_turn_twice(self):
        self.ignored_utterance("UPDATE OF count ON discussions WHEN (SELECT count(*) FROM discussion_lines)=1")

    def test_ignored_user_message_does_not_create_an_active_empty_room(self):
        calls = self.offline()
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER ignore_user BEFORE INSERT ON discussion_lines
                         WHEN NEW.author='我' BEGIN SELECT RAISE(IGNORE); END""")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                self.ws.room.change("send", text="没有保存的开场", budget=1)
        finally:
            self.join()
        self.assertFalse(calls)
        with self.ws.conn() as c:
            self.assertIsNone(self.ws.room.latest(c))

    def test_legacy_cycle_selection_wraps_and_existing_speech_counts_survive_upgrade(self):
        self.seed(self.me)
        with self.ws.conn() as c:
            c.execute("INSERT INTO discussions(id,title,status,speaker,budget) VALUES(1,'旧话题','ended',?,2)",
                      (self.me,))
            c.executemany("INSERT INTO discussion_lines(topic,author,body) VALUES(1,?,'历史发言')",
                          [(self.me,), (self.other,), (self.me,)])
            self.assertEqual([n["key"] for n in growth.review(c,self.me,4)],
                             [str(i) for i in range(16,8,-1)])
        calls = self.offline()
        self.short_topic()
        self.assertEqual([n["key"] for n in calls[0]["review_notes"]], [str(i) for i in range(24,16,-1)])

    def put(self, body, *targets, topic=1):
        with self.board.db(True) as c:
            c.execute("""INSERT OR IGNORE INTO discussions(id,title,status,speaker,budget)
                         VALUES(?, '测试话题', 'ended', ?, 1)""", (topic, self.me))
            line = c.execute("INSERT INTO discussion_lines(topic,author,body) VALUES(?,?,?)",
                             (topic, self.me, "公开发言")).lastrowid
            all_notes = c.execute("SELECT key,rev FROM notes WHERE agent=? AND body IS NOT NULL", (self.me,))
            growth.apply(self.board, c, {"id":topic, "targets":list(targets), "card_note":body,
                                          "editable":dict(all_notes)}, line)
            return growth.history(c, self.me)["items"][0]

    def merge(self):
        first = self.put("经验甲", topic=1)["key"]
        second = self.put("经验乙", topic=2)["key"]
        third = self.put("经验丙", topic=3)["key"]
        self.put("修订过的甲", first, topic=4)
        return self.put("三条整合经验", first, second, third, topic=5)

    def undo(self, event, member="Beta"):
        with self.board.db(True) as c:
            return growth.undo(c, member, event)

    def notes(self):
        with self.ws.conn() as c:
            return [tuple(r) for r in c.execute("""SELECT key,body,source,rev,scope,writer
                            FROM notes LEFT JOIN card_meta USING(agent,key) WHERE agent=? ORDER BY key""",
                            (self.me,))]

    def test_undo_restores_sources_scope_and_writer_at_fresh_revisions(self):
        event = self.merge()
        self.assertTrue(event.get("undoable"))
        self.assertEqual([n["rev"] for n in event["previous"]], [2,1,1])
        self.assertTrue(self.board.recall("整合"))
        self.assertRaises(ValueError, self.undo, event["id"], self.other)
        result = self.undo(event["id"])
        self.assertEqual([n["rev"] for n in result["restored"]], [4,3,3])
        self.assertEqual(self.notes(), [
            ("群聊心得 #1","修订过的甲","群聊 #4 · 发言 #4",4,"group_self","agent"),
            ("群聊心得 #2","经验乙","群聊 #2 · 发言 #2",3,"group_self","agent"),
            ("群聊心得 #3","经验丙","群聊 #3 · 发言 #3",3,"group_self","agent")])
        self.assertFalse(self.board.recall("整合"))
        self.assertEqual(self.board.recall("修订")[0]["rev"], 4)
        self.assertRaises(ValueError, self.undo, event["id"])
        with self.ws.conn() as c:
            after = growth.history(c, topic=5)["items"]
        self.assertEqual(after[0]["action"], "撤销合并")
        self.assertFalse(after[1].get("undoable"))
        self.assertEqual(after[1]["previous"], event["previous"])

    def test_owner_recreates_absorbed_key_and_entire_undo_is_rejected(self):
        event = self.merge()
        self.assertTrue(event.get("undoable"))
        self.ws.memory(dict(agent=self.me, action="save", key="群聊心得 #3", rev=0, body="新私密记忆"))
        before = self.notes()
        self.assertRaises(ValueError, self.undo, event["id"])
        self.assertEqual(self.notes(), before)
        with self.ws.conn() as c:
            current = growth.history(c, topic=5)["items"]
        self.assertFalse(current[0].get("undoable"))
        self.assertNotIn("新私密记忆", encode(current))
        self.assertEqual(len(current), 1)

    def test_edit_of_main_note_or_source_blocks_undo_even_if_same_revision(self):
        event = self.merge()
        self.assertTrue(event.get("undoable"))
        with self.ws.conn() as c:
            c.execute("UPDATE notes SET source='人工更正' WHERE agent=? AND key=?", (self.me,event["key"]))
        before = self.notes()
        self.assertRaises(ValueError, self.undo, event["id"])
        self.assertEqual(self.notes(), before)
        self.put("后续修订", event["key"])
        self.assertRaises(ValueError, self.undo, event["id"])

    def test_storage_failure_during_undo_does_not_partially_restore_or_log(self):
        event = self.merge()
        self.assertTrue(event.get("undoable"))
        before = self.notes()
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER reject_restore BEFORE INSERT ON card_meta WHEN new.key='群聊心得 #3'
                         BEGIN SELECT RAISE(ABORT,'模拟写入失败'); END""")
        self.assertRaises(sqlite3.IntegrityError, self.undo, event["id"])
        self.assertEqual(self.notes(), before)
        with self.ws.conn() as c:
            self.assertEqual(growth.history(c, self.me)["items"][0]["id"], event["id"])

    def reject_ignored_undo(self, on):
        event = self.merge()
        before = self.notes()
        with self.ws.conn() as c:
            c.execute(f"CREATE TRIGGER ignore_restore BEFORE {on} BEGIN SELECT RAISE(IGNORE); END")
        self.assertRaises(sqlite3.IntegrityError, self.undo, event["id"])
        self.assertEqual(self.notes(), before)
        with self.ws.conn() as c:
            self.assertEqual(growth.history(c, self.me)["items"][0], event)

    def test_ignored_undo_note_update_cannot_leave_a_partial_restore(self):
        self.reject_ignored_undo("UPDATE ON notes WHEN NEW.key='群聊心得 #3'")

    def test_ignored_undo_metadata_insert_cannot_leave_a_partial_restore(self):
        self.reject_ignored_undo("INSERT ON card_meta WHEN NEW.key='群聊心得 #3'")

    def test_ignored_undo_journal_cannot_leave_a_restore_without_history(self):
        self.reject_ignored_undo("INSERT ON card_events")

    def reject_ignored_merge(self, on):
        first = self.put("记忆一")["key"]
        second = self.put("记忆二")["key"]
        before = self.notes()
        with self.ws.conn() as c:
            c.execute(f"CREATE TRIGGER ignore_merge BEFORE {on} BEGIN SELECT RAISE(IGNORE); END")
        self.assertRaises(sqlite3.IntegrityError, self.put, "合并内容", first, second)
        self.assertEqual(self.notes(), before)
        with self.ws.conn() as c:
            self.assertEqual([e["action"] for e in growth.history(c,self.me)["items"]], ["新增","新增"])

    def test_ignored_merge_tombstone_rolls_back_all_participants(self):
        self.reject_ignored_merge("UPDATE ON notes WHEN NEW.body IS NULL")

    def test_ignored_merge_metadata_removal_rolls_back_all_participants(self):
        self.reject_ignored_merge("DELETE ON card_meta")

    def test_ignored_history_erase_does_not_report_success_while_private_history_survives(self):
        event = self.merge()
        before = self.notes()
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER orphan BEFORE DELETE ON card_events WHEN OLD.key='群聊心得 #3'
                         BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.ws.memory(dict(agent=self.me, action="delete", key=event["key"], rev=event["rev"]))
        self.assertEqual(self.notes(), before)
        self.assertEqual(len(self.undo(event["id"])["restored"]), 3)

    def test_two_independent_clients_can_only_commit_one_undo(self):
        event = self.merge()
        another = Workspace(self.db, self.profiles)
        ready = Barrier(2)

        def restore(ws):
            ready.wait(timeout=4)
            try:
                return len(ws.undo_merge({"agent":self.me, "event":event["id"], "action":"undo"})["restored"])
            except ValueError:
                return 0

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(restore, (self.ws,another))), [0,3])
        self.assertEqual([n[3] for n in self.notes()], [4,3,3])
        with self.ws.conn() as c:
            self.assertEqual([e["action"] for e in growth.history(c,topic=5)["items"]], ["撤销合并","合并"])

    def test_forgetting_merged_note_erases_its_recoverable_history_chain_only(self):
        first = self.merge()
        second = self.put("另一段经验", topic=6)["key"]
        self.put("保留这条独立记录", topic=7)
        final = self.put("再次整合", second, first["key"], topic=8)
        self.ws.memory(dict(agent=self.me, action="delete", key=second, rev=final["rev"]))
        with self.ws.conn() as c:
            self.assertEqual([r[0] for r in c.execute("SELECT body FROM card_events WHERE agent=?",
                                                     (self.me,))], ["保留这条独立记录"])
            self.assertFalse(growth.history(c, topic=5)["items"])
        self.assertRaises(ValueError, self.undo, first["id"])
        self.assertRaises(ValueError, self.undo, final["id"])

    def test_old_merge_journal_is_readable_but_not_reversible_and_can_be_forgotten(self):
        event = self.merge()
        legacy = [{"body": n["body"], "key": n["key"]} for n in event["previous"]]
        with self.ws.conn() as c:
            c.execute("UPDATE card_events SET previous=? WHERE id=?", (encode(legacy),event["id"]))
            old = growth.history(c, self.me)["items"][0]
        self.assertEqual(old["previous"], legacy)
        self.assertFalse(old.get("undoable"))
        self.assertRaises(ValueError, self.undo, event["id"])
        self.ws.memory(dict(agent=self.me, action="delete", key=event["key"], rev=event["rev"]))
        with self.ws.conn() as c:
            self.assertFalse(growth.history(c,self.me)["items"])
        self.assertRaises(ValueError, self.undo, event["id"])

    def test_forgetting_one_restored_note_leaves_a_later_independent_merge_reversible(self):
        first = self.merge()
        self.ws.undo_merge({"agent":self.me, "event":first["id"], "action":"undo"})
        followup = self.put("乙丙整合", "群聊心得 #2", "群聊心得 #3", topic=6)
        self.ws.memory(dict(agent=self.me, action="delete", key=first["key"], rev=4))
        with self.ws.conn() as c:
            journal = growth.history(c, self.me)
        self.assertNotIn("修订过的甲", encode(journal))
        self.assertIn("乙丙整合", encode(journal))
        self.assertEqual(len(self.undo(followup["id"])["restored"]), 2)

    def test_forgetting_merge_after_absorbed_key_is_recreated_keeps_only_new_content(self):
        event = self.merge()
        self.ws.memory(dict(agent=self.me, action="save", key="群聊心得 #3", rev=0, body="独立的新笔记"))
        self.ws.memory(dict(agent=self.me, action="delete", key=event["key"], rev=event["rev"]))
        with self.ws.conn() as c:
            self.assertNotIn("经验丙", encode(growth.history(c, self.me)))
        self.assertEqual(self.board.recall(key="群聊心得 #3")[0]["body"], "独立的新笔记")

    def recreate_and_forget(self, key):
        saved = self.ws.memory(dict(agent=self.me, action="save", key=key, rev=0, body="重建的私密笔记"))
        self.ws.memory(dict(agent=self.me, action="delete", key=key, rev=saved["rev"]))

    def test_forgetting_recreated_secondary_then_primary_leaves_no_orphaned_sibling(self):
        merged = self.merge()
        self.recreate_and_forget("群聊心得 #2")
        self.ws.memory(dict(agent=self.me, action="delete", key=merged["key"], rev=merged["rev"]))
        card = self.ws.state(self.me, 0, "card")
        self.assertFalse(card["items"])
        self.assertFalse(card["events"]["items"])
        with self.ws.conn() as c:
            self.assertFalse(growth.history(c, topic=3)["items"])
            self.assertEqual(c.execute("SELECT count(*) FROM card_events WHERE agent=?",
                                       (self.me,)).fetchone()[0], 0)

    def test_forgetting_recreated_secondary_drops_old_merge_data_but_not_later_self_notes(self):
        merged = self.merge()
        self.board.write_card("群聊心得 #3", "独立的同名自记", "私聊", 2)
        self.recreate_and_forget("群聊心得 #2")
        card = self.ws.state(self.me, 0, "card")
        self.assertEqual({n["body"] for n in card["items"]}, {"三条整合经验", "独立的同名自记"})
        self.assertEqual([e["body"] for e in card["events"]["items"]], ["独立的同名自记"])
        self.assertRaises(ValueError, self.undo, merged["id"])
        self.ws.memory(dict(agent=self.me, action="delete", key=merged["key"], rev=merged["rev"]))
        with self.ws.conn() as c:
            self.assertEqual([e["body"] for e in growth.history(c,self.me)["items"]], ["独立的同名自记"])
            for topic in range(1,6):
                self.assertFalse(growth.history(c, topic=topic)["items"])

    def test_forgetting_a_reused_outer_key_cleans_nested_legacy_batches(self):
        inner = self.merge()
        with self.ws.conn() as c:
            old = [{"key":n["key"], "body":n["body"]} for n in inner["previous"]]
            c.execute("UPDATE card_events SET previous=? WHERE id=?", (encode(old), inner["id"]))
        primary = self.put("旧主条", topic=6)["key"]
        sibling = self.put("外层自记", topic=7)["key"]
        outer = self.put("第二次整合", primary, inner["key"], sibling, topic=8)
        self.put("后来独立写入", topic=9)
        self.recreate_and_forget(sibling)
        self.assertEqual(self.board.recall(key=primary)[0]["body"], "第二次整合")
        self.assertRaises(ValueError, self.undo, outer["id"])
        self.ws.memory(dict(agent=self.me, action="delete", key=primary, rev=outer["rev"]))
        with self.ws.conn() as c:
            self.assertEqual([e["body"] for e in growth.history(c,self.me)["items"]], ["后来独立写入"])
            for topic in range(1,9):
                self.assertFalse(growth.history(c, topic=topic)["items"])

    def test_forgetting_secondary_after_undo_erases_embedded_versions_from_topic_and_agent(self):
        event = self.merge()
        self.undo(event["id"])
        self.ws.memory(dict(agent=self.me, action="delete", key="群聊心得 #2", rev=3))
        with self.ws.conn() as c:
            for history in (growth.history(c, self.me),growth.history(c, topic=5)):
                self.assertNotIn("经验乙", encode(history))
            self.assertIn("修订过的甲", encode(growth.history(c, self.me)))
        self.assertRaises(ValueError, self.undo, event["id"])

    def test_historical_source_not_in_latest_page_is_bounded_and_topic_scoped(self):
        self.put("首条经验", topic=1)
        with self.ws.conn() as c:
            c.executemany("INSERT INTO discussion_lines(topic,author,body) VALUES(1,?,?)",
                          [(self.me, "发言" + str(i)) for i in range(2,501)])
        self.put("新话题", topic=2)
        page = self.ws.state(self.me, 1, "room", 80, before=112)
        self.assertIn(112, [m["id"] for m in page["items"]])
        self.assertEqual(page["room"]["id"], 1)
        self.assertEqual(page["anchor"], 112)
        self.assertTrue(page["more"] and page["more_after"])
        self.assertLessEqual(len(page["items"]), 80)
        self.assertTrue(all(m["topic"] == 1 for m in page["items"]))
        for wrong in (0, 2, 987):
            with self.assertRaises(ValueError):
                self.ws.state(self.me, wrong, "room", before=112)
        self.assertRaises(ValueError, self.ws.state, self.me, 1, "room", before=501)
