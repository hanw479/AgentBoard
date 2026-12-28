"""Isolated tests for card changes and the local portrait API."""
import base64
import json
import struct
import unittest
import zlib
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

import growth
import portraits
from server import Workspace
from board import Board,encode


class GrowthTests(unittest.TestCase):
    def setUp(self):
        d=TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p=Path(d.name)/"profiles.json"
        p.write_text(encode({k:dict(name=k,task_tools=[]) for k in ("Alpha","Beta")}),encoding="utf-8")
        self.w=Workspace(p.with_suffix(".db"),p)
        self.a="Beta"
        self.b=Board(self.w.db,self.a,p)

    def state(self):
        return self.w.state(self.a,0,"card")

    def put(self,line,text,field="memory",targets=None,editable=None):
        with self.b.db(True) as c:
            if editable is None:
                editable={n["key"]:n["rev"] for n in self.b.card_context(c,True)}
            growth.apply(self.b,c,dict(id=4,card_note=text,card_field=field,
                         targets=targets or [],editable=editable),line)

    def test_trait_evolution(self):
        self.put(1,"先举例","style")
        self.put(2,"先举例","style")
        self.put(3,"先举例，再谈局限","style")
        for i in range(4,9):
            self.put(i,"经验"+str(i))
        s=self.state()
        entries=s["events"]["items"]
        self.assertEqual(len(entries),7)
        self.assertEqual(entries[-2]["previous"][0]["body"],"先举例")
        for p in s["prompts"].values():
            self.assertEqual(sum(n["scope"]=="trait" for n in p["memory"]),1)
            self.assertEqual(len(p["memory"]),4)
            self.assertNotIn("先举例",p["system"])
        self.assertFalse(self.w.state("Alpha",0,"card")["events"]["items"])

    def test_consolidate_and_edit(self):
        self.put(1,"一")
        self.put(2,"二")
        self.put(3,"合并",targets=["群聊心得 #1","群聊心得 #2"])
        self.put(4,"再修订",targets=["群聊心得 #1"])
        s=self.state()
        self.assertEqual(len(s["items"]),1)
        self.assertEqual(s["items"][0]["rev"],3)
        self.assertEqual(s["items"][0]["body"],"再修订")
        event=s["events"]["items"][1]
        self.assertEqual(event["action"],"合并")
        self.assertEqual([n["body"] for n in event["previous"]],["一","二"])
        self.assertFalse(self.b.recall("二"))

    def test_human_edit_wins(self):
        self.put(1,"自记","personality")
        key=self.state()["items"][0]["key"]
        self.w.memory(dict(action="save",agent=self.a,key=key,rev=1,body="人工设定"))
        self.put(2,"过期生成","personality",editable={key:1})
        self.put(3,"不能覆盖","personality")
        self.put(4,"不能修改",targets=[key],editable={key:2})
        self.assertEqual(self.state()["items"][0]["body"],"人工设定")
        self.assertEqual(len(self.state()["events"]["items"]),1)

    def test_malformed_reflections_rejected(self):
        for i,(text,k,t) in enumerate([("a"*241,"style",[]),("test","id",[]),("test","memory",["不存在"]),
                                        ("test","style",["其他"]),("test","style",[{}]),([],[],[]) ]):
            self.put(i,text,k,t)
        self.assertFalse(self.state()["items"])

    def test_private_events_do_not_leak(self):
        self.b.write_card("测试","仅本人可见","私聊")
        self.b.write_card("测试","新内容","私聊",1)
        self.put(1,"公开经验")
        with self.w.conn() as c:
            self.assertNotIn("仅本人可见",encode(growth.history(c,topic=4)))
        self.assertNotIn("仅本人可见",encode(self.state()["prompts"]["group"]))
        self.assertEqual(self.state()["events"]["items"][1]["previous"][0]["body"],"仅本人可见")
        self.b.forget("测试",2)
        self.assertNotIn("仅本人可见",encode(self.state()))

    def test_review_cadence_and_visibility(self):
        for i in range(14):
            self.put(100+i,"经验"+str(i))
        with self.w.conn() as c:
            self.assertEqual(len(growth.review(c,self.a,0)),8)
            self.assertEqual(len(growth.review(c,self.a,1)),3)
        calls=[]
        def model(board):
            def decide(messages,tools):
                payload=json.loads(messages[1]["content"])
                calls.append(payload)
                return dict(name="speak",arguments=dict(text="公开正文",done=False,card_note="个人经验",
                            card_field="preference",targets=[]))
            return decide
        with patch("discussion.model_for",model):
            self.w.room.change("auto",rounds=3)
            th=self.w.room.worker
            if th:th.join(5)
        self.assertEqual([i for i,r in enumerate(calls) if "review_notes" in r],[4,5])
        self.assertEqual(len(calls[5]["review_notes"]),8)
        self.assertNotIn("个人经验",encode(calls[1]))
        self.assertIn("个人经验",encode(calls[2]["role_card"]))
        room=self.w.state(self.a,0,"room")
        self.assertTrue(room["event_id"])
        self.assertNotIn("个人经验",encode(room))

    def test_avatar_validation_and_restore(self):
        def chunk(tag,data):
            return struct.pack(">I",len(data))+tag+data+struct.pack(">I",zlib.crc32(tag+data))
        raw=(portraits.PNG+chunk(b'IHDR',struct.pack(">IIBBBBB",256,256,8,6,0,0,0))+
             chunk(b'IDAT',zlib.compress(bytes(1025*256)))+chunk(b'IEND',b''))
        for data in (raw[:-1],raw+b"invalid",b'<svg/>'):
            self.assertRaises(ValueError,self.w.avatar,self.a,base64.b64encode(data).decode())
        self.w.avatar(self.a,base64.b64encode(raw).decode())
        settings=self.state()["agents"]
        self.assertTrue(settings[self.a]["avatar"])
        self.assertNotIn("avatar",settings["Alpha"])
        self.assertNotIn("avatar",encode(self.state()["prompts"]))
        self.w.avatar(self.a,None)
        self.assertNotIn("avatar",self.state()["agents"][self.a])

