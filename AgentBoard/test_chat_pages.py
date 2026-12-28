"""Private chat paging against a temporary workspace, without a model or HTTP."""
from pathlib import Path
import tempfile
import unittest

from board import encode
from server import Workspace


class ChatPageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        profiles = root / "profiles.json"
        profiles.write_text(encode({name: {"name": name, "task_tools": []}
                                    for name in ("Alpha", "Beta")}), encoding="utf-8")
        self.ws = Workspace(root / "demo.db", profiles)
        with self.ws.conn() as c:
            c.executemany("INSERT INTO conversations(id,agent,title) VALUES (?,?,?)",
                          [(1, "Alpha", "当前"), (2, "Beta", "他人"), (3, "Alpha", "另一段")])

    def page(self, **args):
        return self.ws.state("Alpha", 1, "chat", **args)

    def add(self, start, end):
        with self.ws.conn() as c:
            # Interleave a second owner so real cursors are sparse, not offsets.
            c.executemany("INSERT INTO messages(id,chat,role,body) VALUES (?,?,'user',?)",
                          ((2*i+chat-2, chat, "测"*200 if chat == 1 else "其他成员")
                           for i in range(start, end+1) for chat in (1, 2)))

    def test_first_page_is_bounded_even_when_take_is_enormous(self):
        self.add(1, 10_000)
        page = self.page()
        self.assertEqual(len(page["items"]), 80)
        self.assertEqual(page["items"][0]["id"], 19841)
        self.assertTrue(page["more"])
        self.assertLess(len(encode(page).encode()), 60_000)
        self.assertEqual(len(self.page(take=2**63-1)["items"]), 80)

    def test_append_during_backfill_never_advances_the_forward_cursor(self):
        self.add(1, 7)
        newest = self.page(take=3)
        self.assertEqual([m["id"] for m in newest["items"]], [9, 11, 13])
        self.add(8, 12)
        older = self.page(before=9, take=3)
        self.assertTrue(older["more"])
        oldest = self.page(before=3, take=3)
        self.assertFalse(oldest["more"])
        # A client may already know a newer version while it catches up.
        added = self.page(after=13, version=older["version"], take=3)
        self.assertTrue(added["more_after"])
        tail = self.page(after=19, version=added["version"], take=3)
        self.assertFalse(tail["more_after"])
        ids = [m["id"] for p in (oldest, older, newest, added, tail) for m in p["items"]]
        self.assertEqual(ids, list(range(1, 24, 2)))
        exported = self.page(full=True, version=tail["version"])
        self.assertTrue(exported["full"])
        self.assertEqual([m["id"] for m in exported["items"]], ids)
        self.assertFalse(exported["more"])

    def test_idle_response_is_a_small_owner_bound_version(self):
        self.add(1, 3)
        first = self.page()
        token = first["version"]
        want = {"agent": "Alpha", "chat": 1, "same": True, "version": token}
        self.assertEqual(self.page(version=token, after=5), want)
        self.assertEqual(self.page(version=token), want)
        self.assertFalse(self.ws.state("Alpha", 3, "chat", version=token).get("same"))
        self.assertFalse(self.ws.state("Beta", 2, "chat", version=token).get("same"))
        self.ws.running["Alpha"] = {"step": 1, "chat": 1}
        changed = self.page(version=token, after=5)
        self.assertEqual(changed["items"], [])
        self.assertEqual(changed["running"]["Alpha"]["step"], 1)
        self.ws.running.clear()
        profiles = self.ws.config()
        profiles["Alpha"]["name"] = "新名字"
        self.ws.profiles.write_text(encode(profiles), encoding="utf-8")
        self.assertEqual(self.page(version=token)["agents"]["Alpha"]["name"], "新名字")

    def test_empty_chat_and_conversation_changes_refresh_the_list(self):
        empty = self.ws.state("Alpha", 0, "chat")
        version = empty["version"]
        self.assertTrue(self.ws.state("Alpha", 0, "chat", version=version)["same"])
        with self.ws.conn() as c:
            c.execute("UPDATE conversations SET title='改名' WHERE id=1")
            plan = c.execute("EXPLAIN QUERY PLAN SELECT * FROM conversations WHERE agent=? "
                             "ORDER BY updated DESC,id DESC", ("Alpha",)).fetchall()
        self.assertFalse(any("TEMP B-TREE" in row[3] for row in plan))
        fresh = self.ws.state("Alpha", 0, "chat", version=version)
        self.assertIn("改名", [row["title"] for row in fresh["chats"]])
        self.assertEqual(fresh["items"], [])

    def test_pagination_and_export_must_belong_to_the_selected_agent(self):
        self.add(1, 3)
        self.assertEqual(self.ws.state("Beta", 1, "chat")["items"], [])
        for query in (dict(full=True), dict(before=3), dict(after=1), dict(version="test")):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.ws.state("Beta", 1, "chat", **query)
        for query in (dict(before=1, after=3), dict(after=-1), dict(before=True), dict(take=0),
                      dict(before=1, full=True), dict(after=1, full=True), dict(full="0")):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.page(**query)
        with self.assertRaises(ValueError):
            self.ws.state("Alpha", 0, "chat", full=True)

    def test_changed_conversation_owner_invalidates_both_sidebars(self):
        versions = {a: self.ws.state(a, 0, "chat")["version"] for a in ("Beta", "Alpha")}
        with self.ws.conn() as c:
            c.execute("UPDATE conversations SET agent='Beta' WHERE id=3")
        for agent, token in versions.items():
            fresh = self.ws.state(agent, 0, "chat", version=token)
            self.assertFalse(fresh.get("same"))
            self.assertEqual(3 in [row["id"] for row in fresh["chats"]], agent == "Beta")

    def test_older_turn_updates_arrive_even_if_no_new_message_is_written(self):
        self.add(1, 4)
        with self.ws.conn() as c:
            c.executemany("""INSERT INTO private_turns(message,agent,chat,request_id,status)
                             VALUES(?,'Alpha',1,?,'failed')""", [(1, "a"), (3, "b")])
        initial = self.page(take=1)
        with self.ws.conn() as c:
            c.execute("UPDATE private_turns SET status='interrupted' WHERE chat=1")
        delta = self.page(after=7, take=1, version=initial["version"])
        self.assertEqual(delta["items"], [])
        self.assertTrue(delta["more_after"])
        rest = self.page(after=7, take=1, version=delta["version"])
        self.assertFalse(rest["more_after"])
        patches = delta["patches"] + rest["patches"]
        self.assertEqual(sorted(p["id"] for p in patches), [1, 3])
        self.assertTrue(all(p["turn"]["status"] == "interrupted" for p in patches))
        self.assertTrue(self.page(after=7, version=rest["version"])["same"])
