"""AP1 synthetic host. No real workspaces, models, discussion workers or guest sessions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

import ap_actions as ap


REF = {"memory_id": 41, "rev": 2}
BODY = "供能 3/3，校光 1/2，未点亮"
PRIVATE = "仅 A 可见的个人判断"
MEMBER = {"kind": "member", "id": "A"}


class Host:
    actor = "我"
    is_host = True
    audience = ()
    method = "POST"
    now = 1_800_000_000

    def __init__(self):
        self.event = dict(ref=REF.copy(), room=17, round=2, game_type="beacon",
                          body=BODY, witnesses=["A", "B"])
        self.team = {k: dict(id=k, name="同伴", enabled=True, model="shared", opinion=PRIVATE)
                     for k in "ABCDEFG"}
        self.sizes = {"beacon": [2, 3, 4, 5, 6], "millions": [3, 4, 5], "wolf": [6, 9]}
        self.options = {"beacon": {}, "millions": {"no_repeat": [False, True]},
                        "wolf": {"win": ["屠边", "屠城"], "sheriff": [True, False]}}
        self.original = dict(host=False, guests=0, options={})
        self.limits = dict(active=False, online_guests=0, current=17)
        self.new_game = dict(current=17, game_type="beacon", seats=[{"agent": "A"}, {"agent": "B"}],
                             options={})
        self.online = set()
        self.silenced = set()
        self.allowed_hosts = set(self.team)
        self.audiences = []
        self.opened = []
        self.fail_open = False
        self.forbid_group = False

    def directory(self):
        return list(self.team.values())

    def resolve(self, ref, audience):
        self.audiences.append(list(audience))
        if not self.event or self.event["ref"] != ref:
            raise ValueError(PRIVATE)
        if not set(audience) <= set(self.event["witnesses"]) or (self.forbid_group and len(audience) > 1):
            raise PermissionError(PRIVATE)
        return deepcopy(self.event)

    def can_interview(self, ref, host, members, question):
        return (host is None or host in self.allowed_hosts) and PRIVATE not in question

    def latest_topic(self, c):
        row = c.execute("SELECT id,status,roster,mode FROM test_topics ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            topic = {"id": row[0], "status": row[1]}
            if row[2]:
                topic.update(roster=json.loads(row[2]), members=json.loads(row[2]), mode=row[3])
            return topic
        return None

    def open_topic(self, c, command):
        self.opened.append(command)
        topic = c.execute("INSERT INTO test_topics(status,roster,mode) VALUES('active',?,?)",
                          (json.dumps(command["members"]), command["mode"])).lastrowid
        if self.fail_open:
            raise RuntimeError(PRIVATE)
        return {"topic": topic}

    def muted(self, agent):
        return agent in self.silenced

    def game_rules(self, game_type):
        return dict(sizes=self.sizes[game_type], players=list(self.team), options=self.options[game_type])

    def original_table(self, ref):
        return self.original.copy()

    def lobby(self):
        return self.limits.copy()

    def guest_ready(self, key):
        return key in self.online

    def room_matches(self, c, room_id):
        row = c.execute("SELECT kind,plan FROM test_rooms WHERE id=?", (room_id,)).fetchone()
        return bool(row and tuple(row) == (self.new_game["game_type"], self.plan()))

    def plan(self):
        # Nothing from a real guest session is needed even in the synthetic new room.
        seats = ["guest" if isinstance(s, str) else s for s in self.new_game["seats"]]
        return json.dumps([seats, self.new_game["options"]], sort_keys=True)


def setup(c):
    c.execute("BEGIN IMMEDIATE")
    ap.initialize(c)
    c.execute("CREATE TABLE test_topics(id INTEGER PRIMARY KEY, status TEXT, roster TEXT, mode TEXT)")
    c.execute("CREATE TABLE test_rooms(id INTEGER PRIMARY KEY, kind TEXT, plan TEXT)")
    c.execute("INSERT INTO test_rooms VALUES(17, 'beacon', NULL)")
    c.commit()


def confirm(c, ctx, invite, key="confirm-1", fail=""):
    """S5's Games.change(new) hook, within the *same* transaction as the ordinary INSERT."""
    args = (c, ctx, invite["id"], invite["rev"], key)
    with c:
        c.execute("BEGIN IMMEDIATE")
        replay = ap.preflight(*args)
        if replay is not None:
            return replay
        plan = "wrong" if fail == "wrong_table" else ctx.plan()
        room = c.execute("INSERT INTO test_rooms(kind,plan) VALUES(?,?)", (ctx.new_game["game_type"], plan)).lastrowid
        if fail == "insert":
            raise RuntimeError("模拟落库后故障")
        if fail == "offline":
            ctx.online.clear()
        receipt = ap.consume(*args, room)
        if fail == "consume":
            raise RuntimeError("模拟事务提交前故障")
    return receipt


