"""Offline integration tests for the invite gateway. No external network or model."""
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import json
import unittest
from unittest.mock import patch

from board import encode
from online import Guests, PlayerHandler, token
from server import Workspace


class OnlineTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        profiles=root/"profiles.json"
        profiles.write_text(encode({a:dict(name=a,task_tools=[]) for a in ("Alpha","Beta")}),"utf8")
        self.w=Workspace(root/"test.db",profiles)
        self.g=self.w.games
        self.o=self.w.online
        self.o.phase="ready"
        self.o.origin="https://guest.example"
        self.key=self.o.invite=token()

    def join(self,name):
        session=self.o.join(dict(name=name,invite=self.key))
        return session,"guest:"+self.o.sessions[session]

    def table(self):
        joined=[self.join(f"玩家{i}") for i in range(1,10)]
        with patch("werewolf.RNG.shuffle",lambda deck:None):
            self.g.change(dict(action="new",seats=[s for _,s in joined]))
        return [k for k,_ in joined]

    def test_link_rotation_and_revocation(self):
        session,seat=self.join("甲")
        self.assertRaises(ValueError,self.join,"甲")
        self.assertRaises(ValueError,self.join,"法官")
        self.o.change(dict(action="rotate"))
        self.assertRaises(PermissionError,self.join,"乙")
        self.assertEqual(self.o.poll(session)["name"],"甲")
        self.o.change(dict(action="kick",peer=seat[6:]))
        self.assertRaises(PermissionError,self.o.poll,session)
        self.assertFalse(self.o.members)

    def test_guest_name_checks_do_not_consult_private_member_directory(self):
        with patch.object(self.w, "config", side_effect=AssertionError("private directory")):
            self.join("Alpha")
            for name in ("Alpha", "我", "房主", "法官", "系统", "上帝", "港务局", "灯塔站",
                         "  房主 ", "名称\u2066", "甲\u2028乙", "甲" * 17, ""):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    self.join(name)

    def test_reclaim_once_replaces_cookie(self):
        sessions=self.table()
        self.assertRaises(PermissionError,self.join,"陌生人")
        self.assertFalse(self.o.info()["url"])
        self.assertRaises(ValueError,self.o.change,dict(action="qr"))
        result=self.o.change(dict(action="ticket",peer=self.o.sessions[sessions[3]]))
        self.assertTrue(result["qr"].startswith("data:image/png;base64,iVBOR"))
        key=result["url"].split("#back-")[1]
        fresh=self.o.join(dict(invite=key))
        self.assertEqual(self.o.poll(fresh)["game"]["me"],4)
        self.assertRaises(PermissionError,self.o.join,dict(invite=key))
        self.assertRaises(PermissionError,self.o.poll,sessions[3])

    def test_end_requires_a_guest_choice_not_a_heartbeat_and_retries_keep_the_original_room(self):
        session,seat=self.join("灯")
        peer=seat[6:]
        first=dict(action="new",game_type="beacon",seats=[None,seat],current=0,request_id="first-start")
        opened=self.g.change(first)
        self.assertNotIn("signup",self.o.poll(session))
        self.g.change(dict(action="finish",room=self.g.id))
        proposal=dict(first,current=self.g.id,request_id="second-start")
        view=self.o.poll(session)
        self.assertTrue(self.o.connected(peer))
        with self.assertRaises(ValueError):
            self.g.change(proposal)
        self.assertFalse(self.o.guest_ready(peer))
        self.assertEqual(self.g.change(first),opened)
        self.assertEqual(self.o.poll(session),view)
        self.assertFalse(view["ready"])
        self.assertNotIn(view["signup"],encode(self.o.info()))
        self.assertNotIn(peer,encode(view))
        signup=dict(signup=view["signup"],ready=True)
        self.assertEqual(self.o.join(signup,session),session)
        self.assertEqual(self.o.join(signup,session),session)
        self.assertTrue(self.o.guest_ready(peer))
        self.assertEqual(self.o.poll(session)["game"],view["game"])
        with patch.object(self.w.afterparty,"record_game",side_effect=ValueError("写入中断")):
            with self.assertRaisesRegex(ValueError,"写入中断"):
                self.g.change(proposal)
        self.assertTrue(self.o.guest_ready(peer))
        self.assertEqual(self.g.id,opened["room"])
        second=self.g.change(proposal)
        self.assertEqual(self.g.change(proposal),second)
        self.assertNotEqual(second,opened)
        self.g.change(dict(action="finish",room=self.g.id))
        self.assertRaises(ValueError,self.o.join,signup,session)
        self.assertFalse(self.o.guest_ready(peer))

    def test_waiting_guest_signup_is_personal_revocable_and_cleared_when_reclaiming(self):
        a,seat=self.join("甲")
        b,_=self.join("乙")
        old=self.o.poll(a)
        revoke=dict(signup=old["signup"],ready=False)
        self.assertRaises(ValueError,self.o.join,revoke,b)
        self.assertRaises(PermissionError,self.o.join,revoke,"")
        self.assertRaises(ValueError,self.o.join,dict(revoke,ready=1),a)
        self.assertRaises(ValueError,self.o.join,dict(revoke,seat=2),a)
        self.o.join(revoke,a)
        current=self.o.poll(a)
        self.assertFalse(current["ready"])
        self.assertNotEqual(current["version"],old["version"])
        self.assertTrue(self.o.poll(b)["ready"])
        self.o.join(dict(signup=current["signup"],ready=True),a)
        self.assertRaises(ValueError,self.o.join,revoke,a)
        self.assertTrue(self.o.guest_ready(seat[6:]))
        ticket=self.o.change(dict(action="ticket",peer=seat[6:]))["url"].split("#back-")[1]
        fresh=self.o.join(dict(invite=ticket))
        self.assertRaises(PermissionError,self.o.poll,a)
        self.assertFalse(self.o.poll(fresh)["ready"])
        self.assertFalse(self.o.guest_ready(seat[6:]))

    def test_waiting_out_one_game_requires_fresh_consent_even_if_a_poll_was_missed(self):
        waiting,seat=self.join("岸")
        _,active=self.join("船")
        before=self.o.poll(waiting)
        self.assertTrue(before["ready"])
        self.g.change(dict(action="new",game_type="beacon",seats=[None,active]))
        self.g.change(dict(action="finish",room=self.g.id))
        after=self.o.poll(waiting)
        self.assertFalse(after["ready"])
        self.assertIsNone(after["game"])
        self.assertNotEqual(before["signup"],after["signup"])
        self.assertRaises(ValueError,self.o.join,dict(signup=before["signup"],ready=True),waiting)
        self.assertFalse(self.o.guest_ready(seat[6:]))

    def test_restart_recovers_the_ongoing_seat_without_consent_for_another_table(self):
        sessions=self.table()
        old=sessions[0]
        peer=self.o.sessions[old]
        stale=self.o.change(dict(action="ticket",peer=peer))["url"].split("#back-")[1]
        restored=Workspace(self.w.db,self.w.profiles)
        net=restored.online
        net.phase,net.origin,net.invite="ready",self.o.origin,token()
        self.assertRaises(PermissionError,net.poll,old)
        self.assertRaises(PermissionError,net.join,dict(invite=stale))
        new=net.change(dict(action="ticket",peer=peer))["url"].split("#back-")[1]
        session=net.join(dict(invite=new))
        active=net.poll(session)
        self.assertEqual(active["game"]["me"],1)
        self.assertNotIn("signup",active)
        self.assertFalse(net.guest_ready(peer))
        restored.games.change(dict(action="finish",room=restored.games.id))
        self.assertFalse(net.poll(session)["ready"])
        self.assertFalse(net.guest_ready(peer))

    def test_hidden_roles_and_moves(self):
        sessions=self.table()
        one=self.o.poll(sessions[0])
        move=dict(room=one["room"],rev=one["game"]["rev"],choice="say",text="秘密计划",god=True,seat=1)
        self.assertRaises(ValueError,self.o.poll,sessions[3],move)
        self.assertRaises(ValueError,self.g.change,dict(action="move",**move))
        self.o.poll(sessions[0],move)
        self.assertRaises(ValueError,self.o.poll,sessions[0],move)
        self.assertIn("秘密计划",encode(self.o.poll(sessions[1])))
        villager=self.o.poll(sessions[3])["game"]
        self.assertNotIn("秘密计划",encode(villager))
        self.assertEqual([p["id"] for p in villager["players"] if p["role"]],[4])
        self.assertIsNone(villager["action"])
        self.assertFalse(any("peer" in p for p in villager["players"]))
        self.assertNotIn("秘密计划",encode(self.g.state()))
        self.assertIn("秘密计划",encode(self.g.state(god=True)))
        self.assertRaises(ValueError,self.g.change,dict(action="finish",room=one["room"]),peer=self.o.sessions[sessions[3]])
        self.g.change(dict(action="finish",room=one["room"]))
        final=self.o.poll(sessions[3])["game"]
        self.assertEqual(final["status"],"ended")
        self.assertIn("秘密计划",encode(final))

    def test_hidden_steps_do_not_advance_observers_or_accept_internal_revisions(self):
        sessions = self.table()
        villager = self.o.poll(sessions[4])
        host = self.g.state()["game"]
        witch, seer = sessions[7], sessions[6]
        old = self.o.poll(witch)["game"]["rev"]
        for i in range(6):
            session = sessions[i % 3]
            state = self.o.poll(session)["game"]
            self.o.poll(session, dict(room=self.g.id, rev=state["rev"], choice="skip" if i < 3 else "4"))
        after = self.o.poll(sessions[4])
        self.assertEqual(after["version"], villager["version"])
        self.assertEqual(after["game"], villager["game"])
        self.assertEqual(self.g.state()["game"], host)
        current = self.o.poll(witch)["game"]
        self.assertIn("今晚4 号", encode(current["logs"]))
        self.assertEqual(current["rev"], old + 1)
        self.assertNotEqual(current["rev"], self.g.table.rev)
        for rev in (old, self.g.table.rev):
            with self.assertRaises(ValueError):
                self.o.poll(witch, dict(room=self.g.id, rev=rev, choice="pass"))
        cmd = dict(room=self.g.id, rev=current["rev"], choice="pass", moveId="a"*32)
        self.o.poll(witch, cmd)
        self.o.poll(witch, cmd)
        self.assertEqual(self.g.table.queue[0], ["check", 7])
        check = self.o.poll(seer)["game"]
        self.o.poll(seer, dict(room=self.g.id, rev=check["rev"], choice="1"))
        self.assertEqual(self.o.poll(sessions[4])["game"]["rev"], villager["game"]["rev"] + 1)


    def test_seat_identity_and_waiting(self):
        session,guest=self.join("甲")
        other,_=self.join("乙")
        self.assertRaises(ValueError,self.g.change,dict(action="new",seats=[guest]*9))
        with patch("werewolf.RNG.shuffle",lambda deck:None):
            friends = [self.join(f"同桌{i}")[1] for i in range(7)]
            self.g.change(dict(action="new",seats=[guest,None]+friends))
        self.assertEqual(self.g.state()["game"]["me"],2)
        self.assertEqual(self.o.poll(session)["game"]["me"],1)
        self.assertIsNone(self.o.poll(other)["game"])
        self.assertRaises(PermissionError,self.o.poll,other,dict(choice="say"))
        self.assertNotIn(self.o.sessions[session],encode(self.g.table.prompt()))

    def test_disconnect_pauses_and_restores(self):
        sessions=self.table()
        self.o.change(dict(action="stop"))
        self.assertTrue(self.g.table.paused)
        self.assertRaises(PermissionError,self.o.poll,sessions[0])
        self.assertRaises(ValueError,self.g.change,dict(action="resume",room=self.g.id))
        restored=Workspace(self.w.db,self.w.profiles)
        self.assertEqual(len(restored.online.members),9)
        self.assertTrue(restored.games.table.paused)
        self.assertFalse(restored.online.sessions)

    def test_isolated_listener(self):
        http=self.o.http=Guests(("127.0.0.1",0),PlayerHandler)
        http.gateway=self.o
        http.check=token()
        Thread(target=http.serve_forever,daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        def request(path,data=None,cookie="",origin=self.o.origin,host="guest.example"):
            c=HTTPConnection("127.0.0.1",http.server_port,timeout=4)
            try:
                headers={"Origin":origin,"Host":host,"Content-Type":"application/json","Cookie":cookie}
                c.request("GET" if data is None else "POST",path,None if data is None else encode(data).encode(),headers)
                r=c.getresponse()
                return r.status,r.read(),r.getheader("Set-Cookie")
            finally:
                c.close()
        self.assertEqual(request("/")[0],200)
        self.assertEqual(request("/",host="other.example")[0],403)
        self.assertEqual(request("/join",{},origin="https://other.example")[0],403)
        self.assertEqual(request("/join",dict(invite=token(),name="a"))[0],401)
        status,body,cookie=request("/join",dict(invite=self.key,name="朋友"))
        self.assertEqual(status,200)
        for flag in ("Secure","HttpOnly","SameSite=Strict"):
            self.assertIn(flag,cookie)
        cookie=cookie.split(";")[0]
        self.assertEqual(request("/poll",{})[0],401)
        version=json.loads(body)["version"]
        self.assertEqual(json.loads(request("/poll",dict(version=version),cookie)[1]),{"same":True})
        withdraw=dict(signup=json.loads(body)["signup"],ready=False)
        self.assertEqual(request("/join",withdraw)[0],401)
        self.assertEqual(request("/join",withdraw,cookie,origin="https://other.example")[0],403)
        status,reply,issued=request("/join",withdraw,cookie)
        self.assertEqual(status,200)
        self.assertIsNone(issued)
        state=json.loads(reply)
        self.assertFalse(state["ready"])
        self.assertNotEqual(state["version"],version)
        for field in ("invite","session","seats","reviews","social","afterparty","peer"):
            self.assertNotIn(field,state)
        for path in ("/api/game?god=1","/api/online","/api/state","/api/card","/app.js","/project.db","/../server.py",
                     "/api/afterparty","/api/game-catalog","/api/cast","/api/bonds","/api/avatar?agent=Alpha",
                     "/ap_host.js","/ap_panel.js","/ap_panel.css","/ap_reactions.js","/ap_reactions.css"):
            self.assertEqual(request(path,None,cookie)[0],404)
            self.assertEqual(request(path,{},cookie)[0],404)
        self.assertEqual(request("/move",dict(action="new"),cookie)[0],401)
        self.assertIsNone(self.g.table)


    def test_full_game_nine_sessions(self):
        sessions=self.table()
        last_words=[]
        for _ in range(110):
            views=[self.o.poll(s)["game"] for s in sessions]
            if views[0]["result"]:
                break
            active=[v for v in views if v["action"]]
            self.assertEqual(len(active),1)
            v=active[0]
            i,op,day=v["me"],v["action"]["op"],v["day"]
            self.assertNotIn(i,last_words)
            if op=="last":
                last_words.append(i)
            choice={"plan":"say","kill":"0","brew":"pass","check":str(day),
                    "talk":"say","vote":str(day),"last":"say"}[op]
            self.o.poll(sessions[i-1],dict(room=self.g.id,rev=v["rev"],choice=choice,
                text=f"{op} 第 {day} 天 {i} 号发言"))
            if op=="plan":
                self.assertNotIn("plan 第",encode(self.o.poll(sessions[6])))
        self.assertEqual(last_words,[1,2,3])
        for v in views:
            self.assertEqual(v["status"],"ended")
            self.assertFalse(v["action"])
            self.assertTrue(all(p["role"] for p in v["players"]))
            self.assertIn("plan 第 1 天",encode(v["logs"]))
            self.assertEqual(v["logs"],views[0]["logs"])

    def test_recovery_link_timeout_and_replacement(self):
        s,seat=self.join("好友")
        data=dict(action="ticket",peer=seat[6:])
        first=self.o.change(data)["url"].split("#back-")[1]
        second=self.o.change(data)["url"].split("#back-")[1]
        self.assertRaises(PermissionError,self.o.join,dict(invite=first))
        expiry=self.o.reclaim[second][1]
        with patch("online.time.monotonic",return_value=expiry+1):
            self.assertRaises(PermissionError,self.o.join,dict(invite=second))
        self.assertEqual(self.o.poll(s)["name"],"好友")


    def test_fastest_verified_route(self):
        from online import Route
        self.o.phase="verifying"
        self.o.first_ok=None
        a=Route("cloudflare","tested","https://a.example",420)
        b=Route("localrun","verifying","https://b.example")
        self.o.routes={r.name:r for r in (a,b)}
        self.o.decide(10)
        self.assertFalse(self.o.info()["url"])
        b.state,b.ms="tested",240
        self.o.decide(11)
        self.assertEqual(self.o.provider,b.name)
        self.assertEqual(a.state,"closed")
        self.assertTrue(self.o.info()["url"].startswith(b.origin))

    def test_grace_period_and_cancel(self):
        from online import Route
        self.o.phase="verifying"
        self.o.first_ok=None
        a=Route("cloudflare","tested","https://a.example",700)
        b=Route("localrun","starting")
        self.o.routes={r.name:r for r in (a,b)}
        self.o.decide(10)
        self.o.decide(13)
        self.assertEqual(self.o.provider,a.name)
        self.assertEqual(b.state,"closed")
        self.o.change(dict(action="stop"))
        self.assertFalse(self.o.info()["lines"])
        self.assertEqual(a.state,"closed")

    def test_lan_boundary_and_timing(self):
        import ipaddress
        http=self.o.http=Guests(("127.0.0.1",0),PlayerHandler)
        http.gateway=self.o
        http.network=ipaddress.ip_network("127.0.0.0/8")
        http.check=token()
        self.assertFalse(http.verify_request(None,("192.168.10.2",4444)))
        self.o.origin=origin=f"http://127.0.0.1:{http.server_port}"
        self.o.provider="lan"
        Thread(target=http.serve_forever,daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        def post(path,data,seat=""):
            c=HTTPConnection("127.0.0.1",http.server_port,timeout=4)
            try:
                c.request("POST",path,encode(data).encode(),{"Origin":origin,"Content-Type":"application/json","X-Seat":seat})
                r=c.getresponse()
                self.assertIsNone(r.getheader("Set-Cookie"))
                return r.status,json.loads(r.read())
            finally:
                c.close()
        status,data=post("/join",dict(name="玩家",invite=self.key))
        self.assertEqual(status,200)
        self.assertEqual(post("/poll",{})[0],401)
        self.assertEqual(post("/poll",dict(latency=22),data["session"])[0],200)
        self.assertEqual(self.o.info()["members"][0]["ms"],22)
        self.assertEqual(post("/api/game",{},data["session"])[0],404)


    def test_move_receipt_makes_transport_retries_safe(self):
        players=self.table()
        before=self.o.poll(players[0])
        cmd=dict(room=before["room"],rev=before["game"]["rev"],choice="say",text="一次",moveId="f"*32)
        self.o.poll(players[0],cmd)
        replay=self.o.poll(players[0],cmd)
        self.assertRaises(ValueError,self.o.poll,players[0],dict(cmd,text="另一次"))
        self.assertRaises(ValueError,self.o.poll,players[2],cmd)
        self.o.delta(players[0],dict(baseRoom=before["room"],baseSeat=1,after=len(before["game"]["logs"]),revealed=False),replay)
        self.assertEqual(replay["confirmed"],cmd["moveId"])
        self.assertEqual([r["text"] for r in replay["game"]["logs"]],["一次"])
        self.assertEqual(replay["game"]["rev"],cmd["rev"]+1)
        self.assertEqual(self.g.table.queue[0],["plan",2])
        self.g.change(dict(action="finish",room=before["room"]))
        end=self.o.poll(players[0])
        self.o.delta(players[0],dict(baseRoom=before["room"],baseSeat=1,after=2,revealed=False),end)
        self.assertNotIn("offset",end)
        self.assertEqual(end["game"]["logs"],self.g.table.log)

    def test_lost_join_reply_and_recovery_receipt(self):
        data=dict(name="甲",invite=self.key,joinId="5"*48)
        session=self.o.join(data)
        self.assertEqual(session,self.o.join(data))
        self.assertEqual(len(self.o.members),1)
        peer=self.o.sessions[session]
        ticket=self.o.change(dict(action="ticket",peer=peer))["url"].split("#back-")[1]
        data2=dict(invite=ticket,joinId="1"*48)
        recovered=self.o.join(data2)
        self.assertEqual(self.o.join(data2),recovered)
        self.assertRaises(PermissionError,self.o.join,dict(data2,joinId="e"*48))
        self.assertRaises(PermissionError,self.o.poll,session)
        self.o.change(dict(action="kick",peer=peer))
        self.assertRaises(PermissionError,self.o.join,data2)

    def test_slow_relay_waits_for_other_link(self):
        from online import Route
        self.o.first_ok=None
        self.o.phase="verifying"
        self.o.boot=0
        a=Route("cloudflare","starting")
        b=Route("localrun","tested","https://b.example",5400)
        self.o.routes={r.name:r for r in (a,b)}
        self.o.decide(10)
        self.o.decide(14)
        self.assertEqual(self.o.phase,"verifying")
        a.origin="https://a.example"
        a.ms=610
        a.state="tested"
        self.o.decide(34)
        self.assertEqual(self.o.provider,"cloudflare")
        self.assertEqual(b.state,"closed")

    def test_one_reconnect_preserves_seats_and_revokes_old_tokens(self):
        sessions=self.table()
        with patch.object(self.o,"spawn"):
            self.o.lost()
            self.assertTrue(self.g.table.paused)
            self.assertTrue(self.o.recovering)
            self.assertEqual(len(self.o.members),9)
            self.assertRaises(PermissionError,self.o.poll,sessions[0])
            self.o.lost()
            self.assertEqual(self.o.phase,"failed")

