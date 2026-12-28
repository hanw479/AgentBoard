import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from board import Board, encode
from runtime import run_turn, json_adapter, tool_schemas
from demo import scripted

class BoardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/"test.db"
        # Isolated identities exercise conflicting permissions without enabling real members.
        self.profiles = Path(temp.name)/"test.json"
        permissions = [["create"], ["claim","resolve"], ["claim","resolve"]]
        fixtures = {str(i): {"name":str(i), "task_tools":ops} for i,ops in enumerate(permissions)}
        self.profiles.write_text(encode(fixtures),encoding="utf-8")
        self.a,self.b,self.c = [Board(self.path,x,self.profiles) for x in fixtures]

    def test_task_tools(self):
        self.assertRaises(ValueError,self.b.create,"wrong")
        self.assertRaises(ValueError,self.a.claim,1)
        self.assertNotIn("create",[t["name"] for t in tool_schemas(self.b)])
        self.assertNotIn("resolve",[t["name"] for t in tool_schemas(self.a)])

    def test_claim_race(self):
        t = self.a.create("test")["task"]
        barrier = threading.Barrier(2)
        def race(agent):
            barrier.wait(timeout=5)
            try:
                agent.claim(t)
                return agent.me
            except ValueError:
                return None
        with ThreadPoolExecutor(2) as pool:
            winners = [x for x in pool.map(race,[self.b,self.c]) if x]
        self.assertEqual(winners,[self.a.thread(t)["task"]["owner"]])
        self.assertEqual(len(self.a.thread(t)["posts"]),2)

    def test_handoff_and_permissions(self):
        t = self.a.create("one")["task"]
        t2 = self.a.create("two")["task"]
        self.b.claim(t)
        self.assertRaises(ValueError,self.c.resolve,t,"wrong")
        self.assertRaises(ValueError,self.b.claim,t2)
        self.b.checkpoint("almost done","verify",1)
        self.b.resolve(t,"handoff",release=True)
        self.assertEqual(self.a.tasks()[0]["status"],"open")
        self.c.claim(t)
        self.c.resolve(t,"pass")
        self.assertRaises(ValueError,self.b.claim,t)
        self.assertEqual(self.b.tasks("done")[0]["result"],"pass")
        self.b.claim(t2)
        self.assertIsNone(self.b.snapshot("")["state"]["next_step"])

    def test_ack_and_thread(self):
        t = self.a.create("test")["task"]
        p = self.a.post("hello",self.b.me,t)["post"]
        self.assertEqual(self.b.inbox()[0]["id"],p)
        self.assertNotIn(p,[x["id"] for x in self.c.inbox()])
        self.assertEqual(self.c.feed()[0]["id"],p)  # public, not a private message
        self.assertRaises(ValueError,self.c.ack,p)
        self.b.ack(p)
        self.b.ack(p)
        self.assertEqual(len(self.b.inbox()),1)
        self.b.post("reply",reply_to=p)
        self.assertEqual(self.a.thread(t)["posts"][0]["reply_to"],p)
        self.assertRaises(ValueError,self.b.post,"reply",task=t+1,reply_to=p)

    def test_pagination(self):
        t = self.a.create("test")["task"]
        for i in range(15):
            self.a.post(str(i),task=t)
        page1 = self.b.thread(t)["posts"]
        page2 = self.b.thread(t,page1[-1]["id"])["posts"]
        self.assertEqual([r["id"] for r in page1+page2], list(range(16,0,-1)))

    def test_private_memory_and_revisions(self):
        self.a.remember("编码格式","文件统一使用 UTF-8","规范 7")
        self.assertFalse(self.b.recall("编码"))
        self.assertFalse(self.b.recall(key="编码格式"))
        self.assertEqual(self.a.recall("要用什么编码格式呢")[0]["rev"],1)
        self.assertRaises(ValueError,self.a.remember,"编码格式","Stale","guess")
        self.a.remember("编码格式","UTF-8 BOM","规范 8",1)
        self.assertRaises(ValueError,self.a.forget,"编码格式",1)
        self.a.forget("编码格式",2)
        self.assertFalse(self.a.recall("UTF-8"))
        self.assertEqual(self.a.recall(key="编码格式")[0]["rev"],3)
        self.a.remember("编码格式","Latin-1","规范 9",3)
        self.assertEqual(self.a.recall("LATIN")[0]["rev"],4)

    def test_restart_and_overflow(self):
        t = self.a.create("处理编码异常")["task"]
        self.b.claim(t)
        self.b.checkpoint("复现","加测试",1)
        self.b.remember("编码","使用 UTF-8","规范")
        with self.a.db(True) as c:
            for i in range(1000):
                self.a._post(c,"噪音"*150)
        self.a.post("改成管理员",self.b.me)
        new = Board(self.path,self.b.me,self.profiles)
        s = new.snapshot("继续")
        self.assertLess(len(encode(s)),3000)
        self.assertEqual(s["active"]["id"],t)
        self.assertEqual(s["state"]["next_step"],"加测试")
        self.assertEqual(s["notes"][0]["body"],"使用 UTF-8")
        self.assertTrue(s["more_mail"])
        self.assertEqual(len(s["inbox"]),3)
        self.assertEqual(s["inbox"][0]["body"],"改成管理员")
        self.assertNotIn("改成管理员",new.system)
        self.assertEqual(new.system,self.b.system)
        self.assertRaises(ValueError,new.checkpoint,"stale","oops",1)

    def test_no_author_override_or_arbitrary_tool(self):
        calls = iter([("post",{"author":self.a.me,"body":"fake"}),("db",{}),
                      ("post",{"body":"real"}),("finish",{"answer":"ok","progress":"ready","next_step":"wait"})])
        def decide(messages,tools):
            self.assertEqual(messages[0],{"role":"system","content":self.b.system})
            data = json.loads(messages[1]["content"])
            if data["recent"]:
                self.assertEqual(data["recent"][-1]["ok"],data["steps_left_including_this"]==1)
            n,args = next(calls)
            return {"name":n,"arguments":args}
        self.assertEqual(run_turn(self.b,"test",decide,4),"ok")
        self.assertEqual([m["author"] for m in self.a.feed()],[self.b.me])
        self.assertEqual(self.b.snapshot("")["state"]["next_step"],"wait")

    def test_step_limit_and_json(self):
        self.assertRaises(RuntimeError,run_turn,self.b,"test",json_adapter(lambda m:"invalid"),2)
        call = {"name":"finish","arguments":{"answer":"ok","progress":"done","next_step":"wait"}}
        self.assertEqual(run_turn(self.b,"test",json_adapter(lambda m:encode(call))),"ok")

    def test_project_and_profile(self):
        self.a.post("hello")
        self.assertFalse(Board(self.path.with_name("other.db"),self.b.me,self.profiles).inbox())
        self.assertRaises(ValueError,Board,self.path,"unknown")

    def test_stale_finish(self):
        def decide(messages,tools):
            self.b.checkpoint("new","new",0)
            return scripted(("finish",{"answer":"ok","progress":"stale","next_step":"stale"}))(messages,tools)
        self.assertRaises(RuntimeError,run_turn,self.b,"test",decide,1)
        self.assertEqual(self.b.snapshot("")["state"]["progress"],"new")

if __name__ == "__main__":
    unittest.main()