class Actions(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.row_factory = sqlite3.Row
        setup(self.c)
        self.ctx = Host()
        self.serial = 0

    def call(self, action, *, key=None, ref=None, rev=None, payload=None, code=None):
        self.serial += 1
        request = {"action": action, "payload": {} if payload is None else payload}
        read = action in ("invite.list", "interview.list", "invite.prefill")
        if not read or key is not None:
            request["request_id"] = key if key is not None else f"request-{self.serial}"
        if ref is not None or action in ("invite.propose", "interview.prepare"):
            request["ref"] = REF.copy() if ref is None else ref
        if rev is not None:
            request["expected_rev"] = rev
        with self.c:
            self.c.execute("BEGIN" if read else "BEGIN IMMEDIATE")
            reply = ap.handle(self.c, self.ctx, request)
            self.assertTrue(self.c.in_transaction)
        self.assertNotIn(PRIVATE, json.dumps(reply, ensure_ascii=False))
        if code is None:
            self.assertTrue(reply["ok"], reply)
            return reply["data"]
        self.assertFalse(reply["ok"], reply)
        self.assertEqual(reply["error"]["code"], code, reply)
        self.assertTrue(reply["error"]["message"])
        return reply["error"]

    def update(self, action, item, *, extra=None, **kwargs):
        return self.call(action, rev=item["rev"], payload={"id": item["id"], **(extra or {})}, **kwargs)

    def accepted(self, **payload):
        item = self.call("invite.propose", payload=payload)
        return self.update("invite.accept", item)

    def test_quick_interview_and_explicit_host_use_card_ids(self):
        draft = self.call("interview.prepare", key="quick")
        self.assertEqual(draft, self.call("interview.prepare", key="quick"))
        self.assertEqual((draft["members"], draft["host"], draft["mode"]), (["A", "B"], "A", "handoff"))
        self.assertEqual(draft["interviewees"], ["B"])
        self.assertIn("interview.start", draft["actions"])
        self.assertEqual(self.ctx.opened, [])
        self.call("interview.prepare", payload={"host": "shared"}, code="forbidden")
        self.call("interview.prepare", payload={"host": "C"}, code="forbidden")
        self.call("interview.prepare", payload={"interviewees": ["C"]}, code="forbidden")
        self.call("interview.prepare", payload={"question": PRIVATE}, code="forbidden")
        other = self.call("interview.prepare", payload=dict(host="B", interviewees=["A"], question="下一轮怎么配合？"))
        self.assertEqual(other["members"], ["B", "A"])
        self.ctx.allowed_hosts.remove("B")
        self.update("interview.start", other, code="forbidden")
        self.assertFalse(self.ctx.opened)
        self.ctx.forbid_group = True
        self.update("interview.start", draft, code="forbidden")
        self.assertIn(["A", "B"], self.ctx.audiences)

    def test_directory_ids_and_request_keys_have_separate_rules(self):
        peer = "guest:" + "友" * 257 + "🧑‍🚀"
        self.ctx.team[peer] = dict(self.ctx.team["B"], id=peer)
        self.ctx.event["witnesses"] = ["A", peer]
        draft = self.call("interview.prepare", key="go")
        self.assertEqual(draft["members"], ["A", peer])
        self.assertEqual(self.call("interview.prepare", key="go"), draft)
        self.call("interview.prepare", key="g" * 129, code="invalid")
        self.call("interview.prepare", key=peer, code="invalid")
        for invalid in ["", "我", " a", "id\x00", "id\ud800"]:
            with self.subTest(invalid=invalid):
                self.call("interview.prepare", payload={"members": ["A", invalid]}, code="invalid")
        self.update("interview.start", draft)
        self.assertEqual(self.ctx.opened[0]["members"], ["A", peer])

    def test_group_sizes_and_explicit_subset(self):
        self.ctx.team["B"]["enabled"] = False
        self.call("interview.prepare", code="too_few")
        self.ctx.team["B"]["enabled"] = True
        self.ctx.event["witnesses"] = list("ABCDEFG")
        self.call("interview.prepare", code="choose_subset")
        self.call("interview.prepare", payload=dict(members=["A"]), code="too_few")
        self.call("interview.prepare", payload=dict(members=list("ABCDEFG")), code="choose_subset")
        self.call("interview.prepare", payload=dict(members=["A", "A"]), code="invalid")
        draft = self.call("interview.prepare", payload=dict(members=list("GFEDCB"), mode="free"))
        self.assertEqual(draft["members"], list("GFEDCB"))
        self.update("interview.start", draft)
        self.assertEqual(self.ctx.opened[0]["members"], list("GFEDCB"))
        self.assertEqual(self.ctx.opened[0]["mode"], "free")

    def test_owner_question_is_explicit_and_facts_are_not_user_speech(self):
        data = dict(host=None, members=["B","A"], guest="A", question="哪项最难？")
        draft = self.call("interview.prepare", payload=data)
        self.assertIsNone(draft["host"])
        self.assertEqual(draft["interviewees"], ["B", "A"])
        self.call("interview.prepare", payload=dict(data, guest="C"), code="forbidden")
        self.call("interview.prepare", payload=dict(data, host="A"), code="forbidden")
        self.call("interview.prepare", payload=dict(data, members=["A"]), code="too_few")
        self.call("interview.prepare", payload=dict(data, question=PRIVATE), code="forbidden")
        brief = self.call("interview.prepare", payload=dict(host=None, question=""))
        self.assertEqual(brief["question"], "")
        self.update("interview.start", draft)
        command, = self.ctx.opened
        self.assertNotIn("text", command)
        self.assertIsNone(command["host"])
        self.assertEqual((command["guest"], command["question"], command["ref"]), ("A", "哪项最难？", REF))
        self.assertNotIn(BODY, json.dumps(command, ensure_ascii=False))
        ap.validate(self.c)

    def test_current_table_authorization_can_replace_a_card_without_showing_the_old_reason(self):
        item = self.accepted()
        self.ctx.new_game.update(game_type="millions", seats=[None, {"agent":"A"}, {"agent":"C"}])
        self.cannot_confirm(item, "selection_changed")
        self.ctx.confirmed_config = dict(game_type="millions", members=["A","C"], host=True, guests=0, options={})
        self.ctx.silenced.add("C")
        self.cannot_confirm(item, "muted")
        self.ctx.silenced.clear()
        self.ctx.confirmed_config.update(members=["C", "D"])
        self.cannot_confirm(item, "forbidden")
        self.ctx.confirmed_config.update(members=["A", "C"])
        self.assertEqual(confirm(self.c, self.ctx, item), {"room_id": 18})
        self.assertNotIn(["C"], self.ctx.audiences)
        self.assertNotIn(BODY, self.c.execute("SELECT plan FROM test_rooms WHERE id=18").fetchone()[0])
        ap.validate(self.c)

    def test_only_an_invited_member_can_decline_a_pending_proposal(self):
        item = self.call("invite.propose")
        self.ctx.actor = {"kind":"member", "id":"C"}
        self.assertIsNone(ap.pending_offer(self.c, self.ctx, REF))
        self.update("invite.decline", item, code="forbidden")
        self.ctx.actor = MEMBER
        self.assertEqual(ap.pending_offer(self.c, self.ctx, REF),
                         dict(id=item["id"], rev=item["rev"], game_type="beacon"))
        self.assertEqual(self.update("invite.decline", item)["status"], "declined")
        self.assertIsNone(ap.pending_offer(self.c, self.ctx, REF))
        self.ctx.actor = "我"
        self.update("invite.accept", item, code="declined")

    def test_member_ids_are_not_guest_session_keys(self):
        self.ctx.team["guest:stable"] = dict(id="guest:stable", enabled=True)
        self.ctx.event["witnesses"] = ["A", "guest:stable"]
        item = self.accepted()
        self.ctx.new_game["seats"][1] = {"agent":"guest:stable"}
        self.assertEqual(confirm(self.c, self.ctx, item), {"room_id":18})

    def test_paused_or_active_topic_never_overwritten_then_one_native_start(self):
        self.c.execute("INSERT INTO test_topics(id,status) VALUES(9, 'paused')")
        self.c.commit()
        draft = self.call("interview.prepare", payload=dict(question="怎么分工？"))
        self.assertNotIn("interview.start", draft["actions"])
        self.assertEqual(draft["blockers"][0]["code"], "topic_busy")
        later = self.update("interview.defer", draft)
        self.assertEqual(later["status"], "deferred")
        for status in ("paused", "active"):
            with self.c:
                self.c.execute("UPDATE test_topics SET status=?", (status,))
            self.update("interview.start", later, key="open", code="topic_busy")
            self.assertEqual(self.call("interview.list")["items"][0]["id"], draft["id"])
        self.assertFalse(self.ctx.opened)
        with self.c:
            self.c.execute("UPDATE test_topics SET status='ended'")
        self.update("interview.start", draft, code="stale")
        start = dict(key="open", extra={"mode": "free"})
        result = self.update("interview.start", later, **start)
        self.assertEqual(result["topic_id"], 10)
        self.assertEqual(result, self.update("interview.start", later, **start))
        self.update("interview.start", later, key="open", code="duplicate")
        self.update("interview.start", result, code="duplicate")
        self.assertEqual(len(self.ctx.opened), 1)
        command = self.ctx.opened[0]
        self.assertEqual((command["action"], command["topic"], command["mode"]), ("send", 0, "free"))
        self.assertEqual(command["members"], ["A", "B"])
        self.assertEqual(command["question"], "怎么分工？")
        self.assertEqual(command["ref"], REF)
        self.assertNotIn(BODY, json.dumps(command, ensure_ascii=False))
        self.assertNotIn(PRIVATE, json.dumps(command, ensure_ascii=False))
        ap.validate(self.c)

    def test_interview_callback_failure_rolls_back_even_when_api_error_is_handled(self):
        draft = self.call("interview.prepare")
        self.ctx.fail_open = True
        self.update("interview.start", draft, key="open", code="unavailable")
        self.assertIsNone(self.ctx.latest_topic(self.c))
        self.ctx.fail_open = False
        self.assertEqual(self.update("interview.start", draft, key="open")["topic_id"], 1)

    def test_host_cannot_widen_audience_or_change_mode_after_authorization(self):
        self.ctx.event.update(witnesses=("A", "B"))
        draft = self.call("interview.prepare")
        native = self.ctx.open_topic

        def widen(c, command):
            command["members"].append("C")
            return native(c, command)

        self.ctx.open_topic = widen
        self.update("interview.start", draft, code="unavailable")
        self.assertIsNone(self.ctx.latest_topic(self.c))
        self.ctx.open_topic = lambda c, command: native(c, dict(command, mode="free"))
        self.update("interview.start", draft, code="unavailable")
        self.assertIsNone(self.ctx.latest_topic(self.c))
        self.ctx.open_topic = native
        self.update("interview.start", draft)
        self.assertEqual(self.ctx.latest_topic(self.c)["roster"], ["A", "B"])

    def test_receipt_failure_rolls_back_only_the_current_action(self):
        self.c.execute("BEGIN IMMEDIATE")
        self.c.execute("INSERT INTO test_topics(id,status) VALUES(4,'ended')")
        self.c.execute("""CREATE TRIGGER ignore_head BEFORE UPDATE ON ap_action_drafts
                          BEGIN SELECT RAISE(IGNORE); END""")
        req = dict(action="interview.prepare", request_id="savepoint", ref=REF)
        self.assertEqual(ap.handle(self.c, self.ctx, req)["error"]["code"], "storage")
        self.assertTrue(self.c.in_transaction)
        self.assertEqual(self.ctx.latest_topic(self.c)["id"], 4)
        for table in ("ap_action_drafts", "ap_action_requests"):
            self.assertEqual(self.c.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.c.execute("DROP TRIGGER ignore_head")
        draft = ap.handle(self.c, self.ctx, req)["data"]
        self.c.commit()
        self.c.execute("""CREATE TRIGGER ignore_start BEFORE INSERT ON ap_action_requests
                          BEGIN SELECT RAISE(IGNORE); END""")
        self.update("interview.start", draft, key="retry", code="storage")
        self.assertEqual(self.ctx.latest_topic(self.c), {"id": 4, "status": "ended"})
        self.c.execute("DROP TRIGGER ignore_start")
        self.assertEqual(self.update("interview.start", draft, key="retry")["topic_id"], 5)
        ap.validate(self.c)

    def test_sqlite_forced_rollback_does_not_create_a_new_transaction(self):
        self.c.execute("""CREATE TRIGGER abort_receipt BEFORE INSERT ON ap_action_requests
                          BEGIN SELECT RAISE(ROLLBACK,'forced'); END""")
        self.c.execute("BEGIN IMMEDIATE")
        request = dict(action="interview.prepare", request_id="retry", ref=REF)
        self.assertEqual(ap.handle(self.c, self.ctx, request)["error"]["code"], "storage")
        self.assertFalse(self.c.in_transaction)
        self.c.execute("DROP TRIGGER abort_receipt")
        self.assertFalse(self.call("interview.list")["items"])
        self.assertEqual(self.call("interview.prepare", key="retry")["rev"], 1)

    def test_public_game_kinds_and_authorized_settings_only(self):
        self.ctx.event.update(game_type="wolf", body="已结束，启用警长竞选。")
        self.call("interview.prepare", code="invalid_source")  # A wolf game has no round 2 event.
        self.ctx.event.update(round=1, witnesses=list("ABCDEF"))
        self.ctx.original["options"] = {"sheriff": True, "win": "屠边"}
        item = self.call("invite.propose")
        self.assertEqual(item["config"]["options"], self.ctx.original["options"])
        self.ctx.options["wolf"]["win"] = ["屠城"]
        held = self.update("invite.accept", item)
        self.assertEqual(held["blockers"][0]["code"], "rules_changed")
        self.cannot_confirm(held, "rules_changed")
        for option in ({"role": "村民"}, {"win": PRIVATE}, {"sheriff": 1}, {"private": PRIVATE}):
            code = "rules_changed" if "win" in option else "invalid"
            self.call("invite.propose", payload={"options": option}, code=code)
        self.ctx.event.update(game_type="millions", body="本轮无人获聘。")
        draft = self.call("interview.prepare")
        self.assertEqual(draft["reason"], "本轮无人获聘。")
        self.ctx.event.update(bid=PRIVATE, impression=PRIVATE)
        self.assertEqual(self.call("interview.prepare")["reason"], "本轮无人获聘。")
        for change in (dict(kind="impression"), dict(writer="agent"), dict(source="room"),
                       dict(owner="A"), dict(peer="B"),
                       dict(confirmed=False), dict(settled=False)):
            self.ctx.event.update(change)
            self.call("interview.prepare", code="invalid_source")
            self.ctx.event.pop(next(iter(change)))
        self.assertNotIn(PRIVATE, " ".join(self.c.iterdump()))

    def test_paging_filters_before_limit_and_does_not_leak_to_other_members(self):
        visible = self.call("invite.propose", payload={"members": ["A", "C"]})
        for other in "DEF":
            self.call("invite.propose", payload={"members": ["A", other]})
        first = self.call("invite.list", payload={"limit": 2})
        second = self.call("invite.list", payload={"limit": 2, "before": first["items"][-1]["id"]})
        self.assertTrue(first["more"])
        self.assertFalse(second["more"])
        self.assertEqual([i["id"] for i in first["items"] + second["items"]], [4, 3, 2, 1])
        self.ctx.actor = {"kind": "member", "id": "C"}
        page = self.call("invite.list", payload={"limit": 1})
        self.assertFalse(page["more"])
        self.assertEqual([i["id"] for i in page["items"]], [visible["id"]])
        self.assertNotIn(BODY, json.dumps(page, ensure_ascii=False))
        self.call("invite.list", payload={"limit": True}, code="invalid")
        self.call("invite.list", payload={"before": 0}, code="invalid")

    def test_forget_and_changed_revision_or_same_rev_replacement_hide_live_content(self):
        draft = self.call("interview.prepare", key="prepare", payload={"question": "这次怎么改？"})
        invite = self.accepted()
        for event in (dict(self.ctx.event, ref=dict(REF, rev=3)), dict(self.ctx.event, body="被替换"), None):
            self.ctx.event = event
            self.update("interview.start", draft, code="invalid_source")
            self.call("interview.prepare", key="prepare", payload={"question": "这次怎么改？"}, code="invalid_source")
            self.update("invite.prefill", invite, code="invalid_source")
            for action in ("interview.list", "invite.list"):
                item = self.call(action)["items"][0]
                self.assertEqual(item["status"], "invalid")
                self.assertEqual(item["actions"], [])
                self.assertFalse({"ref", "reason", "config", "question", "members"} & item.keys())
            with self.assertRaises(ap.ActionError) as error:
                confirm(self.c, self.ctx, invite)
            self.assertEqual(error.exception.code, "invalid_source")
        self.assertFalse(self.ctx.opened)
        ap.validate(self.c)  # Deleted sources may legitimately outlive their references.

    def test_no_untrusted_fields_or_management_by_guests_campaigns_or_models(self):
        for actor in ("guest", "campaign", "A", None, {"kind": "member", "id": "A", "owner": True}):
            self.ctx.actor = actor
            self.call("invite.list", code="forbidden")
            self.call("interview.prepare", code="forbidden")
        self.ctx.actor = MEMBER
        self.call("invite.accept", payload={"id": 1}, rev=1, code="forbidden")
        self.call("interview.prepare", code="forbidden")
        self.ctx.actor = "我"
        for action in ("interview.prepare", "invite.propose"):
            self.call(action, payload={"body": float("nan")}, code="invalid")
            self.call(action, payload={"body": "\ud800"}, code="invalid")
            for key in ("witnesses", "body", "owner", "actor", "reason", "room", "round", "guest_token"):
                self.call(action, payload={key: PRIVATE}, code="invalid")
            for ref in ({"room": 17, "round": 2}, dict(REF, rev=True), dict(REF, memory_id=0)):
                self.call(action, ref=ref, code="invalid")
        self.ctx.event["witnesses"] = ["A", "A"]
        self.call("interview.prepare", code="invalid_source")
        self.ctx.event["witnesses"] = ["A"]
        self.call("invite.propose", code="invalid_source")


    def test_owner_duplicate_uses_active_configuration_not_deadline_order_or_request(self):
        self.ctx.original.update(host=True)
        proposal = self.call("invite.propose", key="owner")
        self.assertEqual(self.call("invite.propose", key="owner"), proposal)
        self.call("invite.propose", key="owner", payload={"host": False}, code="duplicate")
        reordered = dict(host=True, members=["B", "A"], expires_at=self.ctx.now + 1)
        self.call("invite.propose", payload=reordered, code="duplicate")
        later = self.update("invite.defer", proposal)
        self.call("invite.propose", code="duplicate")
        accepted = self.update("invite.accept", later)
        self.call("invite.propose", code="duplicate")
        self.assertEqual(len(self.call("invite.list")["items"]), 1)
        self.assertEqual(self.c.execute("SELECT count(*) FROM ap_action_requests").fetchone()[0], 3)
        self.update("invite.revoke", accepted)
        self.call("invite.propose", payload=reordered)
        self.ctx.now += 1
        fresh = self.call("invite.propose")
        self.assertNotEqual(fresh["id"], proposal["id"])
        self.assertEqual(self.call("invite.propose", key="owner")["blockers"][0]["code"], "stale")
        ap.validate(self.c)

    def test_owner_may_change_config_or_source_and_can_invite_again_after_playing(self):
        item = self.accepted()
        for config in (dict(members=["A", "C"]), dict(guests=1), dict(host=True),
                       dict(host=True, game_type="millions"),
                       dict(host=True, game_type="millions", options={"no_repeat": True})):
            self.assertEqual(self.call("invite.propose", payload=config)["status"], "pending")
        confirm(self.c, self.ctx, item)
        self.assertEqual(self.call("invite.propose")["status"], "pending")
        for other in (dict(REF, rev=3), dict(REF, memory_id=42)):
            self.ctx.event.update(ref=other)
            self.assertEqual(self.call("invite.propose", ref=other)["status"], "pending")
        ap.validate(self.c)

    def test_member_may_suggest_only_a_game_with_the_original_admitted_audience(self):
        self.ctx.actor = MEMBER
        self.ctx.event.update(game_type="millions")
        self.ctx.original.update(host=True, guests=1, options={"no_repeat": True})
        for extra in (dict(members=["A", "C"]), dict(host=False), dict(options={}),
                      dict(guests=1), dict(expires_at=self.ctx.now+1), dict(reason=PRIVATE)):
            self.call("invite.propose", payload=dict(extra, member="A", game_type="beacon"), code="forbidden")
            self.call("invite.propose", payload=extra, code="forbidden")
        self.call("invite.propose", payload={"game_type": "beacon"}, code="forbidden")
        for bad in ("unknown", None, False, ["wolf"]):
            self.call("invite.propose", payload=dict(member="A", game_type=bad), code="invalid")
        self.call("invite.propose", payload=dict(member="A", game_type="wolf"), code="size_changed")
        self.assertFalse(self.call("invite.list")["items"])
        payload = dict(member="A", game_type="beacon")
        self.ctx.forbid_group = True
        self.call("invite.propose", payload=payload, code="forbidden")
        self.ctx.forbid_group = False
        item = self.call("invite.propose", key="suggest", payload=payload)
        self.assertEqual(self.call("invite.propose", key="suggest", payload=payload), item)
        self.assertEqual(item["config"], dict(game_type="beacon", members=["A","B"], host=True, guests=1, options={}))
        self.call("invite.propose", payload={"member": "A"}, code="limit")
        self.assertNotIn(PRIVATE, " ".join(self.c.iterdump()))
        ap.validate(self.c)

    def test_member_same_game_preserves_public_switches_and_rechecks_target_admission(self):
        self.ctx.actor = MEMBER
        self.ctx.event.update(game_type="wolf", round=1, witnesses=list("ABCDEF"))
        original = dict(host=False, guests=0, options={"sheriff": True, "win": "屠边"})
        self.ctx.original = original
        self.ctx.team["F"]["enabled"] = False
        payload = dict(member="A", game_type="wolf")
        self.call("invite.propose", payload=payload, code="member_disabled")
        self.ctx.team["F"]["enabled"] = True
        item = self.call("invite.propose", payload=payload)
        self.assertEqual(item["config"], dict(original, game_type="wolf", members=list("ABCDEF")))

    def test_member_game_change_uses_target_sizes_without_inventing_people(self):
        self.ctx.actor = MEMBER
        self.ctx.original.update(host=True, guests=1)
        for room, game, seats in ((18, "millions", "AB"), (19, "wolf", "ABCD")):
            ref = dict(REF, memory_id=room)
            self.ctx.event.update(room=room, ref=ref, witnesses=list(seats))
            item = self.call("invite.propose", ref=ref, payload=dict(member="A", game_type=game))
            self.assertEqual(item["config"], dict(game_type=game, options={}, host=True,
                                                   guests=1, members=list(seats)))
            self.assertEqual(item["actions"], [])
        ap.validate(self.c)

    def test_s2_envelope_needs_trusted_binding_and_ignores_unrelated_context(self):
        # ap_jobs supplies the author to a PRIVATE callback, not to the browser.
        proposal = dict(action="invite.propose", key="ap-s2:3", ref=REF, payload={"member": "A"})
        self.call(**proposal, code="forbidden")
        self.ctx.actor = MEMBER
        self.ctx.audience = ("A",)
        self.call("invite.propose", payload={"member": "B"}, code="forbidden")
        self.ctx.event.update(impression=PRIVATE, bids=[PRIVATE], score=4.9, other_topic=PRIVATE)
        result = self.call(**proposal)
        self.assertEqual(result["initiator"], MEMBER)
        self.assertEqual(result["status"], "pending")
        self.assertNotIn(PRIVATE, " ".join(self.c.iterdump()))
        self.ctx.actor = "我"
        self.ctx.audience = ("C",)
        self.call("invite.list", code="forbidden")
        self.ctx.audience = ()
        self.ctx.method = "GET"
        self.call("invite.propose", code="forbidden")
        self.ctx.is_host = False
        self.call("invite.list", code="forbidden")
        self.assertEqual(self.c.execute("SELECT count(*) FROM ap_action_drafts").fetchone()[0], 1)

    def test_s2_one_intent_per_room_and_owner_confirmation_only(self):
        self.ctx.actor = MEMBER
        self.ctx.original.update(host=True, guests=1)
        proposal = self.call("invite.propose", key="intent")
        self.assertEqual(proposal, self.call("invite.propose", key="intent"))
        self.assertEqual(proposal["status"], "pending")
        self.assertEqual(proposal["initiator"], MEMBER)
        self.assertEqual(proposal["actions"], [])
        self.assertEqual(proposal["config"], dict(game_type="beacon", members=["A", "B"],
                                                  host=True, guests=1, options={}))
        self.call("invite.propose", key="other", code="limit")
        self.ctx.actor = {"kind": "member", "id": "B"}
        self.ctx.event.update(ref=dict(REF, memory_id=42), round=3)
        self.call("invite.propose", ref=self.ctx.event["ref"], code="limit")
        self.ctx.actor = {"kind": "member", "id": "C"}
        self.call("invite.propose", ref=self.ctx.event["ref"], code="forbidden")
        self.assertEqual(self.c.execute("SELECT count(*) FROM test_rooms").fetchone()[0], 1)

    def test_replacement_and_cross_game_do_not_disclose_the_source_to_newcomer(self):
        self.ctx.actor = MEMBER
        cfg = dict(game_type="millions", members=["A", "C"], host=True, options={"no_repeat": True})
        self.call("invite.propose", payload=cfg, code="forbidden")
        self.ctx.actor = "我"
        proposal = self.call("invite.propose", payload=cfg)
        self.assertEqual(proposal["config"], dict(cfg, guests=0))
        self.ctx.actor = {"kind": "member", "id": "B"}
        self.assertEqual(self.call("invite.list")["items"], [])
        self.ctx.actor = {"kind": "member", "id": "C"}
        newcomer = self.call("invite.list")["items"][0]
        self.assertEqual(newcomer["config"], proposal["config"])
        self.assertFalse({"source", "ref", "room", "round", "witnesses", "body"} & newcomer.keys())
        self.assertNotIn(BODY, json.dumps(newcomer, ensure_ascii=False))
        self.assertNotIn("beacon", json.dumps(newcomer))
        self.assertEqual(newcomer["actions"], [])
        self.ctx.actor = "我"
        later = self.update("invite.defer", proposal)
        accepted = self.update("invite.accept", later)
        self.assertTrue(accepted["can_confirm"])
        self.ctx.new_game.update(game_type="millions", seats=[{"agent": "C"}, None, {"agent": "A"}],
                                 options={"no_repeat": True})
        self.assertEqual(confirm(self.c, self.ctx, accepted)["room_id"], 18)
        ap.validate(self.c)

    def test_may_propose_is_read_only_and_tracks_member_cooldown_and_room_limit(self):
        before = self.c.total_changes
        for member, room in (("我", 17), ("A", 0), ("", 17), ("A", True), (None, 17)):
            self.assertFalse(ap.may_propose(self.c, self.ctx, member, room))
        self.assertTrue(ap.may_propose(self.c, self.ctx, "A", 17))
        self.assertEqual(self.c.total_changes, before)
        self.assertFalse(self.c.in_transaction)
        self.call("invite.propose")
        self.assertTrue(ap.may_propose(self.c, self.ctx, "A", 17))
        self.ctx.actor = MEMBER
        item = self.call("invite.propose", payload={"member":"A"})
        self.assertFalse(ap.may_propose(self.c, self.ctx, "B", 17))
        self.call("invite.propose", payload={"member":"A"}, code="limit")
        self.ctx.actor = "我"
        declined = self.update("invite.decline", item)
        self.ctx.event.update(room=18, ref=dict(REF, memory_id=43))
        self.ctx.actor = MEMBER
        self.ctx.now = declined["cooldown_until"] - 1
        self.assertFalse(ap.may_propose(self.c, self.ctx, "A", 18))
        self.assertTrue(ap.may_propose(self.c, self.ctx, "B", 18))
        self.call("invite.propose", ref=self.ctx.event["ref"], payload={"member":"A"}, code="cooldown")
        self.ctx.now += 1
        self.assertTrue(ap.may_propose(self.c, self.ctx, "A", 18))
        self.assertFalse(ap.may_propose(self.c, self.ctx, "A", 17))
        self.c.execute("BEGIN IMMEDIATE")
        reply = ap.handle(self.c, self.ctx, dict(action="invite.propose", ref=self.ctx.event["ref"],
                                               request_id="temporary", payload={"member": "A"}))
        self.assertTrue(reply["ok"])
        self.assertFalse(ap.may_propose(self.c, self.ctx, "A", 18))
        self.assertTrue(self.c.in_transaction)
        self.c.rollback()
        self.assertTrue(ap.may_propose(self.c, self.ctx, "A", 18))

    def test_mute_decline_and_cooldown_cross_rooms(self):
        self.ctx.actor = MEMBER
        self.ctx.silenced.add("B")
        self.call("invite.propose", code="muted")
        self.ctx.silenced.clear()
        item = self.call("invite.propose")
        self.ctx.silenced.add("A")
        self.assertEqual(self.call("invite.list")["items"], [])
        self.ctx.actor = "我"
        self.update("invite.accept", item, code="muted")
        self.assertNotIn("invite.accept", self.call("invite.list")["items"][0]["actions"])
        self.ctx.silenced.clear()
        rejected = self.update("invite.decline", item)
        self.assertEqual(rejected["status"], "declined")
        self.update("invite.accept", rejected, code="declined")
        self.ctx.event.update(room=18, ref=dict(REF, memory_id=43))
        self.ctx.actor = MEMBER
        self.call("invite.propose", ref=self.ctx.event["ref"], code="cooldown")
        self.ctx.now = rejected["cooldown_until"]
        self.call("invite.propose", ref=self.ctx.event["ref"])
        ap.validate(self.c)

    def test_expiry_at_exact_deadline_and_revocation_disable_confirm(self):
        item = self.accepted(expires_at=self.ctx.now + 1)
        self.ctx.now += 1
        self.assertEqual(self.call("invite.list")["items"][0]["status"], "expired")
        self.update("invite.prefill", item, code="expired")
        self.cannot_confirm(item, "expired")
        self.call("invite.propose", payload={"expires_at": self.ctx.now}, code="invalid")
        other = self.accepted()
        self.update("invite.revoke", other, key="revoke")
        self.update("invite.revoke", other, key="revoke")
        self.cannot_confirm(other, "revoked")
        self.update("invite.accept", other, code="revoked")

    def strict_source(self):
        # Match the live host: resolve(()) checks the source on behalf of the
        # owner, while a disabled member cannot be part of an audience.
        original = self.ctx.resolve

        def resolve(ref, audience):
            if any(not self.ctx.team[name]["enabled"] for name in audience):
                raise ValueError(PRIVATE)
            return original(ref, audience)

        self.ctx.resolve = resolve
        self.ctx.directory = lambda: [p for p in self.ctx.team.values() if p["enabled"]]

    def test_disabled_witness_allows_owner_to_refill_without_exposing_the_reason(self):
        self.strict_source()
        item = self.call("invite.propose")
        self.ctx.team["B"]["enabled"] = False
        self.ctx.confirmed_config = dict(game_type="millions", members=["A","C"], host=True, guests=0, options={})
        shown, = self.call("invite.list")["items"]
        accepted = self.update("invite.accept", item)
        prefill = self.update("invite.prefill", accepted)
        for view in (shown, accepted, prefill):
            self.assertEqual(view["config"], item["config"])
            self.assertEqual(view["current"], self.ctx.limits["current"])
            self.assertNotIn(BODY, json.dumps(view, ensure_ascii=False))
            self.assertFalse({"reason", "room", "round", "ref"} & view.keys())
            self.assertEqual([b["code"] for b in view["blockers"]], ["member_disabled"])
            self.assertFalse(view["can_confirm"])
        self.ctx.actor = dict(kind="member", id="B")
        self.call("invite.list", code="forbidden")
        self.ctx.actor = MEMBER
        self.assertFalse(self.call("invite.list")["items"])
        self.ctx.actor = "我"
        self.cannot_confirm(accepted, "selection_changed")
        self.ctx.new_game.update(game_type="millions", seats=[None, {"agent":"A"}, {"agent":"C"}])
        self.assertEqual(confirm(self.c, self.ctx, accepted), {"room_id": 18})
        self.assertNotIn(["C"], self.ctx.audiences)
        ap.validate(self.c)

    def test_disabled_witness_cannot_bypass_source_author_mute_expiry_or_confirmation(self):
        self.strict_source()
        self.ctx.actor = MEMBER
        item = self.call("invite.propose", payload={"member": "A"})
        self.ctx.actor = "我"
        accepted = self.update("invite.accept", item)
        self.ctx.team["B"]["enabled"] = False
        self.assertEqual(self.update("invite.prefill", accepted)["config"], item["config"])
        self.cannot_confirm(accepted, "invalid_source")
        self.ctx.silenced.add("B")
        self.update("invite.prefill", accepted, code="muted")
        self.ctx.silenced.clear()
        self.ctx.team["A"]["enabled"] = False
        self.update("invite.prefill", accepted, code="invalid_source")
        self.ctx.team["A"]["enabled"] = True
        event, self.ctx.event = self.ctx.event, None
        self.update("invite.prefill", accepted, code="invalid_source")
        self.ctx.event = dict(event, body="已更改")
        self.update("invite.prefill", accepted, code="invalid_source")
        self.ctx.event = event
        self.ctx.now = item["expires_at"]
        self.update("invite.prefill", accepted, code="expired")

    def test_disabled_witness_does_not_trap_an_owner_in_an_unwanted_invite(self):
        self.strict_source()
        first, second = self.accepted(), self.call("invite.propose", payload={"host": True})
        self.ctx.team["B"]["enabled"] = False
        self.ctx.silenced.add("B")
        self.update("invite.accept", second, code="muted")
        self.assertEqual(self.update("invite.revoke", first)["status"], "revoked")
        self.assertEqual(self.update("invite.decline", second)["status"], "declined")
        ap.validate(self.c)

    def test_blocked_config_retains_draft_and_rechecks_rules_players_and_lobby(self):
        item = self.call("invite.propose", payload={"guests": 1})
        self.ctx.limits["active"] = True
        self.ctx.team["A"]["enabled"] = False
        self.ctx.sizes["beacon"] = [2]
        accepted = self.update("invite.accept", item)
        self.assertEqual(accepted["config"], item["config"])
        self.assertFalse(accepted["can_confirm"])
        self.assertEqual({b["code"] for b in accepted["blockers"]},
                         {"room_busy", "guest_offline", "size_changed", "member_disabled"})
        self.assertEqual(self.update("invite.prefill", accepted), accepted)
        self.ctx.new_game["seats"].append("guest:fresh")
        self.ctx.limits.update(active=False, online_guests=1)
        self.ctx.team["A"]["enabled"] = True
        self.cannot_confirm(accepted, "size_changed")
        self.ctx.sizes["beacon"].append(3)
        self.ctx.team["B"]["enabled"] = False
        self.cannot_confirm(accepted, "member_disabled")
        self.ctx.team["B"]["enabled"] = True
        self.cannot_confirm(accepted, "guest_offline")
        self.ctx.online.add("fresh")
        self.assertTrue(self.update("invite.prefill", accepted)["can_confirm"])
        with self.assertRaises(ap.ActionError) as error:
            confirm(self.c, self.ctx, accepted, fail="offline")
        self.assertEqual(error.exception.code, "guest_offline")
        self.ctx.online.add("fresh")
        self.assertEqual(confirm(self.c, self.ctx, accepted), {"room_id": 18})
        rows = " ".join(self.c.iterdump())
        for secret in ("guest:", "fresh", PRIVATE, BODY, "shared"):
            self.assertNotIn(secret, rows)

    def cannot_confirm(self, item, code):
        with self.assertRaises(ap.ActionError) as err:
            confirm(self.c, self.ctx, item)
        self.assertEqual(err.exception.code, code)
        self.assertEqual(self.c.execute("SELECT count(*) FROM test_rooms").fetchone()[0], 1)

    def test_confirmation_checks_exact_selection_current_lobby_and_mute(self):
        item = self.call("invite.propose")
        self.assertEqual(item["reason"], BODY)
        self.assertEqual(item["ref"], REF)
        self.cannot_confirm(item, "not_accepted")
        accepted = self.update("invite.accept", item, key="click")
        self.assertEqual(self.update("invite.accept", item, key="click"), accepted)
        self.update("invite.accept", item, code="stale")
        self.ctx.limits["active"] = True
        self.cannot_confirm(accepted, "room_busy")
        self.ctx.limits["active"] = False
        self.ctx.silenced.add("A")
        self.cannot_confirm(accepted, "muted")
        self.update("invite.prefill", accepted, code="muted")
        self.ctx.silenced.clear()
        original = deepcopy(self.ctx.new_game)
        for change, code in ((dict(current=16), "stale"), (dict(game_type="wolf"), "selection_changed"),
                             (dict(seats=[{"agent": "A"}] * 2), "duplicate_card"),
                             (dict(seats=[{"agent": "A"}, {"agent": "C"}]), "selection_changed"),
                             (dict(seats=[None, None]), "invalid"),
                             (dict(seats=["guest:one", "guest:one"]), "invalid"),
                             (dict(seats=[{"agent": "A", "role": "hidden"}, None]), "invalid")):
            self.ctx.new_game = dict(original, **change)
            self.cannot_confirm(accepted, code)
        self.ctx.new_game = original
        self.ctx.actor = MEMBER
        self.cannot_confirm(accepted, "forbidden")

    def test_atomic_insert_consume_and_exact_replay_after_restart_or_loss_of_source(self):
        invitation = self.accepted()
        for fault in ("insert", "consume"):
            with self.assertRaises(RuntimeError):
                confirm(self.c, self.ctx, invitation, fail=fault)
            self.assertEqual(self.c.execute("SELECT count(*) FROM test_rooms").fetchone()[0], 1)
            self.assertEqual(self.call("invite.list")["items"][0]["status"], "accepted")
        self.c.execute("""CREATE TRIGGER ignore_receipt BEFORE INSERT ON ap_action_requests
                          BEGIN SELECT RAISE(IGNORE); END""")
        self.cannot_confirm(invitation, "storage")
        self.c.execute("DROP TRIGGER ignore_receipt")
        with self.assertRaises(ap.ActionError) as mismatch:
            confirm(self.c, self.ctx, invitation, fail="wrong_table")
        self.assertEqual(mismatch.exception.code, "selection_changed")
        self.assertEqual(confirm(self.c, self.ctx, invitation), {"room_id": 18})
        item = self.call("invite.list")["items"][0]
        self.assertEqual((item["status"], item["room_id"], item["actions"]), ("consumed", 18, []))
        self.ctx.actor = MEMBER
        self.assertFalse(self.call("invite.list")["items"])
        self.ctx.actor = "我"
        args = (self.c, self.ctx, invitation["id"], invitation["rev"], "confirm-1")
        with self.c:
            self.c.execute("BEGIN IMMEDIATE")
            self.assertEqual(ap.consume(*args, 18), {"room_id": 18})
        with self.assertRaises(ap.ActionError) as duplicate, self.c:
            self.c.execute("BEGIN IMMEDIATE")
            extra = self.c.execute("INSERT INTO test_rooms(kind) VALUES('beacon')").lastrowid
            ap.consume(*args, extra)
        self.assertEqual(duplicate.exception.code, "duplicate")
        self.ctx.event = None
        self.ctx.limits["active"] = True
        self.ctx.now += 30 * 86400
        self.assertEqual(confirm(self.c, self.ctx, invitation), {"room_id": 18})
        with self.assertRaises(ap.ActionError) as error:
            confirm(self.c, self.ctx, invitation, "another-key")
        self.assertEqual(error.exception.code, "duplicate")
        self.ctx.new_game.update(seats=[{"agent": "B"}, {"agent": "A"}])
        with self.assertRaises(ap.ActionError) as error:
            confirm(self.c, self.ctx, invitation)
        self.assertEqual(error.exception.code, "duplicate")
        self.assertEqual(self.c.execute("SELECT count(*) FROM test_rooms").fetchone()[0], 2)
        ap.validate(self.c)

    def test_changed_ref_registry_and_cooldown_gate_other_open_drafts(self):
        older = self.call("invite.propose")
        newer = self.call("invite.propose", payload={"host": True})
        self.update("invite.defer", older, ref=dict(REF, rev=3), code="invalid_source")
        self.update("invite.decline", newer, ref=REF)
        self.update("invite.accept", older, code="cooldown")
        self.ctx.now += 86400
        self.update("invite.accept", older, code="expired")
        accepted = self.accepted()
        del self.ctx.sizes["beacon"]
        self.cannot_confirm(accepted, "rules_changed")
        self.assertFalse(self.update("invite.prefill", accepted)["can_confirm"])

    def test_no_reopening_an_ended_topic_or_linking_a_missing_room(self):
        with self.c:
            self.c.execute("INSERT INTO test_topics(id,status) VALUES(7,'ended')")
        draft = self.call("interview.prepare")

        def wrong_topic(c, command):
            c.execute("UPDATE test_topics SET status='active' WHERE id=7")
            return {"topic": 7}

        self.ctx.open_topic = wrong_topic
        self.update("interview.start", draft, code="unavailable")
        self.assertEqual(self.ctx.latest_topic(self.c), {"id": 7, "status": "ended"})
        item = self.accepted()
        with self.assertRaises(ap.ActionError) as error, self.c:
            self.c.execute("BEGIN IMMEDIATE")
            ap.consume(self.c, self.ctx, item["id"], item["rev"], "no-room", 18)
        self.assertEqual(error.exception.code, "selection_changed")
        self.assertEqual(self.call("invite.list")["items"][0]["status"], "accepted")

    def test_replays_keep_original_receipt_but_cannot_resurrect_actions(self):
        self.ctx.actor = MEMBER
        item = self.call("invite.propose", key="once")
        self.ctx.actor = "我"
        accepted = self.update("invite.accept", item, key="accept")
        confirm(self.c, self.ctx, accepted)
        for actor, prior, request in (
            ("我", accepted, dict(action="invite.accept", key="accept", payload={"id": item["id"]}, rev=1)),
            (MEMBER, item, dict(action="invite.propose", key="once")),
        ):
            self.ctx.actor = actor
            replay = self.call(**request)
            for k in ("id", "status", "rev"):
                self.assertEqual(replay[k], prior[k])
            self.assertEqual(replay["actions"], [])
            self.assertEqual(replay["blockers"][0]["code"], "stale")
            self.assertFalse({"room_id", "ref", "reason", "config"} & replay.keys())
        self.ctx.team["A"]["enabled"] = False
        self.call("invite.propose", key="once", code="forbidden")

    def test_lobby_failure_cannot_prevent_an_owner_withdrawing(self):
        older, newer = self.accepted(), self.call("invite.propose", payload={"host": True})
        self.ctx.lobby = lambda: None
        self.call("invite.list", code="unavailable")
        self.update("invite.revoke", older)
        self.update("invite.decline", newer)
        self.assertEqual([r["status"] for r in self.call("invite.list")["items"]], ["declined", "revoked"])

    def test_no_public_consume_or_nontransactional_write(self):
        raw = dict(action="invite.propose", request_id="no-tx", ref=REF)
        self.assertEqual(ap.handle(self.c, self.ctx, raw)["error"]["code"], "transaction")
        self.assertFalse(self.c.in_transaction)
        self.call("invite.consume", payload={"id": 1}, rev=2, code="invalid")
        with self.assertRaises(ap.ActionError) as err:
            ap.consume(self.c, self.ctx, 1, 2, "no-tx", 18)
        self.assertEqual(err.exception.code, "transaction")
        self.assertFalse(self.c.in_transaction)

    def test_two_owner_requests_with_reversed_seats_create_one_pending_invite(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "proposals.db"
            with closing(sqlite3.connect(path)) as c:
                setup(c)
            gate = Barrier(2)

            def run(order):
                with closing(sqlite3.connect(path, timeout=5)) as c:
                    gate.wait(timeout=5)
                    with c:
                        c.execute("BEGIN IMMEDIATE")
                        result = ap.handle(c, Host(), dict(action="invite.propose", request_id=order,
                                                           ref=REF, payload=dict(members=list(order))))
                    return result["data"]["status"] if result["ok"] else result["error"]["code"]

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertCountEqual(pool.map(run, ("AB", "BA")), ["pending", "duplicate"])
            with closing(sqlite3.connect(path)) as c:
                ap.validate(c)
                for table in ap.ALL_TABLES:
                    self.assertEqual(c.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 1)

    def test_two_connections_compete_for_one_room(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.db"
            invitation = self.accepted()
            with closing(sqlite3.connect(path)) as target:
                self.c.backup(target)
            gate = Barrier(2)

            def run(key):
                with closing(sqlite3.connect(path, timeout=5)) as connection:
                    gate.wait(timeout=5)
                    return confirm(connection, Host(), invitation, key)

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(run, ["race", "race"])), [{"room_id": 18}] * 2)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as c:
                c.execute("PRAGMA trusted_schema=OFF")
                ap.validate(c)
                self.assertEqual(c.execute("SELECT count(*) FROM test_rooms").fetchone()[0], 2)

    def test_competing_different_requests_create_one_table_and_one_topic(self):
        invitation = self.accepted()
        interview = self.call("interview.prepare")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "race.db"
            with closing(sqlite3.connect(path)) as target:
                self.c.backup(target)
            gate = Barrier(2)

            def run(index):
                with closing(sqlite3.connect(path, timeout=5)) as c:
                    host = Host()
                    gate.wait(timeout=5)
                    try:
                        room = confirm(c, host, invitation, f"create-{index}")["room_id"]
                    except ap.ActionError as exc:
                        room = exc.code
                    gate.wait(timeout=5)
                    with c:
                        c.execute("BEGIN IMMEDIATE")
                        result = ap.handle(c, host, dict(action="interview.start", request_id=f"open-{index}",
                            expected_rev=interview["rev"], payload={"id": interview["id"]}))
                    topic = result["data"]["topic_id"] if result["ok"] else result["error"]["code"]
                    return room, topic, len(host.opened)

            with ThreadPoolExecutor(max_workers=2) as pool:
                rooms, topics, opened = zip(*pool.map(run, [1, 2]), strict=True)
            self.assertCountEqual(rooms, [18, "duplicate"])
            self.assertCountEqual(topics, [1, "duplicate"])
            self.assertEqual(sum(opened), 1)
            with closing(sqlite3.connect(path)) as c:
                ap.validate(c)
                self.assertEqual(c.execute("SELECT count(*) FROM test_rooms").fetchone()[0], 2)
                self.assertEqual(c.execute("SELECT count(*) FROM test_topics").fetchone()[0], 1)

    def test_restore_rejects_orphans_partial_schema_changed_data_and_bad_history(self):
        with closing(sqlite3.connect(":memory:")) as empty:
            ap.validate(empty)
            self.assertEqual(empty.execute("SELECT count(*) FROM sqlite_master").fetchone()[0], 0)
            empty.execute("BEGIN")
            ap.initialize(empty)
            ap.initialize(empty)
            empty.rollback()
            self.assertEqual(empty.execute("SELECT count(*) FROM sqlite_master").fetchone()[0], 0)
        self.accepted()
        ap.validate(self.c)
        for sql in ("DELETE FROM ap_action_drafts", "DELETE FROM ap_action_requests WHERE rev=1",
                    "DELETE FROM ap_action_requests WHERE rev=2",
                    "UPDATE ap_action_drafts SET source_rev=3",
                    """UPDATE ap_action_drafts SET draft=replace(draft, '"B"', '"C"')""",
                    "UPDATE ap_action_drafts SET expires=expires+1",
                    "UPDATE ap_action_requests SET action='invite.decline' WHERE rev=2",
                    "UPDATE ap_action_requests SET action='invite.consume' WHERE rev=2",
                    "UPDATE ap_action_drafts SET draft='{}'", "UPDATE ap_action_drafts SET draft='{'",
                    "UPDATE ap_action_drafts SET source_rev=-1",
                    "UPDATE ap_action_requests SET signature='oops'", "DROP TABLE ap_action_requests"):
            with self.subTest(sql=sql):
                self.c.execute("BEGIN")
                try:
                    self.c.execute(sql)
                    with self.assertRaises(ValueError):
                        ap.validate(self.c)
                finally:
                    self.c.rollback()
        ap.validate(self.c)

    def test_tail_loss_cannot_resurrect_a_consumed_invitation(self):
        item = self.accepted()
        confirm(self.c, self.ctx, item)
        with self.c:
            self.c.execute("DELETE FROM ap_action_requests WHERE action='invite.consume'")
        with self.assertRaises(ValueError):
            ap.validate(self.c)
        with self.assertRaises(ap.ActionError):
            confirm(self.c, self.ctx, item, "try-again")
        self.assertEqual(self.c.execute("SELECT count(*) FROM test_rooms").fetchone()[0], 2)

    def test_read_actions_do_not_write_or_implicitly_commit(self):
        item = self.accepted()
        before = self.c.total_changes
        self.call("invite.list")
        self.call("interview.list")
        self.update("invite.prefill", item)
        ap.validate(self.c)
        self.assertEqual(self.c.total_changes, before)
        self.c.execute("BEGIN IMMEDIATE")
        result = ap.handle(self.c, self.ctx, dict(action="interview.prepare", request_id="roll", ref=REF))
        self.assertTrue(result["ok"], result)
        self.c.rollback()
        self.assertEqual(self.call("interview.list")["items"], [])


if __name__ == "__main__":
    unittest.main()
