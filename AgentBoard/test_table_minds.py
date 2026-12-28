"""Offline privacy and recovery tests for seat-local Werewolf memory."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from werewolf import Table


def seats():
    return [dict(agent=f"member-{i}", name=f"玩家{i}") for i in range(1,10)]


def deal(rows=None):
    with patch("werewolf.RNG.shuffle",lambda deck:None):
        return Table(rows or seats())


def read(target,suspicion=50,judgment="待观察"):
    return dict(target=target,suspicion=suspicion,judgment=judgment)


def encode(data):
    return json.dumps(data,ensure_ascii=False)


class TableMindsTests(unittest.TestCase):
    def test_seats_are_isolated_even_on_same_wolf_team(self):
        rows=seats()
        t=deal(rows)
        self.assertEqual(set(t.minds),{str(i) for i in range(1,10)})
        self.assertNotIn("my_mind",t.view())
        self.assertNotIn("minds",t.view())
        self.assertNotIn("instance", t.view()["players"][0])
        self.assertNotIn("persona", encode(t.players))
        self.assertNotIn("lessons", encode(t.players))
        rows[0]["name"]="外部修改"
        first=t.prompt()
        self.assertEqual(first["players"][0]["name"], "玩家1")
        self.assertEqual(first["mind"],dict(reads=[],note="",day=0,period=""))
        first["mind"]["reads"].append(read(4))
        self.assertEqual(t.minds["1"]["reads"],[])
        t.act(1,"say","狼队交流",reads=[read(4,80,"独立判断")],note="本席备忘")
        second=t.prompt()
        self.assertIn("狼队交流",encode(second))
        self.assertEqual(second["mind"],t.minds["2"])
        self.assertEqual(second["mind"]["reads"],[])
        self.assertNotIn("member-1", encode(second))
        self.assertEqual(t.view()["players"][0]["agent"], "member-1")
        for private in ("独立判断","本席备忘"):
            for payload in (t.log,t.view(),second):
                self.assertNotIn(private,encode(payload))
        god=t.view(True)
        self.assertEqual(god["minds"],t.minds)
        god["minds"]["1"]["reads"].clear()
        self.assertEqual(t.minds["1"]["reads"],[read(4,80,"独立判断")])

    def test_humans_see_only_their_own_notes_including_after_game(self):
        rows=seats()
        rows[0]=dict(agent=None,name="秋水")
        rows[1]=dict(agent=None,name="访客甲",peer="peer-a")
        rows[2]=dict(agent=None,name="访客乙",peer="peer-b")
        t=deal(rows)
        self.assertEqual(t.view()["my_mind"],dict(reads=[],note="",day=0,period=""))
        self.assertRaises(ValueError,t.view,True,"unassigned")
        self.assertEqual(t.view(True,"peer-a")["players"][0]["name"],"秋水")
        self.assertEqual(t.prompt()["players"][0]["name"],"秋水")
        t.act(1,"skip",note="房主记录",reads=[read(5,10)])
        t.act(2,"skip",note="甲的记录",reads=[read(6,90)])
        t.act(3,"skip",note="乙的记录")
        self.assertIn("秋水",t.prompt()["action"]["options"]["1"])
        for final in (False,True):
            if final:
                t.finish("测试结束")
            host=t.view()
            a,b=t.view(True,"peer-a"),t.view(True,"peer-b")
            self.assertEqual(host["my_mind"]["note"],"房主记录")
            self.assertEqual(a["my_mind"],dict(reads=[read(6,90)],note="甲的记录",day=1,period="夜晚"))
            self.assertEqual(b["my_mind"]["note"],"乙的记录")
            for view in (host,a,b):
                self.assertNotIn("minds",view)
                for private in ("房主记录","甲的记录","乙的记录"):
                    if private!=view["my_mind"]["note"]:
                        self.assertNotIn(private,encode(view))
            self.assertNotIn("peer-a",encode(a))
            self.assertEqual(t.view(True)["minds"]["2"]["note"],"甲的记录")
            self.assertNotIn("甲的记录",encode(t.prompt()))
        a["my_mind"]["reads"].clear()
        self.assertEqual(t.minds["2"]["reads"],[read(6,90)])

    def test_incremental_updates_are_atomic_and_use_time_of_move(self):
        t=deal()
        before=deepcopy(t.minds)
        for seat,choice in ((1,"invalid"),(1,"say"),(2,"skip")):
            with self.assertRaises(ValueError):
                t.act(seat,choice,reads=[read(5)],note="无效")
        with self.assertRaises(ValueError):
            t.act(1,"say","无效\ud800",note="无效")
        self.assertEqual(t.queue[0],["plan",1])
        self.assertEqual(t.minds,before)
        with self.assertRaises(TypeError):
            t.act(1,"skip",lesson="过早结算")
        self.assertEqual(t.minds,before)
        t.act(1,"skip",reads=[read(6,0),read(5,100)],note="保留")
        t.act(2,"skip")
        t.act(3,"skip")
        self.assertEqual(t.prompt()["mind"]["reads"],[read(5,100),read(6,0)])
        t.act(1,"0",reads=[read(6,20),read(6,30)])
        self.assertEqual(t.minds["1"]["reads"],[read(5,100),read(6,30)])
        self.assertEqual(t.minds["1"]["note"],"保留")
        self.assertNotIn("lesson", t.minds["1"])
        t.act(2,"0")
        t.act(3,"0")
        t.act(8,"pass")
        t.act(7,"1",note="等待查验")
        self.assertEqual(t.period,"白天")
        self.assertEqual(t.minds["7"]["period"],"夜晚")
        self.assertEqual(t.minds["7"]["day"],1)

    def test_optional_invalid_data_cannot_break_a_valid_move(self):
        legacy=deepcopy(vars(deal()))
        for key in ("snapshot_version", "social", "game_type", "minds"):
            legacy.pop(key)
        legacy["players"][0].update(persona=dict(personality=7,style="风"*600,extra="无关字段"),
                                    lessons=["过早"]+["课"*200]*8)
        legacy["players"][1].update(persona="错误类型",lessons=[1,None,"",{}])
        t=Table.load(legacy)
        self.assertEqual(t.minds["1"]["persona"],dict(personality="",style="风"*500))
        self.assertEqual(t.minds["1"]["lessons"],["课"*160]*8)
        self.assertEqual(t.minds["2"]["lessons"],[])
        invalid=[None,1,[],{},read(0),read(10),read(1),read("2"),read(2.5),read(True),
                 read(2,False),read(2,"8"),read(2,101),read(2,-1),read(2,50.1),read(3,50,[])]
        t.act(1,"skip",reads=invalid+[read(4,30,"评"*90)],note=" \x00备\n忘\ud800\u202e  ")
        self.assertEqual(t.minds["1"]["reads"],[read(4,30,"评"*60)])
        self.assertEqual(t.minds["1"]["note"],"备 忘")
        t.act(2,"skip",reads=read(1),note=[])
        self.assertEqual(t.minds["2"]["reads"],[])
        self.assertEqual(t.minds["2"]["day"],0)
        t.act(3,"skip",reads="无效",note="记"*180)
        self.assertEqual(t.minds["3"]["note"],"记"*120)
        encode(vars(t)).encode("utf-8")

    def test_award_never_overwrites_in_game_reads(self):
        t=deal()
        t.act(1,"skip",reads=[read(4,60)],note="原判断")
        t.finish("测试结束")
        before=deepcopy(t.minds["1"])
        with self.assertRaises(ValueError):
            t.act(1,"2",second="0")
        self.assertEqual(before,t.minds["1"])
        t.act(1,"2",second="3",reads=[read(4,0)],note="身份揭晓后")
        self.assertEqual(t.minds["1"],before)
        self.assertNotIn("原判断",encode(t.prompt()))
        self.assertNotIn("身份揭晓后",encode(t.prompt()))
        for i in range(2,10):
            t.act(i,"1",second="2")
        self.assertEqual(t.status,"ended")
        self.assertNotIn("身份揭晓后",encode(t.view()))
        self.assertNotIn("原判断",encode(t.view()))
        self.assertEqual(t.view(True)["minds"]["1"]["note"],"原判断")
        self.assertNotIn("lesson", t.minds["9"])

    def test_last_words_are_final_even_when_the_seat_votes_for_awards(self):
        t=deal()
        for i in (1,2,3):
            t.act(i,"skip")
        for i in (1,2,3):
            t.act(i,"4")
        t.act(8,"pass")
        t.act(7,"1")
        t.act(4,"skip",note="遗言时判断",reads=[read(1,85)])
        self.assertNotIn(4,t.live())
        with self.assertRaises(ValueError):
            t.act(4,"skip",note="出局后")
        t.finish("测试结束")
        for i in (1,2,3):
            t.act(i,"2",second="3")
        self.assertEqual(t.prompt()["mind"]["note"],"遗言时判断")
        t.act(4,"2",second="3",note="评选时",reads=[read(1,100)])
        self.assertEqual(t.minds["4"]["reads"],[read(1,85)])
        self.assertEqual(t.minds["4"]["note"],"遗言时判断")
        self.assertNotIn("lesson", t.minds["4"])

    def test_roundtrip_and_legacy_room(self):
        t=deal()
        t.act(1,"skip",reads=[read(5)],note="可恢复")
        restored=Table.load(json.loads(encode(vars(t))))
        self.assertEqual(restored.minds,t.minds)
        self.assertNotIn("可恢复",encode(restored.prompt()))
        rows=seats()
        rows[3]=dict(agent=None)
        rows[4]=dict(agent=None,name="访客",peer="peer-c")
        legacy=json.loads(encode(vars(deal(rows))))
        for key in ("snapshot_version", "social", "game_type", "minds"):
            legacy.pop(key)
        for p in legacy["players"]:
            if p["agent"]:
                p["agent"]="same-model"
        legacy["players"][1].update(persona={"style":"旧风格"},lessons=["旧经验"])
        restored=Table.load(legacy)
        self.assertNotIn("旧风格",encode(restored.view()))
        self.assertNotIn("旧经验",encode(restored.prompt()))
        self.assertEqual(restored.minds["2"]["lessons"],["旧经验"])
        self.assertEqual(restored.view()["players"][3]["name"],"我")
        self.assertEqual(restored.view(peer="peer-c")["players"][3]["name"],"房主")
        self.assertEqual(restored.prompt()["players"][3]["name"],"房主")
        self.assertEqual(restored.minds["1"]["lessons"],[])
        self.assertNotIn("lessons", restored.prompt()["mind"])
        restored.act(1,"skip",note="新观察")
        self.assertEqual(restored.view(True)["minds"]["1"]["note"],"新观察")
