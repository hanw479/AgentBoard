"""Guest-only game integration checks using a temporary database and loopback."""
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from board import encode
from online import Guests, PlayerHandler, token
from server import Workspace


class GuestInstances(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        profiles=root/"profiles.json"
        self.ids = [f"hidden-member-{i}" for i in range(7)]
        profiles.write_text(encode({a: dict(name="同伴", task_tools=[], provider="openai",
                                           connection="offline", model="fixture-model")
                                    for a in self.ids}),"utf8")
        workspace=Workspace(root/"test.db",profiles)
        self.g,self.o=workspace.games,workspace.online
        self.o.phase="ready"
        self.o.origin="https://guest.example"
        self.o.invite=token()
        # No worker, model, tunnel or pre-existing workspace is needed.
        for blocker in (patch.object(self.g,"start"),patch("werewolf.RNG.shuffle",lambda deck:None)):
            blocker.start()
            self.addCleanup(blocker.stop)

    def join(self,count):
        self.sessions=[self.o.join(dict(name=f"朋友{i}",invite=self.o.invite)) for i in range(1,count+1)]
        self.seats=["guest:"+self.o.sessions[s] for s in self.sessions]

    def test_guest_portrait_route(self):
        http=self.o.http=Guests(("127.0.0.1",0),PlayerHandler)
        http.gateway=self.o
        http.check=token()
        Thread(target=http.serve_forever,daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        def get(path,**headers):
            c=HTTPConnection("127.0.0.1",http.server_port,timeout=4)
            try:
                c.request("GET",path,headers={"Host":"guest.example",**headers})
                r=c.getresponse()
                return r.status,r.read(),r.headers
            finally:
                c.close()
        status,body,headers=get("/")
        self.assertEqual(status,200)
        self.assertIn("img-src 'none'",headers["Content-Security-Policy"])
        self.assertIn("script-src 'nonce-",headers["Content-Security-Policy"])
        self.assertIn("no-store",headers["Cache-Control"])
        self.assertIn(b"<script nonce=",body)
        self.assertIn(b'id="mind"',body)
        self.assertLess(len(body),65536)  # gateway probe limit
        for game, prefix, count in (("wolf", "", 12), ("millions", "m_", 8), ("beacon", "b_", 6)):
            for family in ("dragon", "fish"):
                for i in range(1, count + 1):
                    path = f"/{game}/{prefix}{family}{i:02d}.jpg"
                    status, body, headers = get(path, **{"Accept-Encoding": "gzip"})
                    self.assertEqual((status,body), (404,b"{}"))
                    self.assertIn("no-store",headers["Cache-Control"])
                    self.assertIsNone(headers.get("Set-Cookie"))
        path="/wolf/fish01.jpg"
        self.assertEqual(get(path,Origin=self.o.origin)[0],404)
        for invalid in ("/wolf/fish00.jpg","/wolf/dragon13.jpg","/wolf/../project.db",
                        "/wolf/dragon01.jpg/","/wolf/fish01.JPG","/wolf/other.png",
                        "/millions/dragon01.jpg","/millions/m_fish09.jpg","/millions/../profiles.json"):
            self.assertEqual(get(invalid)[0],404)
        self.assertEqual(get(path,Host="other.example")[0],403)
        self.assertEqual(get(path,Origin="https://other.example")[0],404)
        self.assertEqual(get(path,**{"X-Forwarded-Proto":"http"})[0],403)
        self.o.phase="verifying"
        self.assertEqual(get(path)[0],403)

    def test_guest_roster_has_only_public_character_data(self):
        self.join(2)
        seats = self.seats + [{"agent": member} for member in self.ids]
        self.g.change(dict(action="new", seats=seats))
        one,two=map(self.o.poll,self.sessions)
        roster=one["game"]["players"]
        self.assertEqual([p["name"] for p in roster[2:]], [f"{i}号 · 同伴" for i in range(3, 10)])
        self.assertEqual([p["agent"] for p in roster], [False,False]+[True]*7)
        self.assertTrue(all(type(p["agent"]) is bool for p in roster))
        self.assertTrue(all(set(p)=={"id","alive","shown","name","agent","role"} for p in roster))
        self.assertNotIn("minds",one["game"])
        for secret in (*self.ids, "fixture-model", "reviews", "avatar", "instance"):
            self.assertNotIn(secret, encode(one))
        self.assertNotEqual(one["draftId"],two["draftId"])
        self.assertNotIn(one["draftId"],encode(self.o.info()))
        self.assertEqual(one["draftId"],self.o.poll(self.sessions[0])["draftId"])

    def test_guest_with_a_member_name_is_distinct_at_a_full_mixed_table(self):
        self.join(3)
        peer = self.o.join(dict(name="同伴", invite=self.o.invite))
        seats = [None, "guest:"+self.o.sessions[peer], *self.seats, *self.ids]
        self.g.change(dict(action="new", seats=seats))
        guest = self.o.poll(peer)["game"]
        self.assertEqual((guest["me"], len(guest["players"])), (2, 12))
        self.assertEqual(guest["players"][1]["name"], "同伴")
        self.assertEqual(guest["players"][5]["name"], "6号 · 同伴")
        self.assertEqual(len({p["name"] for p in guest["players"]}), 12)
        self.assertNotIn("hidden-member", encode(guest))

    def test_personal_reads_submission_retries_privacy_and_new_deal(self):
        self.join(9)
        deal=dict(action="new",seats=self.seats)
        self.g.change(deal)
        first,second,third=self.sessions[:3]
        before=self.o.poll(first)
        reads=[dict(target=2,suspicion=0,judgment="可信席位"),dict(target=3,suspicion=100,judgment="矛盾")]
        body=dict(room=self.g.id,rev=self.g.table.rev,choice="say",text="按计划行动",
                  reads=reads,note="本席待核实",moveId="a"*32,action="finish",god=True,seat=3,
                  peer=self.o.sessions[third],role="女巫",instance="fish01",lesson="伪造经验",second="2")
        with self.assertRaises(ValueError):
            self.o.poll(third,body)
        with patch.object(self.g,"change",wraps=self.g.change) as change:
            sent=self.o.poll(first,body)
            self.assertEqual(self.o.poll(first,body),sent)
            change.assert_called_once_with(dict(action="move",room=body["room"],rev=body["rev"],
                 choice="say",text=body["text"],reads=reads,note=body["note"]),peer=self.o.sessions[first])
        for changed in (dict(body,note="重试时更改"),dict(body,reads=[])):
            with self.assertRaises(ValueError):
                self.o.poll(first,changed)
        self.o.delta(first,{},sent)
        self.assertEqual(sent["confirmed"],body["moveId"])
        self.assertEqual(sent["game"]["my_mind"],dict(note=body["note"],reads=reads,day=1,period="夜晚"))
        self.assertEqual(sent["game"]["players"][0]["role"],"狼人")
        self.assertNotIn("伪造经验",encode(self.g.state(god=True)))
        self.assertNotIn(body["note"],encode(self.g.state()))
        self.assertIn(body["note"],encode(self.g.state(god=True)))
        for session in (second,third):
            other=self.o.poll(session,dict(room=self.g.id,rev=self.g.table.rev,choice="skip"))
            self.assertNotIn(body["note"],encode(other))
            self.assertNotIn("可信席位",encode(other))
            self.assertEqual(other["game"]["my_mind"]["reads"],[])
        update=dict(target=3,suspicion=60,judgment="再观察")
        later=self.o.poll(first,dict(room=self.g.id,rev=self.g.table.rev,choice="0",reads=[update]))
        self.assertEqual(later["game"]["my_mind"]["reads"],[reads[0],update])
        self.assertEqual(later["game"]["my_mind"]["note"],body["note"])
        self.g.change(dict(action="finish",room=self.g.id))
        self.assertNotIn(body["note"],encode(self.o.poll(second)))
        with self.assertRaises(ValueError):
            self.g.change(deal)
        for session in self.sessions:
            view=self.o.poll(session)
            self.o.join(dict(signup=view["signup"],ready=True),session)
        self.g.change(deal)
        new=self.o.poll(first)
        self.assertNotEqual(before["draftId"],new["draftId"])
        self.assertNotIn(body["note"],encode(new))
        with self.assertRaises(ValueError):
            self.o.poll(first,body)
