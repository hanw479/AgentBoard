"""S2's offline AP1 host. All facts, cards, identities and connections are synthetic."""
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ap_feed
import ap_jobs

REF = {"memory_id": 41, "rev": 2}
SUMMARY = "供能 3/3，校光 1/2，未点亮"
PRIVATE = "只有 A 持有的看法或私信"


class Host:
    actor = "我"
    is_host = True
    audience = ()
    method = "POST"
    now = 1704124790  # 2024-01-01 23:59:50 at UTC+8.

    def __init__(self):
        self.facts = {}
        self.resolutions = []
        self.blocked = set()
        self.early = set()
        self.cards = {m: dict(rev=1, model="same", emojis=["happy", "thinking"], note=PRIVATE)
                      for m in "ABC"}
        self.invitations = []
        self.add()

    def add(self, memory_id=41, rev=2, room=17, **changes):
        ref = dict(memory_id=memory_id, rev=rev)
        fact = dict(ref=ref, room=room, round=2, game_type="beacon",
                    body=SUMMARY, witnesses=["A", "B"], impression=PRIVATE,
                    score=4.9, other_topic=PRIVATE, bids=[PRIVATE])
        self.facts[memory_id] = {**fact, **changes}
        return ref

    def resolve(self, ref, audience):
        self.resolutions.append((dict(ref), tuple(audience)))
        fact = self.facts[ref["memory_id"]]
        if ref != fact["ref"]:
            raise ValueError(PRIVATE)
        if self.blocked.intersection(audience) or not set(audience) <= set(fact["witnesses"]):
            raise PermissionError(PRIVATE)
        return fact

    def auto_eligible(self, room):
        return room not in self.early

    def card(self, member):
        return self.cards.get(member)

    def local_day(self, now):
        return datetime.fromtimestamp(now, timezone(timedelta(hours=8))).date().isoformat()

    def propose(self, c, request):
        assert c.in_transaction
        self.invitations.append(request)
        return {"ok": True, "data": {"private": PRIVATE}}


class Harness(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "synthetic.sqlite3"
        self.c = self.connect()
        self.c.row_factory = sqlite3.Row
        self.addCleanup(self.c.close)
        self.host = Host()
        self.serial = 0
        with self.c:
            self.c.execute("BEGIN IMMEDIATE")
            ap_feed.initialize(self.c)

    def connect(self):
        c = sqlite3.connect(self.path, timeout=4)
        c.execute("PRAGMA foreign_keys=ON")
        return c

    @contextmanager
    def transaction(self):
        c = self.connect()
        try:
            with c:
                c.execute("BEGIN IMMEDIATE")
                yield c, self.host
        finally:
            c.close()

    def request(self, action, payload=None, **fields):
        self.serial += 1
        req = dict(action=action, payload={} if payload is None else payload)
        if action not in ("feed.list", "feed.detail", "automation.status"):
            req["request_id"] = f"test:{self.serial}"
        return dict(req, **fields)

    def send(self, request):
        with self.c:
            self.c.execute("BEGIN")
            return ap_feed.handle(self.c, self.host, request)

    def ok(self, result):
        self.assertTrue(result["ok"], result)
        return result["data"]

    def error(self, result, code):
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], code, result)
        self.assertNotIn(PRIVATE, json.dumps(result, ensure_ascii=False))

    def call(self, action, payload=None, **fields):
        return self.ok(self.send(self.request(action, payload, **fields)))

    def status(self, room=17):
        return self.call("automation.status", {"room": room})

    def configure(self, enabled=True, **values):
        return self.call("automation.configure", dict(enabled=enabled, **values),
                         expected_rev=self.status()["rev"])

    def confirm(self, ref=REF, *, ended=True):
        with self.c:
            self.c.execute("BEGIN IMMEDIATE")
            if ended:
                ap_feed.on_ended(self.c, self.host.facts[ref["memory_id"]]["room"])
            return ap_feed.on_confirmed(self.c, self.host, ref)

    def post(self, body="周五再来一局", **fields):
        return self.call("feed.post", {"body": body}, **fields)["id"]

    def reply(self, parent, body="我也来", **fields):
        return self.call("feed.reply", {"parent_id": parent, "body": body},
                         expected_rev=1, **fields)["id"]

    def detail(self, item, **fields):
        return self.call("feed.detail", dict(id=item, **fields))

    def step(self, model):
        return ap_jobs.step(self.transaction, model)

    def race(self, *requests):
        barrier = threading.Barrier(len(requests))

        def run(req):
            barrier.wait(5)
            with self.transaction() as (c, ctx):
                return ap_feed.handle(c, ctx, req)

        with ThreadPoolExecutor(len(requests)) as pool:
            return list(pool.map(run, requests))


