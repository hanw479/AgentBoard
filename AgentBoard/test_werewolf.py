"""Game tests use private temporary fixtures and never spend model quota."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import random
import unittest
from unittest.mock import patch

from server import Workspace
from werewolf import Table, WOLF, SEER, HUNTER, VILLAGER
from board import encode


def deal(n=9, human=0, sheriff=False, win="屠边"):
    seats=[dict(name=f"座位{i}",agent=None if i==human else f"member-{i}") for i in range(1,n+1)]
    with patch("werewolf.RNG.shuffle",lambda deck:None):
        return Table(seats,sheriff,win)


def act(t,choice,text="发言",second=""):
    t.act(t.queue[0][1],choice,text,second)


def night(t,kill="4",brew="pass",check="1"):
    while t.queue and t.period=="夜晚":
        op=t.queue[0][0]
        act(t,dict(plan="say",kill=kill,brew=brew,check=check)[op],"狼队密语")


class RulesTests(unittest.TestCase):
    def test_channels_and_masking(self):
        t=deal(human=6)
        self.assertEqual(t.queue[:3],[["plan",1],["plan",2],["plan",3]])
        for _ in range(3):
            act(t,"say","狼队密语")
        self.assertIn("狼队密语",encode(t.prompt()))
        self.assertNotIn("狼队密语",encode(t.view()))
        self.assertFalse(t.view()["players"][0]["role"])
        self.assertEqual(t.view(True)["players"][0]["role"],WOLF)
        self.assertNotIn("狼队密语",encode(t.view()))
        for _ in range(3):
            act(t,"4")
        self.assertIn("4 号被袭击",encode(t.prompt()))
        self.assertNotIn("狼队密语",encode(t.prompt()))
        act(t,"pass")
        self.assertNotIn("被袭击",encode(t.prompt()))
        act(t,"1")
        self.assertIn("查验 1 号 · 狼人",encode(t.visible(7)))
        for i in (1,4,6,8):
            self.assertNotIn("查验 1 号 · 狼人",encode(t.visible(i)))
        self.assertEqual(t.roster(7)[0]["role"],"")

    def test_last_words_exactly_once(self):
        t=deal()
        night(t)
        self.assertEqual(t.queue[0],["last",4])
        act(t,"say","唯一遗言")
        self.assertNotIn(4,t.live())
        with self.assertRaises(ValueError):
            t.act(4,"say","重复")
        while t.queue[0][0]=="talk":
            self.assertNotEqual(t.prompt()["seat"],4)
            act(t,"skip")
        while t.queue[0][0]=="vote":
            act(t,"1")
        self.assertEqual(t.queue[0],["last",1])
        act(t,"say","白天遗言")
        self.assertNotIn(1,t.live())
        night(t,kill="5",check="2")
        self.assertNotIn(5,t.live())
        self.assertEqual(t.queue[0][0],"talk")
        self.assertEqual(len([m for m in t.log if m["text"].startswith("遗言")]),2)

    def test_witch_and_hunter(self):
        t=deal()
        night(t,kill="4",brew="save")
        self.assertIn(4,t.live())
        self.assertFalse(t.save)
        self.assertTrue(t.poison)
        t=deal()
        night(t,kill="4",brew="p9")
        self.assertEqual(t.queue[0],["last",4])
        act(t,"skip")
        self.assertEqual(t.queue[0],["last",9])
        act(t,"skip")
        self.assertNotIn(9,t.live())
        t=deal()
        night(t,kill="9")
        self.assertEqual(t.queue[0],["gun",9])
        act(t,"2")
        self.assertEqual(t.dying,[9,2])

    def test_election_badge_and_vote_weight(self):
        t=deal(sheriff=True)
        night(t)
        self.assertEqual(t.queue[0],["run",1])
        for i in range(1,10):
            act(t,"yes" if i==4 else "no")
        self.assertEqual(t.queue[0],["badge",4])
        act(t,"3")
        act(t,"skip")
        self.assertEqual(t.chief,3)
        act(t,"1")
        self.assertEqual(t.queue[t.queue.index(["exile",0])-1],["talk",3])
        while t.queue[0][0]=="talk":
            act(t,"skip")
        while t.queue[0][0]=="vote":
            act(t,{3:"6",1:"5"}.get(t.queue[0][1],"0"))
        self.assertEqual(t.queue[0],["last",6])

    def test_pk_second_tie(self):
        t=deal()
        night(t,kill="0")
        while t.queue[0][0]=="talk":
            act(t,"skip")
        for i in range(1,10):
            act(t,{1:"2",2:"1"}.get(i,"0"))
        self.assertEqual(t.queue[:2],[["duel",1],["duel",2]])
        act(t,"skip")
        act(t,"skip")
        for i in range(3,10):
            self.assertEqual(t.queue[0],["vote",i])
            act(t,{3:"1",4:"2"}.get(i,"0"))
        self.assertEqual(t.day,2)
        self.assertEqual(len(t.live()),9)

    def test_fool(self):
        t=deal(12)
        night(t,kill="0")
        while t.queue[0][0]=="talk":
            act(t,"skip")
        for _ in range(12):
            act(t,"12")
        self.assertEqual(t.queue[0],["reveal",12])
        act(t,"yes")
        self.assertIn(12,t.live())
        self.assertTrue(t.player(12)["shown"])
        night(t,kill="0",check="2")
        while t.queue[0][0]=="talk":
            act(t,"skip")
        self.assertNotIn(["vote",12],t.queue)

    def test_win_conditions(self):
        for win in ("屠边","屠城"):
            t=deal(win=win)
            t.queue=[]
            t.day=2
            t.resolve_deaths({i:"毒" for i in t.live(VILLAGER)},"speeches")
            t.advance()
            self.assertEqual(t.status,"scoring" if win=="屠边" else "playing")
        t=deal()
        t.queue=[]
        t.day=2
        t.resolve_deaths({i:"毒" for i in t.live(WOLF)},"speeches")
        t.advance()
        self.assertIn("好人",t.result)

    def test_postgame_all_agent_seats_vote(self):
        t=deal(human=5)
        night(t)
        act(t,"skip")
        t.finish("测试结束")
        self.assertIn("狼队密语",encode(t.prompt()))
        self.assertIn("全局行为日志",encode(t.view()["logs"]))
        with self.assertRaises(ValueError):
            act(t,"5",second="1")
        with self.assertRaises(ValueError):
            act(t,"1",second="5")
        for i in t.agents():
            self.assertEqual(t.queue[0],["award",i])
            self.assertNotIn("ratings",t.prompt())
            act(t,str(i),second="2")
        self.assertEqual(t.summary["scores"][0]["winners"],t.agents())
        self.assertEqual(t.summary["scores"][1]["counts"]["2"],8)
        self.assertEqual(t.status,"ended")
        self.assertRaises(ValueError,t.act,1,"1")

    def test_random_roundtrip(self):
        rng=random.Random(8)
        for n in (9,10,12):
            for chief in (True,False):
                t=deal(n,sheriff=chief)
                for j in range(500):
                    if not t.queue:
                        break
                    t.paused=False
                    payload=t.prompt()
                    opts=list(t.options())
                    act(t,rng.choice(opts),second=opts[0])
                    if j%10==0:
                        t=Table.load(json.loads(encode(vars(t))))
                self.assertEqual(t.status,"ended")
                self.assertEqual(len(t.ratings),n)


class RoomTests(unittest.TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name)
        p=root/"profiles.json"
        self.members=[f"member-{i}" for i in range(9)]
        p.write_text(encode({a:dict(name=a,task_tools=[],provider="openai",
                                  model="fixture",connection="offline") for a in self.members}),encoding="utf-8")
        self.ws=Workspace(root/"test.db",p)
        self.g=self.ws.games

    def test_recovery_human_only_and_stale_request(self):
        with patch("werewolf.RNG.shuffle",lambda deck:None):
            self.g.change(dict(action="new",seats=[None]+self.members[1:]))
        data=dict(action="move",room=1,rev=1,choice="say",text="同伴可见")
        with patch("game_service.play",side_effect=RuntimeError("offline")):
            self.g.change(data)
            th=self.g.worker
            if th:th.join(3)
        self.assertRaises(ValueError,self.g.change,data)
        recovered=Workspace(self.ws.db,self.ws.profiles).games
        self.assertTrue(recovered.table.paused)
        self.assertEqual(recovered.table.queue[0],["plan",2])
        self.assertIn("同伴可见",encode(recovered.state()))

    def test_pause_discards_generation(self):
        start,release=Event(),Event()
        def block(*args):
            start.set()
            release.wait(3)
            return dict(choice="say",text="过期输出")
        with patch("game_service.play",block):
            self.g.change(dict(action="new",seats=self.members))
            self.assertTrue(start.wait(2))
            th=self.g.worker
            self.assertRaises(ValueError,self.g.change,dict(action="move",room=1,rev=1,choice="say",text="替人"))
            self.g.change(dict(action="pause",room=1))
            release.set()
            th.join(4)
        self.assertNotIn("过期输出",encode(self.g.state(god=True)))
        self.assertTrue(self.g.table.paused)
        self.assertEqual(self.g.table.queue[0][0],"plan")

