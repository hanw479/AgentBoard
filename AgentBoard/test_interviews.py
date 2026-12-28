"""Offline AP1 interviews over the usual room scheduler and a loopback model."""
import json
import sqlite3
import unittest
from http.client import HTTPConnection
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import bonds
import discussion
import test_workspace_routes as routes
from board import Board, encode
from server import Workspace
from test_openai_model import LoopbackCase, PROFILE, function, response


class InterviewRoutes(unittest.TestCase):
    setUp = routes.WorkspaceRoutes.setUp
    request = routes.WorkspaceRoutes.request

    def test_room_post_cannot_supply_an_interview_transaction(self):
        command = dict(source={"ref": {"memory_id": 1, "rev": 1}}, members=["Alpha", "Beta"],
                       mode="handoff", host=None, guest="Alpha", question="伪造的提问")
        for extras in ({}, {"transaction": {"in_transaction": True}}, {"interview": command},
                       {"transaction": 1, "interview": command}, command):
            self.request("room", dict(agent="Alpha", action="interview", **extras), 400)
        self.assertIsNone(self.request("state?view=room")["room"])
        self.assertIsNone(self.workspace.room.worker)


class Interviews(LoopbackCase):
    def setUp(self):
        super().setUp()
        self.configure(stream=False)
        self.profiles = self.root / "profiles.json"
        self.team = {k: dict(PROFILE, name="同伴" if k in "AB" else k, task_tools=["claim"],
                             personality="性格" + k, instructions="私设" + k, enabled=k != "Z")
                     for k in "ABCDEFGXZ"}
        self.profiles.write_text(encode(self.team), "utf8")
        self.restart()
        self.summary = "供能 3/3，校光 1/2，未点亮"
        with self.ws.conn() as c:
            item = bonds.save(c, source="game", origin=dict(room=17, round=2), kind="event",
                              witnesses=list("ABCDEFGZ"), body=self.summary)
            self.source = self.resolve(c, dict(memory_id=item["id"], rev=item["rev"]), ["A", "B"])
        self.reply = response(calls=[function("speak", dict(text="先一起报缺口", done=True))])
        self.addCleanup(self.join)

    def workspace(self):
        ws = Workspace(self.root / "app.db", self.profiles)
        if not hasattr(ws, "afterparty"):
            ws.afterparty = SimpleNamespace()
        ws.afterparty.resolve = self.resolve
        return ws

    def restart(self):
        self.ws = self.workspace()

    def resolve(self, c, ref, audience):
        item = bonds.get(c, ref["memory_id"])
        if (item["rev"] != ref["rev"] or item["source"] != "game" or item["kind"] != "event"
                or not set(audience) <= set(item["witnesses"])):
            raise ValueError("内部诊断不可外发")
        return dict(ref=ref, body=item["body"], witnesses=item["witnesses"],
                    game_type="beacon", **item["origin"])

    def start(self, run=True, budget=6, **changes):
        args = dict(source=self.source, members=["A", "B"], mode="handoff",
                    host=None, guest="B", question="校光差了多少？")
        with self.ws.lock, self.ws.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            topic = self.ws.room.change("interview", transaction=c, interview={**args, **changes},
                                        budget=budget)["topic"]
        if run:
            self.ws.room.after_interview(topic)
        return topic

    def join(self):
        self.release.set()
        thread = self.ws.room.worker
        if thread:
            thread.join(8)
            self.assertFalse(thread.is_alive())
        return self.ws.state("A", 0, "room")

    def inputs(self):
        return [json.loads(body["messages"][1]["content"]) for _, body in self.requests]

    def test_owner_question_and_summary_are_separate_and_use_only_the_two_authorized_cards(self):
        self.ws.memory(dict(action="save", agent="B", key="公开", body="本人公开设定", scope="shared"))
        self.ws.memory(dict(action="save", agent="B", key="私人", body="私人记号", scope="private"))
        topic = self.start()
        page = self.join()
        self.assertEqual(topic, page["room"]["id"])
        self.assertEqual([row["author"] for row in page["items"]], ["我", "B", "A"])
        self.assertEqual(page["room"]["interview"]["question_line"], page["items"][0]["id"])
        self.assertEqual(page["room"]["interview"]["body"], self.summary)
        self.assertNotIn(self.summary, encode(page["items"]))
        payload, second = self.inputs()
        self.assertEqual(payload["user_message"], "校光差了多少？")
        self.assertEqual(second["history"][-1]["author"], "B")
        self.assertEqual(payload["interview"]["settlement"]["body"], self.summary)
        self.assertIn("本人公开设定", encode(payload))
        self.assertNotIn("本人公开设定", encode(second))
        for _, body in self.requests:
            self.assertEqual([t["function"]["name"] for t in body["tools"]], ["speak"])
            self.assertFalse(body.get("stream"))
            for hidden in ("私人记号", "私设", "claim", "ABCDEFGZ", "witnesses", "团队成员"):
                self.assertNotIn(hidden, encode(body["messages"]))
        self.assertIn("性格B", self.requests[0][1]["messages"][0]["content"])
        event = self.ws.bonds(dict(agent="A", action="save", source="room", kind="event",
                                   body="一起商量了下一次的分工", origin=dict(topic=topic, line=page["items"][1]["id"])),
                              writing=True)
        self.assertEqual(event["witnesses"], ["A", "B"])

    def test_host_hint_is_neither_a_speech_nor_an_owner_question(self):
        hint = "先请乙说明分工。"
        self.start(host="C", members=list("ABCDEF"), question=hint)
        page = self.join()
        self.assertEqual([line["author"] for line in page["items"]], list("CBDEFA"))
        self.assertNotIn(hint, encode(page["items"]))
        self.assertNotIn(hint, encode(page["topics"]))
        first, *others = self.inputs()
        self.assertEqual(first["interview"]["prompt"], hint)
        self.assertEqual((first["history"], first["user_message"]), ([], ""))
        self.assertNotIn(hint, encode(others))

    def test_ordinary_group_cannot_expand_the_audience_of_a_small_group_note(self):
        board = Board(self.ws.db, "A", self.profiles)
        with board.db(True) as c:
            board._put(c, "旧设定", "旧版未绑定的普通自记", "旧记录", 1, "group_self", "agent")
        self.reply = response(calls=[function("speak", dict(text="公开发言", done=True, card_note="只在甲乙小组讨论"))])
        for members in ("AB", "AC", "AB"):
            self.ws.room.change("auto", members=list(members), budget=1)
            self.assertEqual(self.join()["room"]["status"], "ended")
        _, other, allowed = self.inputs()
        self.assertIn("旧版未绑定的普通自记", encode(other))
        self.assertNotIn("只在甲乙小组讨论", encode(other))
        self.assertIn("只在甲乙小组讨论", encode(allowed))
        self.start(guest="A", budget=1)
        self.join()
        self.assertIn("只在甲乙小组讨论", encode(self.inputs()[-1]))
        self.assertNotIn("旧版未绑定的普通自记", encode(self.inputs()[-1]))

    def test_bad_scopes_and_modes_do_not_create_or_replace_a_room(self):
        for change in (dict(members=["A"]), dict(members=list("ABCDEFG")), dict(members=["A", "A"]),
                       dict(members=["A", "X"], host="X", guest="A"),
                       dict(members=["A", "Z"], guest=None), dict(host="C"), dict(host="B"), dict(guest="Z"),
                       dict(mode="round"), dict(mode="blind"), dict(question="文"*241), dict(question=None),
                       dict(source=dict(self.source, body="未经核验的说法")), dict(budget=True), dict(budget=0)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.start(**change)
        self.assertIsNone(self.join()["room"])
        original = self.start(run=False)
        with self.assertRaises(ValueError):
            self.start()
        self.ws.room.change("pause", original)
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(self.join()["room"]["id"], original)
        self.assertFalse(self.requests)

    def test_change_keeps_the_host_transaction_and_does_not_launch_twice(self):
        command = dict(source=self.source, members=["A", "B"], mode="handoff",
                       host=None, guest="B", question="这次怎么分工？")
        room = self.ws.room
        with self.ws.lock, self.ws.conn() as c:
            for fake in (None, True, {"in_transaction": True}, c):
                with self.assertRaises(ValueError):
                    room.change("interview", transaction=fake, interview=command)
            c.execute("BEGIN IMMEDIATE")
            for invalid in (None, {}, dict(command, source_id=1), dict(command, budget=1)):
                with self.assertRaises(ValueError):
                    room.change("interview", transaction=c, interview=invalid)
            with self.assertRaises(ValueError):
                room.change("auto", transaction=c, interview=command)
            with self.assertRaises(ValueError):
                room.change("interview", transaction=c, interview=command, text="额外的插话")
            result = room.change("interview", transaction=c, interview=command)
            self.assertTrue(c.in_transaction)
            self.assertIsNone(room.worker)
            with self.ws.conn() as observer:
                self.assertIsNone(room.latest(observer))
            c.rollback()
        room.after_interview(result["topic"])
        self.assertIsNone(self.join()["room"])
        self.assertFalse(self.requests)
        with self.ws.lock, self.ws.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            result = room.change("interview", transaction=c, interview=command)
            with self.assertRaises(ValueError):
                room.change("interview", transaction=c, interview=command)
            self.assertIsNone(room.worker)
        room.after_interview(result["topic"])
        room.after_interview(result["topic"])
        page = self.join()
        self.assertEqual(result, {"topic": page["room"]["id"]})
        self.assertEqual(len(page["topics"]), 1)
        self.assertEqual([line["author"] for line in page["items"]], ["我", "B", "A"])
        self.assertEqual(len(self.requests), 2)

    def test_rollback_and_restart_never_start_a_model(self):
        with self.ws.lock, self.ws.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            topic = self.ws.room.start_interview(c, source=self.source, members=list("AB"),
                                                 mode="handoff", host="A", guest="B", question="")
            self.assertTrue(c.in_transaction)
            self.assertIsNone(self.ws.room.worker)
            c.rollback()
        self.ws.room.after_interview(topic)
        self.assertIsNone(self.join()["room"])
        topic = self.start(run=False)
        self.restart()
        self.ws.room.after_interview(topic)
        self.assertEqual(self.join()["room"]["status"], "paused")
        self.assertFalse(self.requests)
        self.ws.room.change("resume", topic)
        self.assertEqual(self.join()["room"]["status"], "ended")
        self.assertEqual(len(self.requests), 2)

    def test_withdrawal_during_a_rating_stops_the_batch_without_recording_an_exit(self):
        other = self.workspace()

        def withdraw(_):
            self.withdraw(other, None)
            return response(calls=[function("rate_interest", dict(motivation=2, leave=True))])
        self.reply = withdraw
        topic = self.start(mode="free", members=list("ABC"))
        page = self.join()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(page["room"]["active_members"], list("ABC"))
        self.assertEqual(page["room"]["status"], "paused")
        self.assertEqual(page["room"]["interview"], {"unavailable": True})
        self.assertNotIn(self.summary, encode(page))
        with self.assertRaises(ValueError):
            self.ws.room.change("resume", topic)
        with self.assertRaises(ValueError):
            self.ws.room.change("send", topic, "@A 再问一句")
        self.ws.room.change("stop", topic)
        self.assertEqual(len(self.join()["items"]), 1)
        with self.ws.conn() as c:
            discussion.validate(c)

    def hold_request(self, mode, change, *, connecting=False, sent=0):
        other = self.workspace()
        built, release = Event(), Event()
        target, method = (HTTPConnection, "connect") if connecting else (discussion, "model_for")
        prepare = getattr(target, method)

        def hold(arg):
            result = prepare(arg)
            if len(self.requests) == sent:
                built.set()
                release.wait(8)
            return result

        with patch.object(target, method, hold):
            topic = self.start(mode=mode, members=list("ABC"), budget=1)
            try:
                self.assertTrue(built.wait(4))
                self.assertEqual(len(self.requests), sent)
                change(other, topic)
            finally:
                release.set()
            page = self.join()
        self.assertEqual(len(self.requests), sent)
        self.assertEqual((page["room"]["status"], page["room"]["count"]), ("paused", 0))
        self.assertEqual([line["author"] for line in page["items"]], ["我"])
        self.assertFalse(self.ws.live.current)
        return page

    def withdraw(self, ws, topic):
        with ws.lock, ws.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            bonds.forget(c, self.source["ref"]["memory_id"], 1)

    def replace_model(self, ws, topic):
        with ws.lock:
            profiles = ws.config()
            profiles["A"]["model"] = "replacement-model"
            ws._store(profiles)

    def test_other_workspace_can_pause_before_the_speech_request(self):
        page = self.hold_request("handoff", lambda ws, t: ws.room.change("pause", t))
        self.assertEqual(page["room"]["reason"], "已暂停")

    def test_other_workspace_can_pause_before_the_rating_request(self):
        self.hold_request("free", lambda ws, t: ws.room.change("pause", t))

    def test_withdrawal_after_speech_assembly_prevents_the_http_request(self):
        page = self.hold_request("handoff", self.withdraw)
        self.assertNotIn(self.summary, encode(page))

    def test_withdrawal_after_rating_assembly_prevents_the_http_request(self):
        page = self.hold_request("free", self.withdraw)
        self.assertNotIn(self.summary, encode(page))

    def test_pause_during_speech_connection_prevents_post(self):
        page = self.hold_request("handoff", lambda ws, t: ws.room.change("pause", t), connecting=True)
        self.assertEqual(page["room"]["reason"], "已暂停")

    def test_pause_during_rating_connection_prevents_post(self):
        self.hold_request("free", lambda ws, t: ws.room.change("pause", t), connecting=True)

    def test_withdrawal_during_speech_connection_prevents_post(self):
        page = self.hold_request("handoff", self.withdraw, connecting=True)
        self.assertNotIn(self.summary, encode(page))

    def test_withdrawal_during_rating_connection_prevents_post(self):
        page = self.hold_request("free", self.withdraw, connecting=True)
        self.assertNotIn(self.summary, encode(page))

    def test_changed_peer_model_during_speech_connection_prevents_post(self):
        self.hold_request("handoff", self.replace_model, connecting=True)

    def test_changed_speaker_model_during_rating_connection_prevents_post(self):
        self.hold_request("free", self.replace_model, connecting=True)

    def test_retracting_first_card_during_second_connection_stops_the_batch(self):
        self.ws.memory(dict(action="save", agent="A", key="公开", body="原公开卡片", scope="shared"))
        self.reply = response(calls=[function("rate_interest", dict(motivation=1, leave=True))])

        def retract(ws, topic):
            ws.memory(dict(action="delete", agent="A", key="公开", rev=1))

        page = self.hold_request("free", retract, connecting=True, sent=1)
        self.assertEqual([m["speaker"] for m in self.inputs()], ["A"])
        self.assertIn("原公开卡片", encode(self.inputs()[0]))
        self.assertEqual(page["room"]["active_members"], list("ABC"))

    def test_replaced_audience_cannot_receive_an_already_assembled_question(self):
        def replace(ws, topic):
            with ws.lock, ws.conn() as c:
                c.execute("UPDATE discussion_rosters SET members=? WHERE topic=?", (encode(list("ABD")), topic))
        self.hold_request("handoff", replace)

    def test_retracted_card_cannot_leave_with_a_prepared_speech_request(self):
        self.ws.memory(dict(action="save", agent="B", key="公开", body="原公开卡片", scope="shared"))

        def retract(ws, topic):
            ws.memory(dict(action="delete", agent="B", key="公开", rev=1))

        self.hold_request("handoff", retract)

    def test_card_used_by_the_first_rating_is_rechecked_before_the_second(self):
        other = self.workspace()
        self.ws.memory(dict(action="save", agent="A", key="公开", body="原公开卡片", scope="shared"))

        def retract(body):
            if len(self.requests) == 1:
                other.memory(dict(action="delete", agent="A", key="公开", rev=1))
            return response(calls=[function("rate_interest", dict(motivation=1, leave=True))])

        self.reply = retract
        self.start(mode="free", members=list("ABC"))
        page = self.join()
        self.assertEqual([m["speaker"] for m in self.inputs()], ["A"])
        self.assertIn("原公开卡片", encode(self.inputs()[0]))
        self.assertEqual(page["room"]["status"], "paused")
        self.assertEqual(page["room"]["active_members"], list("ABC"))

    def test_first_rating_cannot_be_reused_after_changing_its_model(self):
        other = self.workspace()
        received, release = Event(), Event()

        def hold(body):
            received.set()
            release.wait(8)
            return response(calls=[function("rate_interest", dict(motivation=1, leave=True))])

        self.reply = hold
        topic = self.start(mode="free", members=list("ABC"))
        try:
            self.assertTrue(received.wait(4))
            self.replace_model(other, topic)
        finally:
            release.set()
        page = self.join()
        self.assertEqual([m["speaker"] for m in self.inputs()], ["A"])
        self.assertEqual(page["room"]["status"], "paused")
        self.assertEqual(page["room"]["active_members"], list("ABC"))

        def rate(body):
            reply = response(calls=[function("rate_interest", dict(motivation=1))])
            reply["model"] = body["model"]
            return reply

        self.reply = rate
        other.room.change("resume", topic)
        worker = other.room.worker
        if worker:
            worker.join(6)
            self.assertFalse(worker.is_alive())
        self.assertEqual([m["speaker"] for m in self.inputs()], ["A", "A", "B", "C"])
        self.assertEqual(self.requests[1][1]["model"], "replacement-model")
        self.assertEqual(self.join()["room"]["status"], "ended")

    def test_revoked_source_after_dispatch_cannot_commit_speech_or_note(self):
        def hold(_):
            self.started.set()
            self.release.wait(5)
            return response(calls=[function("speak", dict(text="迟到的内容", done=True, card_note="迟到的自记"))])
        self.reply = hold
        self.start(host="A", question="未发出的采访提示")
        self.assertTrue(self.started.wait(3))
        with self.ws.lock, self.ws.conn() as c:
            bonds.forget(c, self.source["ref"]["memory_id"], 1)
        state = self.join()
        self.assertEqual((state["room"]["status"], state["room"]["count"], state["items"]), ("paused", 0, []))
        for forbidden in ("迟到", "未发出的采访提示", self.summary):
            self.assertNotIn(forbidden, encode(state))
        self.assertFalse(self.ws.live.current)
        with self.ws.conn() as c:
            for table in ("notes", "card_events", "card_reviews"):
                self.assertFalse(c.execute(f"SELECT 1 FROM {table}").fetchone())

    def test_card_change_rejects_a_pending_answer_and_resume_uses_the_new_card(self):
        def hold(_):
            self.started.set()
            self.release.wait(5)
            return response(calls=[function("speak", dict(text="旧回复", done=True))])
        self.reply = hold
        topic = self.start(budget=1)
        self.assertTrue(self.started.wait(3))
        self.team["B"]["personality"] = "新卡特征"
        self.profiles.write_text(encode(self.team), "utf8")
        page = self.join()
        self.assertEqual((page["room"]["status"], len(page["items"])), ("paused", 1))
        self.reply = response(calls=[function("speak", dict(text="重新回答", done=True))])
        self.ws.room.change("resume", topic)
        self.assertEqual(self.join()["items"][-1]["body"], "重新回答")
        self.assertEqual(len(self.requests), 2)
        self.assertIn("新卡特征", encode(self.requests[1]))
        self.assertNotIn("旧回复", encode(self.requests[1]))

    def test_external_interjection_has_one_http_request_and_only_its_owner_can_publish(self):
        other = self.workspace()
        old_started, new_started, finish_old, finish_new = (Event() for _ in range(4))

        def hold(body):
            prompt = json.loads(body["messages"][1]["content"])["user_message"]
            if prompt == "原问题":
                old_started.set()
                finish_old.wait(10)
                text = "旧回复"
            elif not new_started.is_set():
                new_started.set()
                finish_new.wait(10)
                text = "新窗口回复"
            else:
                text = "重复请求抢先写入"
            return response(calls=[function("speak", dict(text=text, done=True))])

        self.reply = hold
        try:
            topic = self.start(question="原问题", budget=1)
            self.assertTrue(old_started.wait(4))
            old_worker = self.ws.room.worker
            other.room.change("send", topic, "@A 新问题")
            self.assertTrue(new_started.wait(4))
            finish_old.set()
            old_worker.join(5)
            self.assertFalse(old_worker.is_alive())
            self.assertEqual([m["user_message"] for m in self.inputs()], ["原问题", "@A 新问题"])
            self.assertEqual(self.join()["room"]["count"], 0)
        finally:
            finish_old.set()
            finish_new.set()
            worker = other.room.worker
            if worker:
                worker.join(6)
                self.assertFalse(worker.is_alive())
        self.assertEqual([m["body"] for m in self.join()["items"]], ["原问题", "@A 新问题", "新窗口回复"])
        self.assertEqual(len(self.requests), 2)

    def test_late_open_callback_cannot_adopt_another_workspaces_new_turn(self):
        other = self.workspace()
        topic = self.start(question="旧问题", budget=1, run=False)
        self.reply = None
        try:
            other.room.change("send", topic, "@A 由新窗口发起")
            self.assertTrue(self.started.wait(4))
            self.ws.room.after_interview(topic)
            self.assertIsNone(self.ws.room.worker)
        finally:
            self.release.set()
            worker = other.room.worker
            if worker:
                worker.join(6)
                self.assertFalse(worker.is_alive())
        self.assertEqual(len(self.requests), 1)

    def test_pause_interjection_and_late_start_do_not_resurrect_the_first_prompt(self):
        self.reply = None
        topic = self.start(host="A", budget=1, question="准备一条开场问题")
        self.assertTrue(self.started.wait(3))
        self.ws.room.change("pause", topic)
        self.ws.room.change("send", topic, "@B 换个问题")
        self.ws.room.after_interview(topic)
        self.assertEqual(self.join()["room"]["status"], "paused")
        self.assertEqual(len(self.requests), 1)
        self.reply = response(calls=[function("speak", dict(text="新回答", done=True))])
        self.ws.room.change("resume", topic)
        self.assertEqual([m["author"] for m in self.join()["items"]], ["我", "B"])
        self.assertNotIn("准备一条开场问题", encode(self.inputs()[1]))
        self.assertEqual(self.inputs()[1]["user_message"], "@B 换个问题")

    def test_free_exit_reinvite_and_interview_notes_follow_original_presence(self):
        def answer(body):
            data = json.loads(body["messages"][1]["content"])
            if body["tools"][0]["function"]["name"] == "rate_interest":
                leave = data["speaker"] == "C" and not data["user_message"]
                return response(calls=[function("rate_interest", dict(motivation=5, leave=leave))])
            return response(calls=[function("speak", dict(text="讨论校光", done=True, card_note="留给当时在场的人"))])
        self.reply = answer
        topic = self.start(mode="free", members=list("ABC"), guest=None, question="", budget=1)
        page = self.join()
        self.assertEqual(page["room"]["active_members"], ["A", "B"])
        self.assertEqual(page["items"][0]["witnesses"], ["A", "B"])
        self.assertEqual(page["items"][0]["author"], "A")
        self.assertEqual(len(self.requests), 4)
        self.assertNotIn("motivation", encode(page))
        self.ws.room.change("send", topic, "@C 回来吧", budget=1)
        page = self.join()
        self.assertEqual(page["items"][-1]["author"], "C")
        self.assertEqual(page["items"][-1]["witnesses"], list("ABC"))
        for payload in self.inputs()[4:]:
            self.assertNotIn("留给当时在场的人", encode(payload))
            self.assertNotIn("讨论校光", encode(payload))
        self.ws.room.change("auto", members=list("AC"), budget=1)
        self.join()
        self.assertNotIn("留给当时在场的人", encode(self.inputs()[-1]))
        self.ws.room.change("auto", members=list("AB"), budget=1)
        self.join()
        self.assertIn("留给当时在场的人", encode(self.inputs()[-1]))

    def test_binding_damage_cannot_downgrade_an_interview_to_an_ordinary_room(self):
        topic = self.start(run=False)
        self.ws.room.change("pause", topic)
        with self.ws.conn() as c:
            discussion.initialize(c)
            discussion.validate(c)
            for sql in ("UPDATE discussion_interviews SET host='C'",
                        "UPDATE discussion_interviews SET question_line=200",
                        "UPDATE discussion_interviews SET rev=2",
                        "UPDATE discussions SET interview=0"):
                with self.subTest(sql=sql):
                    c.execute(sql)
                    with self.assertRaises(ValueError):
                        discussion.validate(c)
                    c.rollback()
            c.execute("DELETE FROM discussion_interviews")
        with self.assertRaises(ValueError):
            self.ws.room.change("resume", topic)
        self.assertTrue(self.join()["room"]["invalid_roster"])
        self.ws.room.change("stop", topic)
        self.assertFalse(self.requests)

    def test_binding_failure_rolls_back_the_entire_topic_and_its_first_question(self):
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER skip_link BEFORE INSERT ON discussion_interviews
                         BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.start()
        self.assertIsNone(self.join()["room"])
        with self.ws.conn() as c:
            self.assertFalse(c.execute("SELECT 1 FROM discussion_lines").fetchone())
        self.assertFalse(self.requests)

    def test_interview_does_not_relay_another_members_impression_or_commit_a_literal_copy(self):
        self.ws.room.change("auto", members=list("AB"), budget=1)
        first = self.join()["items"][0]
        private = "我对甲的私人印象"
        with self.ws.conn() as c:
            bonds.save(c, source="room", origin=dict(topic=first["topic"], line=first["id"]),
                       kind="impression", owner="B", peer="A", witnesses=["A", "B"], body=private)
        self.reply = response(calls=[function("speak", dict(text=private, done=True))])
        topic = self.start()
        page = self.join()
        self.assertEqual(page["room"]["status"], "paused")
        self.assertIn(private, encode(self.inputs()[-1]))
        self.assertNotIn(private, encode(page))
        self.reply = response(calls=[function("speak", dict(text="回答", done=True))])
        self.ws.room.change("resume", topic)
        self.assertEqual(self.join()["room"]["status"], "ended")
        self.assertEqual(self.inputs()[-1]["speaker"], "A")
        self.assertNotIn(private, encode(self.inputs()[-1]))

    def test_silent_interview_never_fabricates_a_first_message(self):
        self.reply = response(calls=[function("speak", dict(text="", done=True, card_note="未发出"))])
        self.start(guest=None, question="")
        page = self.join()
        self.assertEqual((page["room"]["count"], page["items"]), (2, []))
        self.assertIsNone(page["room"]["interview"]["question_line"])
        self.assertEqual(len(self.requests), 2)
        with self.ws.conn() as c:
            self.assertFalse(c.execute("SELECT 1 FROM notes").fetchone())