class Feed(Harness):
    def test_host_can_keep_inactive_history_without_approving_distribution(self):
        self.configure()
        self.host.blocked.add("B")
        self.host.early.add(17)  # historical source without automatic eligibility
        self.assertEqual(self.ok(self.confirm()), {"scheduled": False, "duplicate": False})
        self.assertTrue(self.ok(self.confirm())["duplicate"])
        self.error(self.send(self.request("feed.post", {"body":"不要发"}, ref=REF)), "forbidden")
        self.assertEqual(self.status()["queued"], 0)
        self.assertEqual(self.call("feed.list")["items"], [])

    def test_manual_thread_pages_and_explicit_known_ids_only(self):
        self.host.card = self.host.resolve = None
        self.assertEqual(self.status()["mode"], "manual")
        root = self.post()
        child = self.reply(root)
        nested = self.reply(child, "那就这么定了")
        self.error(self.send(self.request("feed.reply", dict(parent_id=nested, body="太深"),
                                          expected_rev=1)), "limit")
        second = self.post("另一件事")
        first = self.call("feed.list", {"limit": 1})
        self.assertEqual([r["id"] for r in first["items"]], [second])
        self.assertTrue(first["more"])
        self.post("分页期间新发的")
        page = self.call("feed.list", dict(limit=1, before=first["before"]))
        self.assertEqual([r["id"] for r in page["items"]], [root])
        self.assertFalse(page["more"])
        detail = self.detail(root, limit=1)
        self.assertEqual(detail["post"]["author"], "我")
        self.assertEqual(detail["post"]["comments"], 2)
        self.assertEqual(detail["comments"][0]["id"], nested)
        self.assertEqual(detail["comments"][0]["depth"], 2)
        self.assertEqual(self.detail(root, before=detail["before"])["comments"][0]["id"], child)
        for bad in (True, 0, -1, 51, 1.1, "1"):
            self.error(self.send(self.request("feed.list", {"limit": bad})), "invalid")
        self.assertEqual(self.status()["queued"], 0)
        ap_feed.validate(self.c)

    def test_duplicate_receipt_two_tabs_and_concurrent_desired_likes(self):
        req = self.request("feed.post", {"body": "相同操作"})
        a, b = (self.ok(r) for r in self.race(req, req))
        self.assertEqual(a["id"], b["id"])
        self.assertEqual({a["replayed"], b["replayed"]}, {True, False})
        item = a["id"]
        self.error(self.send(dict(req, payload={"body": "改了参数"})), "duplicate")
        self.error(self.send(dict(req, action="feed.like", payload=dict(id=item, liked=True))),
                   "duplicate")
        results = self.race(*(self.request("feed.like", dict(id=item, liked=True),
                                          expected_rev=1) for _ in range(4)))
        for result in results:
            self.ok(result)
        self.assertEqual(self.detail(item)["post"]["likes"], 1)
        self.call("feed.like", dict(id=item, liked=False), expected_rev=1)
        self.assertFalse(self.detail(item)["post"]["liked"])
        self.assertEqual(self.detail(item)["post"]["likes"], 0)
        self.assertEqual(self.status()["queued"], 0)
        self.assertEqual(len(self.call("feed.list")["items"]), 1)
        ap_feed.validate(self.c)

    def test_no_poll_mutations_or_guest_entry_even_with_correct_receipt(self):
        post = self.request("feed.post", dict(body="作者只能来自宿主"))
        item = self.ok(self.send(post))["id"]
        self.host.method = "GET"
        changes = self.c.total_changes
        for _ in range(2):
            self.detail(item)
            self.status()
            self.call("feed.list")
        self.error(self.send(post), "forbidden")
        self.error(self.send(self.request("feed.read", {"id": item})), "forbidden")
        self.host.method = "POST"
        for actor in ("guest:1", "guest:2", "campaign", "C", "我"):
            self.host.actor, self.host.is_host = actor, False
            for req in (post, self.request("feed.list"), self.request("feed.detail", {"id": item}),
                        self.request("automation.status"), self.request("automation.resume")):
                self.error(self.send(req), "forbidden")
        self.assertEqual(self.c.total_changes, changes)

    def test_request_shape_and_untrusted_identity_are_rejected(self):
        for req in (None, [], {"action": "list"}, {"action": "feed.post", "payload": {"body": "x"}},
                    self.request("feed.post", {"body": "x"}, request_id=""),
                    self.request("feed.post", {"body": "x"}, request_id="e" * 129),
                    self.request("feed.post", {"body": "\x00"}),
                    self.request("feed.post", {"body": "\ud800"}),
                    self.request("feed.post", {"body": " "}),
                    self.request("feed.post", {"body": "x" * 1001}),
                    self.request("feed.post", {"body": "x"}, ref={"room": 17, "round": 1}),
                    self.request("feed.post", {"body": "x"}, ref=dict(REF, rev=True)),
                    self.request("feed.detail", {"id": True}),
                    self.request("feed.like", dict(id=1, liked=1), expected_rev=1),
                    self.request("feed.list", {"audience": ["A"]})):
            with self.subTest(req=req):
                self.error(self.send(req), "invalid")
        for key in ("witnesses", "actor", "audience", "author", "room", "summary", "emoji"):
            self.error(self.send(self.request("feed.post", {"body": "x", key: PRIVATE})), "invalid")
            self.error(self.send(self.request("feed.post", {"body": "x"}, **{key: PRIVATE})), "invalid")
        self.assertEqual(self.call("feed.list")["items"], [])

    def test_hide_and_delete_are_scoped_and_rollback_is_owned_by_caller(self):
        root = self.post()
        child = self.reply(root)
        self.reply(child)
        self.call("feed.hide", dict(id=child, hidden=True), expected_rev=1)
        self.assertEqual(self.detail(root)["comments"], [])
        self.assertEqual(self.detail(root)["post"]["comments"], 0)
        self.call("feed.hide", dict(id=child, hidden=False), expected_rev=1)
        self.assertEqual(len(self.detail(root)["comments"]), 2)
        self.error(self.send(self.request("feed.delete", {"id": root}, expected_rev=2)), "conflict")
        self.c.execute("BEGIN IMMEDIATE")
        self.ok(ap_feed.handle(self.c, self.host, self.request("feed.delete", {"id": root},
                                                              expected_rev=1)))
        self.assertTrue(self.c.in_transaction)
        self.c.rollback()
        self.assertEqual(self.detail(root)["post"]["id"], root)
        req = self.request("feed.delete", {"id": root}, expected_rev=1)
        results = self.race(req, dict(req, request_id="other-delete"))
        self.assertEqual(sum(r["ok"] for r in results), 1)
        self.assertEqual(self.call("feed.list")["items"], [])
        self.error(self.send(self.request("feed.detail", {"id": root})), "stale")
        self.error(self.send(self.request("feed.like", dict(id=child, liked=True),
                                          expected_rev=1)), "stale")
        ap_feed.validate(self.c)

    def test_live_scopes_no_copy_no_cross_source_or_cross_room_reply(self):
        self.host.audience = ("A",)
        root = self.post("见证人范围内", ref=REF)
        self.reply(root)
        self.assertEqual(self.detail(root)["post"]["ref"], REF)
        other = self.host.add(42, room=18)
        self.error(self.send(self.request("feed.reply", dict(parent_id=root, body="串局"),
                                          expected_rev=1, ref=other)), "forbidden")
        for group in (("B",), ("A", "B"), ("C",), ("A", "C")):
            self.host.audience = group
            self.assertEqual(self.call("feed.list")["items"], [])
            self.error(self.send(self.request("feed.detail", {"id": root})), "forbidden")
        self.error(self.send(self.request("feed.post", {"body": "x"}, ref=REF)), "forbidden")
        self.host.audience = ()
        self.assertEqual(self.detail(root)["post"]["comments"], 1)
        self.host.blocked.add("A")
        self.assertEqual(self.call("feed.list")["items"], [])
        self.host.blocked.clear()
        dumped = "\n".join(self.c.iterdump())
        self.assertNotIn(SUMMARY, dumped)
        self.assertNotIn(PRIVATE, dumped)
        self.assertEqual(dumped.count("见证人范围内"), 1)
        self.assertIn((REF, ("A",)), self.host.resolutions)
        ap_feed.validate(self.c, self.host)

    def test_invalid_facts_and_untrusted_witness_sets_never_become_sources(self):
        for bad in (dict(witnesses=["A"]), dict(witnesses=["A", "A"]),
                    dict(witnesses=["A", "我"]), dict(witnesses=["A", "B", ""]),
                    dict(game_type="wolf", round=2), dict(game_type="campaign"),
                    dict(kind="impression"), dict(source="room"), dict(body=""),
                    dict(round=True), dict(room=False), dict(settled=False)):
            with self.subTest(bad=bad):
                self.host.add(**bad)
                self.error(self.send(self.request("feed.post", {"body": "x"}, ref=REF)), "stale")
        self.host.add()
        self.host.resolve = lambda *args: dict(self.host.facts[41], ref=dict(REF, rev=3))
        self.error(self.send(self.request("feed.post", {"body": "x"}, ref=REF)), "stale")
        self.assertEqual(self.call("feed.list")["items"], [])

    def test_archive_checks_are_scoped_and_expire_at_the_end_of_one_read(self):
        self.host.audience = ("A",)
        for _ in range(5):
            self.post("A 范围的帖子", ref=REF)
        self.host.audience = ("B",)
        other = self.post("B 范围的帖子", ref=REF)
        self.host.audience = ()
        self.host.resolutions.clear()
        self.assertEqual(len(self.call("feed.list")["items"]), 6)
        self.assertEqual(self.host.resolutions, [(REF, ("B",)), (REF, ("A",))])
        self.host.blocked.add("A")
        self.assertEqual([r["id"] for r in self.call("feed.list")["items"]], [other])

    def test_filter_scope_before_pagination_and_never_return_excluded_ids(self):
        self.host.audience = ("A", "B")
        old = self.post("先前可见", ref=REF)
        self.host.audience = ("A",)
        hidden = self.post("只有 A 能看", ref=REF)
        self.host.audience = ("A", "B")
        fresh = self.post("后来可见", ref=REF)
        self.host.audience = ("B",)
        first = self.call("feed.list", {"limit": 1})
        self.assertEqual(first["before"], fresh)
        second = self.call("feed.list", dict(limit=1, before=first["before"]))
        self.assertEqual([x["id"] for x in second["items"]], [old])
        self.assertFalse(second["more"])
        self.host.audience = ("C",)
        empty = self.call("feed.list", {"limit": 1})
        self.assertFalse(empty["more"])
        self.assertIsNone(empty["before"])
        self.assertNotEqual(hidden, first["before"])

    def test_forgotten_refs_tombstoned_but_independent_human_post_survives(self):
        independent = self.post()
        linked = self.post("局后", ref=REF)
        self.reply(linked)
        self.host.add(rev=3)
        self.error(self.send(self.request("feed.detail", {"id": linked})), "stale")
        with self.c:
            ap_feed.on_revoked(self.c, REF)
            ap_feed.on_revoked(self.c, REF)
        self.host.add()
        self.error(self.send(self.request("feed.post", dict(body="旧版本"), ref=REF)), "stale")
        self.assertEqual([r["id"] for r in self.call("feed.list")["items"]], [independent])
        ap_feed.validate(self.c, self.host)

    def test_ignored_receipt_rolls_back_effect_not_outer_transaction(self):
        self.c.execute("""CREATE TEMP TRIGGER ignore_receipt BEFORE INSERT ON ap_feed_requests
                           BEGIN SELECT RAISE(IGNORE); END""")
        self.c.execute("BEGIN IMMEDIATE")
        ap_feed.on_ended(self.c, 77)
        req = self.request("feed.post", dict(body="不能残留"))
        self.error(ap_feed.handle(self.c, self.host, req), "internal")
        self.assertTrue(self.c.in_transaction)
        self.assertEqual(self.c.execute("SELECT room FROM ap_feed_ended").fetchone()[0], 77)
        self.assertEqual(self.call_without_commit("feed.list")["items"], [])
        self.c.rollback()

    def test_suppressed_mute_has_no_receipt_and_retry_works(self):
        req = self.request("feed.mute", {"member": "A", "muted": True})
        self.c.execute("""CREATE TEMP TRIGGER skip_mute BEFORE INSERT ON ap_feed_mutes
                          BEGIN SELECT RAISE(IGNORE); END""")
        self.error(self.send(req), "internal")
        self.c.execute("DROP TRIGGER skip_mute")
        self.assertFalse(self.ok(self.send(req))["replayed"])
        self.assertTrue(self.ok(self.send(req))["replayed"])
        self.assertEqual(self.call("feed.list")["muted"], ["A"])

    def test_ignored_revocation_does_not_acknowledge_or_partly_cancel(self):
        self.configure()
        self.confirm()
        self.c.execute("""CREATE TEMP TRIGGER skip_cancel BEFORE UPDATE ON ap_job_tasks
                          BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(ValueError), self.c:
            ap_feed.on_revoked(self.c, REF)
        self.assertEqual(self.status()["queued"], 1)
        self.assertEqual(self.c.execute("SELECT revoked FROM ap_feed_refs").fetchone()[0], 0)
        self.c.execute("DROP TRIGGER skip_cancel")
        self.c.execute("""CREATE TEMP TRIGGER skip_revoke BEFORE UPDATE ON ap_feed_refs
                          BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(ValueError), self.c:
            ap_feed.on_room_deleted(self.c, 17)
        self.assertEqual(self.c.execute("SELECT removed FROM ap_feed_ended").fetchone()[0], 0)
        self.assertEqual(self.status()["queued"], 1)

    def test_sqlite_rolls_back_entire_mutation_and_no_automated_restart_on_error(self):
        self.c.execute("""CREATE TEMP TRIGGER abort_write BEFORE INSERT ON ap_feed_requests
                          BEGIN SELECT RAISE(ROLLBACK,'synthetic database failure'); END""")
        request = self.request("feed.post", {"body": "没有回执就不能保留"})
        self.error(self.send(request), "internal")
        self.assertFalse(self.c.in_transaction)
        self.assertEqual(self.call("feed.list")["items"], [])
        self.c.execute("DROP TRIGGER abort_write")
        self.configure()
        self.c.execute("""CREATE TEMP TRIGGER skip_pause BEFORE UPDATE ON ap_job_config
                          BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(ValueError), self.c:
            ap_feed.initialize(self.c)

    def test_corrupt_scope_blocks_live_projection(self):
        self.post()
        with self.c:
            self.c.execute("""UPDATE ap_feed_items SET audience='["A","A"]'""")
        self.error(self.send(self.request("feed.list")), "invalid")

    def call_without_commit(self, action):
        return self.ok(ap_feed.handle(self.c, self.host, self.request(action)))


class Restore(Harness):
    def test_legacy_partial_and_transactional_initialization(self):
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.execute("PRAGMA query_only=ON")
        ap_feed.validate(c)
        c.execute("PRAGMA query_only=OFF")
        self.assertEqual(c.execute("SELECT count(*) FROM sqlite_master").fetchone()[0], 0)
        c.execute("BEGIN IMMEDIATE")
        ap_feed.initialize(c)
        actual = {r[0] for r in c.execute("""SELECT name FROM sqlite_master
                    WHERE type='table' AND name NOT LIKE 'sqlite_%'""")}
        self.assertEqual(actual, set(ap_feed.ALL_TABLES))
        self.assertTrue(c.in_transaction)
        c.rollback()
        self.assertFalse(c.execute("SELECT 1 FROM sqlite_master").fetchone())
        c.execute("CREATE TABLE ap_feed_items(id INTEGER PRIMARY KEY)")
        with self.assertRaises(ValueError):
            ap_feed.validate(c)

    def test_restore_rejects_altered_sources_threads_receipts_and_constraints(self):
        self.configure()
        self.confirm()
        root = self.post("同源", ref=REF)
        self.reply(root)
        self.post()
        self.call("feed.mute", {"member": "C", "muted": True})
        self.c.execute("PRAGMA query_only=ON")
        try:
            ap_feed.validate(self.c, self.host)
        finally:
            self.c.execute("PRAGMA query_only=OFF")
        for sql in ("DROP INDEX ap_job_running", "DROP INDEX ap_feed_active",
                    "UPDATE ap_feed_items SET root_id=3 WHERE id=2",
                    "UPDATE ap_feed_items SET audience='[\"A\"]' WHERE id=2",
                    "UPDATE ap_feed_items SET author='B' WHERE id=1",
                    "UPDATE ap_feed_refs SET auto_scope='[\"C\"]'",
                    "UPDATE ap_feed_refs SET witnesses='[\"A\",\"C\"]'",
                    "UPDATE ap_feed_refs SET proof=printf('%064d',1)",
                    "UPDATE ap_feed_refs SET round_no=1", "UPDATE ap_feed_ended SET removed=1",
                    "UPDATE ap_feed_requests SET signature='missing'",
                    "DELETE FROM ap_feed_requests WHERE action='feed.reply'",
                    "UPDATE ap_job_tasks SET version=3 WHERE state='queued'",
                    "UPDATE ap_job_config SET enabled=0", "DELETE FROM ap_job_config",
                    "CREATE TRIGGER bogus BEFORE UPDATE ON ap_feed_refs BEGIN SELECT 1; END"):
            with self.subTest(sql=sql):
                self.c.execute("BEGIN IMMEDIATE")
                try:
                    self.c.execute(sql)
                    with self.assertRaises(ValueError):
                        ap_feed.validate(self.c, self.host)
                finally:
                    self.c.rollback()
        ap_feed.validate(self.c, self.host)

    def test_busy_write_returns_safe_error_and_does_not_reserve_request(self):
        req = self.request("feed.post", {"body": "锁释放后只写一次"})
        self.c.execute("PRAGMA busy_timeout=0")
        with self.transaction():
            self.error(ap_feed.handle(self.c, self.host, req), "busy")
        self.assertFalse(self.ok(self.send(req))["replayed"])
        self.assertTrue(self.ok(self.send(req))["replayed"])
        self.assertEqual(len(self.call("feed.list")["items"]), 1)

    def test_witness_ids_keep_case_numeric_prefix_and_unicode(self):
        member = "guest:" + "同桌" * 130 + "👨‍🍳"
        witnesses = ["a", "A", "01", "1", "同桌🌟", member]
        self.host.add(witnesses=witnesses)
        self.host.audience = ("a", "01", "同桌🌟", member)
        first = self.post("原来的范围", ref=REF)
        self.host.audience = ("A", "1")
        second = self.post("同来源的新范围", ref=REF)
        self.assertEqual([r["id"] for r in self.call("feed.list")["items"]], [second])
        self.host.audience = ("同桌🌟",)
        self.assertEqual([r["id"] for r in self.call("feed.list")["items"]], [first])
        self.host.audience = (member,)
        self.assertEqual([r["id"] for r in self.call("feed.list")["items"]], [first])
        self.host.audience = ("A", "01")
        self.assertEqual(self.call("feed.list")["items"], [])
        self.host.audience = ()
        ap_feed.validate(self.c, self.host)


if __name__ == "__main__":
    unittest.main()
