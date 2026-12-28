"""Character cards use ephemeral configuration and never call a live provider."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from board import Board, encode
import room_turns
from runtime import run_turn, tool_schemas
from server import Workspace
from streaming import visible


class CardTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Path(tmp.name) / "profiles.json"
        self.a = "Alpha"
        self.p.write_text(encode({k:dict(name=k, model="test", task_tools=["claim"])
                                  for k in (self.a,"Beta")}),encoding="utf-8")
        self.w = Workspace(self.p.with_suffix(".db"),self.p)
        self.b = Board(self.w.db,self.a,self.p)

    def state(self, agent=None):
        return self.w.state(agent or self.a,0,"card")

    def save(self, key="常驻", **args):
        return self.w.memory(dict({"agent":self.a, "key":key, "body":"例子", "action":"save"}, **args))

    def test_locked_identity_and_settings(self):
        base=self.state()["card"]
        values=dict(base, personality="谨慎", style="说短句", instructions="有疑问就问")
        with self.assertRaises(ValueError):
            self.w.save_card(self.a,dict(values, task_tools=["resolve"]),base)
        self.w.save_card(self.a,values,base)
        with self.assertRaises(ValueError):
            self.w.save_card(self.a,base,base)
        self.w.save(self.a,dict(model="test",steps=4,timeout=60,task_tools=["claim"]))
        state=self.state()
        self.assertEqual(state["card"],values)
        for p in state["prompts"].values():
            for value in ("谨慎","说短句","有疑问就问"):
                self.assertIn(value,p["system"])
        self.assertNotIn("谨慎",encode(self.state("Beta")))

    def test_rename_preserves_history_and_routing(self):
        base=self.state()["card"]
        with self.w.conn() as c:
            c.execute("INSERT INTO discussions(title,status,speaker,budget,count) VALUES('测试','paused','Beta',2,1)")
            room_turns.save(c, 1, [self.a, "Beta"], "round")
            c.execute("INSERT INTO discussion_lines(topic,author,body) VALUES(1,?,'历史发言')",(self.a,))
        self.w.save_card(self.a,dict(base,name="角色 A"),base)
        for view in ("room","chat","card","board","tasks"):
            self.assertEqual(self.w.state(self.a,0,view)["agents"][self.a]["name"],"角色 A")
        self.w.room.change("send",1,text="@角色 A 请继续")
        room=self.w.state(self.a,0,"room")
        self.assertEqual(room["room"]["members"], [self.a, "Beta"])
        self.assertEqual(room["room"]["speaker"],self.a)
        self.assertEqual(room["items"][0]["author"],self.a)
        self.assertEqual(room["items"][0]["body"],"历史发言")

    def test_owner_control_and_revision(self):
        self.save()
        self.assertRaises(ValueError,self.b.forget,"常驻",1)
        for fn in (self.b.remember,self.b.write_card):
            self.assertRaises(ValueError,fn,"常驻","覆盖","无",1)
        self.save(rev=1,scope="shared")
        self.assertRaises(ValueError,self.save,rev=1)
        self.save(rev=2,action="delete")
        self.assertFalse(self.state()["items"])
        self.assertEqual(self.save()["rev"],4)
        self.assertRaises(ValueError,self.save,rev=2,action="delete")

    def test_scopes_and_recall(self):
        self.b.remember("按需","关键词","旧记录")
        self.save("固定")
        self.save("公开",scope="shared")
        self.b.write_card("个人","新增偏好","本人")
        prompts=self.state()["prompts"]
        self.assertEqual([m["key"] for m in prompts["group"]["memory"]],["公开"])
        snap=self.b.snapshot("关键词")
        self.assertEqual(snap["role_card"],prompts["private"]["memory"])
        self.assertEqual([m["key"] for m in snap["notes"]],["按需"])
        self.assertEqual({m["key"] for m in snap["role_card"]},{"公开","固定","个人"})
        self.assertFalse(self.state("Beta")["items"])

    def test_tool_persistence_and_separation(self):
        calls=[]
        def decide(messages,tools):
            calls.append(messages)
            self.assertIn("write_card",{t["name"] for t in tools})
            if len(calls)==1:
                return dict(name="write_card",arguments=dict(key="风格",body="自记测试",source="私聊"))
            self.assertIn("自记测试",messages[1]["content"])
            self.assertNotIn("自记测试",messages[0]["content"])
            return dict(name="finish",arguments=dict(answer="好",progress="好",next_step="无"))
        run_turn(self.b,"测试",decide,2)
        self.assertFalse(any(t["name"].startswith("_") for t in tool_schemas(self.b)))
        fresh=Board(self.w.db,self.a,self.p)
        self.assertEqual(fresh.snapshot("无关")["role_card"][0]["key"],"风格")

    def test_memory_limits(self):
        for i in range(12):
            self.save(str(i))
            self.b.write_card("自记"+str(i),"记录","本轮")
        self.assertRaises(ValueError,self.save,"额外")
        self.save("0",rev=1,scope="recall")
        self.save("额外")
        notes=self.b.snapshot("任意")["role_card"]
        self.assertEqual([n["key"] for n in notes if n["scope"]=="self"],["自记11","自记10","自记9"])

    def group(self,pause=False):
        started, release = Event(), Event()
        self.save("私密设定")
        def decision(messages,tools):
            self.group_input=messages
            started.set()
            release.wait(3)
            return dict(name="speak",arguments=dict(text="公开正文",done=False,card_note="我的心得"))
        with patch("discussion.model_for",return_value=decision):
            n=self.w.room.change("send",text="开始",budget=1)["topic"]
            worker=self.w.room.worker
            self.assertTrue(started.wait(3))
            if pause:
                self.w.room.change("pause",n)
            release.set()
            worker.join(4)
            self.assertFalse(worker.is_alive())
        self.assertNotIn("私密设定",encode(self.group_input))

    def test_group_note_private_to_speaker(self):
        self.group()
        mem=self.state()["prompts"]["group"]["memory"]
        self.assertEqual(mem[0]["body"],"我的心得")
        self.assertNotIn("我的心得",encode(self.w.state(self.a,0,"room")))
        self.assertFalse(self.state("Beta")["items"])
        self.assertEqual(visible('{"text":"公开正文","done":false,"card_note":"我的心得"}',True),"公开正文")

    def test_interrupted_response_leaves_no_memory(self):
        self.group(True)
        self.assertNotIn("我的心得",encode(self.state()))

