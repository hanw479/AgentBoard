"""Two-connection dispatch and recovery tests using only the AP1 test host."""
import json
import sqlite3
import threading
import unittest
from unittest.mock import patch
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager

import ap_feed
import ap_jobs
from test_ap_feed import PRIVATE, REF, SUMMARY, Harness


class Model:
    def __init__(self, *replies):
        self.requests = []
        self.replies = iter(replies)

    def __call__(self, request, on_usage):
        self.requests.append(request)
        reply, usage = next(self.replies)
        if usage is not None:
            on_usage(usage)
        if isinstance(reply, Exception):
            raise reply
        return reply


class JobCase(Harness):
    @contextmanager
    def blocked(self, reply=None):
        started = threading.Event()
        release = threading.Event()
        trace = {"requests": []}

        def model(request, usage):
            trace["requests"].append(request)
            started.set()
            if not release.wait(8):
                raise TimeoutError()
            usage({"total_tokens": 43})
            return reply or {"body": "迟到的答复"}

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.step, model)
            try:
                self.assertTrue(started.wait(5))
                yield trace
            finally:
                release.set()
                trace["result"] = future.result(timeout=6)


class Jobs(JobCase):
    def test_cancelled_head_advances_but_a_daily_stop_does_not(self):
        self.configure(day_limit=1)
        self.confirm()
        self.confirm(self.host.add(42, room=18))
        self.confirm(self.host.add(43, room=19))
        self.host.early.add(17)
        model = Model((None, None))
        skipped = self.step(model)
        self.error(skipped, "stale")
        self.assertTrue(skipped.get("advanced"))
        self.assertEqual(self.status()["today"]["attempts"], 0)
        self.assertEqual(self.ok(self.step(model))["state"], "silent")
        self.assertEqual(model.requests[0]["fact"]["room"], 18)
        limited = self.step(model)
        self.error(limited, "limit")
        self.assertFalse(limited.get("advanced"))
        self.assertEqual(self.status()["queued"], 1)

    def test_recheck_includes_the_original_author_and_all_approved_recipients(self):
        self.configure()
        self.host.scope_revision = lambda scope: tuple(self.host.cards[a]["rev"] for a in scope)
        self.confirm()
        self.ok(self.step(Model((dict(body="第一条动态"), None))))
        with self.blocked() as trace:
            original = trace["requests"][0]["parent"]["author"]
            self.host.cards[original]["rev"] += 1
        self.assertEqual(self.ok(trace["result"])["state"], "discarded")
        self.assertEqual(self.status()["room"]["comments"], 0)
        self.assertEqual(self.status()["today"]["known_tokens"], 43)

    def test_dispatch_requires_a_live_slot_within_the_same_day_and_deadline(self):
        self.configure()
        def adapter(plan, usage):
            with self.transaction() as (c, ctx):
                self.assertEqual(ap_jobs.before_dispatch(c, ctx, plan), ("A", "B"))
                initial = ctx.now
                for offset in (11, ap_jobs.TIMEOUT):
                    ctx.now = initial + offset
                    with self.assertRaises(ap_jobs.Fault):
                        ap_jobs.before_dispatch(c, ctx, plan)
                ctx.now = initial
                ap_jobs.cancel(c, "id=?", (plan["job_id"],))
                with self.assertRaises(ap_jobs.Fault):
                    ap_jobs.before_dispatch(c, ctx, plan)
            return {"body": "失效"}
        self.confirm()
        result = self.step(adapter)
        self.error(result, "stale")
        self.assertTrue(result.get("advanced"))
        self.assertEqual(self.status()["uncertain"], 1)
        self.assertEqual(self.call("feed.list")["items"], [])

    def test_a_change_of_game_is_limited_to_verified_options_and_has_no_second_attempt(self):
        self.configure(invites=True)
        self.confirm()
        checked = []
        def choices(member, ref):
            checked.append((member, ref))
            return ["beacon", "millions"]
        self.host.invite_games = choices
        model = Model((dict(invite=True, invite_game="millions"), {"total_tokens":18}))
        result = self.ok(self.step(model))
        self.assertEqual(result["state"], "done")
        self.assertEqual(checked, [("A", REF), ("A", REF)])
        self.assertEqual(model.requests[0]["invite_games"], ["beacon", "millions"])
        self.assertEqual(self.host.invitations, [dict(action="invite.propose", ref=REF,
            request_id=f"ap-s2:{result['job_id']}", payload={"member":"A", "game_type":"millions"})])
        self.assertEqual(self.status()["room"]["attempts"], 1)
        self.assertEqual(self.status()["room"]["invites"], 1)
        self.assertEqual(self.call("feed.list")["items"], [])
        ap_feed.validate(self.c, self.host)

    def test_unavailable_game_or_unrequested_target_does_not_create_a_proposal(self):
        self.configure(invites=True)
        self.confirm()
        self.host.invite_games = lambda member, ref: ["beacon", "millions"]
        job = None
        for result in (dict(invite=True, invite_game="wolf"), dict(invite_game="beacon"),
                       dict(invite=True, invite_game=1)):
            receipt = self.ok(ap_jobs.step(self.transaction, Model((result, None)), retry_of=job))
            job = receipt["job_id"]
            self.assertEqual(receipt["state"], "failed")
        self.assertEqual(self.host.invitations, [])
        self.assertEqual(self.status()["room"]["attempts"], 3)

    def test_changed_invitation_scope_discards_a_late_choice_and_cooldown_still_permits_a_post(self):
        self.configure(invites=True)
        self.confirm()
        choices = ["millions", "beacon"]
        self.host.invite_games = lambda member, ref: list(choices)
        with self.blocked({"invite":True, "invite_game":"millions"}) as trace:
            choices.clear()
        self.assertEqual(self.ok(trace["result"])["state"], "discarded")
        self.assertEqual(self.host.invitations, [])
        self.confirm(self.host.add(42, room=18))
        model = Model(({"body":"刚才的校光很紧张。"}, None))
        self.assertEqual(self.ok(self.step(model))["state"], "done")
        self.assertFalse(model.requests[0]["may_invite"])
        self.assertNotIn("invite_games", model.requests[0])

    def test_only_the_present_member_can_decline_a_live_offer_without_an_extra_call(self):
        self.configure(invites=True)
        self.confirm()
        offered = dict(id=21, rev=1, game_type="beacon")
        self.host.offer = lambda member, ref: offered.copy() if (member, ref) == ("B", REF) else None
        decisions = []
        def decline(c, member, ref, offer, job_id):
            self.assertTrue(c.in_transaction)
            decisions.append((member, ref, offer, job_id))
            return {"ok":True}
        self.host.decline = decline
        model = Model((dict(body="下次一起看缺口", invite=True), None), (dict(decline=True), None))
        self.ok(self.step(model))
        second = self.ok(self.step(model))
        self.assertEqual(decisions, [("B", REF, offered, second["job_id"])])
        self.assertFalse(model.requests[1]["may_invite"])
        self.assertEqual(len(model.requests), 2)
        self.assertEqual(self.status()["room"]["invites"], 1)
        self.assertEqual(self.status()["room"]["attempts"], 2)
        self.assertEqual(self.call("feed.list")["items"][0]["comments"], 0)
        ap_feed.validate(self.c, self.host)

    def test_offer_replaced_during_generation_does_not_allow_declining_a_new_invitation(self):
        self.configure(invites=True)
        self.confirm()
        offered = dict(id=20, rev=1, game_type="wolf")
        self.host.offer = lambda member, ref: offered.copy()
        decisions = []
        self.host.decline = lambda *args: decisions.append(args)
        def model(request, usage):
            offered["rev"] += 1
            return dict(body=PRIVATE, decline=True)
        self.assertEqual(self.ok(self.step(model))["state"], "discarded")
        self.assertEqual(decisions, [])
        self.assertEqual(self.call("feed.list")["items"], [])

    def test_latency_belongs_to_the_paid_attempt_including_failed_and_empty_replies(self):
        self.configure()
        self.confirm()
        self.assertIsNone(self.status()["latency"]["average_ms"])
        model = Model((RuntimeError(PRIVATE), None), (None, None))
        with patch("ap_jobs.perf_counter_ns", side_effect=[0, 71_000_000, 82_000_000, 225_000_000]):
            first = self.ok(self.step(model))
            second = self.ok(ap_jobs.step(self.transaction, model, retry_of=first["job_id"]))
        self.assertEqual([r["job_id"] for r in model.requests], [first["job_id"], second["job_id"]])
        self.assertEqual(self.status()["latency"], {"measured":2, "average_ms":107})
        self.assertEqual([tuple(r) for r in self.c.execute(
            "SELECT state,elapsed_ms,total_tokens FROM ap_job_tasks ORDER BY id")],
            [("failed", 71, None), ("silent", 143, None)])
        ap_feed.validate(self.c, self.host)

    def test_manual_and_old_records_are_never_backfilled(self):
        with self.c:
            self.assertTrue(ap_feed.on_ended(self.c, 17))
            self.assertFalse(ap_feed.on_ended(self.c, 17))
        self.assertEqual(self.host.resolutions, [])
        self.assertFalse(self.ok(self.confirm())["scheduled"])
        self.configure()
        self.assertTrue(self.ok(self.confirm())["duplicate"])
        old = self.host.add(42, room=18)
        self.assertFalse(self.ok(self.confirm(old, ended=False))["scheduled"])
        self.assertFalse(self.ok(self.confirm(old))["scheduled"])
        self.host.early.add(19)
        early = self.host.add(43, room=19)
        self.assertFalse(self.ok(self.confirm(early))["scheduled"])
        self.post("提前结束的公开轮次", ref=early)
        self.host.auto_eligible = None
        self.assertFalse(self.ok(self.confirm(self.host.add(44, room=20)))["scheduled"])
        self.call("feed.list")
        self.status()
        self.assertEqual(self.status()["queued"], 0)
        model = Model()
        self.assertEqual(self.ok(self.step(model))["state"], "idle")
        self.assertEqual(model.requests, [])
        ap_feed.validate(self.c, self.host)

    def test_only_a_real_resolution_and_eligible_source_can_spend(self):
        self.configure()
        for bad in (dict(witnesses=[]), dict(witnesses=["A", "A"]), dict(settled=False),
                    dict(kind="impression"), dict(round=0)):
            self.host.add(**bad)
            self.error(self.confirm(), "stale")
        self.host.add()
        self.host.blocked.add("B")
        self.error(self.confirm(), "forbidden")
        self.host.blocked.clear()
        self.assertTrue(self.ok(self.confirm())["scheduled"])
        self.assertTrue(self.ok(self.confirm())["duplicate"])
        self.host.early.add(17)
        model = Model()
        self.error(self.step(model), "stale")
        self.assertEqual(model.requests, [])
        self.assertEqual(self.status()["today"]["attempts"], 0)
        self.assertEqual(self.status()["states"], {"cancelled": 1})

    def test_only_valid_current_cards_and_host_events_can_request_a_model(self):
        self.configure()
        self.host.method = "GET"
        self.error(self.confirm(), "forbidden")
        self.host.method = "POST"
        self.assertTrue(self.ok(self.confirm())["scheduled"])
        self.assertFalse(self.ok(self.confirm(self.host.add(45, round=3)))["scheduled"])
        self.host.method = "GET"
        self.error(self.step(Model()), "forbidden")
        self.host.method = "POST"
        self.host.cards["A"]["rev"] = False
        model = Model((None, "not a receipt"))
        self.assertEqual(self.ok(self.step(model))["state"], "silent")
        self.assertEqual(model.requests[0]["member"], "B")
        self.assertIsNone(self.call("automation.status")["today"]["known_tokens"])

        def missing(_):
            raise LookupError(PRIVATE)

        self.host.auto_eligible = missing
        self.assertFalse(self.ok(self.confirm(self.host.add(46, room=20)))["scheduled"])
        self.host.auto_eligible = lambda room: True
        self.host.cards["A"] = None
        self.host.cards["B"]["emojis"] = "happy"
        for i, card in enumerate((self.host.card, missing, None)):
            self.host.card = card
            self.assertTrue(self.ok(self.confirm(self.host.add(50+i, room=21+i)))["scheduled"])
            self.error(self.step(model), "unavailable")
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.status()["today"]["attempts"], 1)

    def test_public_projection_bounded_chain_unread_and_single_proposal(self):
        self.configure(invites=True)
        self.assertTrue(self.ok(self.confirm())["scheduled"])
        model = Model(({"body": "差一点", "emoji": "thinking", "invite": True},
                       {"input_tokens": 10, "output_tokens": 3}),
                      ({"body": "下回再试"}, None), ({"body": "好"}, {"total_tokens": 4}))
        post, reply, nested = [self.ok(self.step(model)) for _ in range(3)]
        self.assertTrue(all(r["state"] == "done" for r in (post, reply, nested)))
        self.assertEqual(post["total_tokens"], 13)
        self.assertEqual(self.ok(self.step(model))["state"], "idle")
        self.assertEqual([r["member"] for r in model.requests], ["A", "B", "A"])
        self.assertEqual([r["may_invite"] for r in model.requests], [True, False, False])
        self.assertEqual(model.requests[0], dict(kind="post", member="A", card_rev=1, job_id=post["job_id"],
            fact=dict(room=17, round=2, game_type="beacon", body=SUMMARY),
            emojis=["happy", "thinking"], may_invite=True, timeout_seconds=120,
            instructions=ap_jobs.PUBLIC_RULES))
        self.assertEqual(model.requests[1]["parent"], {"author": "A", "body": "差一点"})
        self.assertEqual(model.requests[2]["parent"], {"author": "B", "body": "下回再试"})
        self.assertNotIn(PRIVATE, json.dumps(model.requests, ensure_ascii=False))
        self.assertEqual(self.host.invitations, [dict(action="invite.propose",
            request_id=f"ap-s2:{post['job_id']}", ref=REF, payload={"member": "A"})])
        view = self.detail(post["id"])
        self.assertEqual(view["post"]["unread_count"], 3)
        self.assertEqual([r["depth"] for r in view["comments"]], [2, 1])
        self.assertEqual(view["post"]["emoji"], "thinking")
        self.host.cards["A"]["emojis"] = ["happy"]
        self.assertIsNone(self.detail(post["id"])["post"]["emoji"])
        for r in post, reply, nested:
            self.call("feed.read", {"id": r["id"]}, expected_rev=1)
            self.call("feed.like", dict(id=r["id"], liked=True), expected_rev=1)
        self.assertFalse(self.call("feed.list")["items"][0]["unread"])
        self.assertEqual(self.status()["room"], dict(attempts=3, queued=0, posts=1, comments=2, invites=1))
        self.assertEqual(self.status()["today"], dict(attempts=3, known_tokens=17, unknown_tokens=1))
        for turn in (1, 3):
            ref = self.host.add(51 + turn, round=turn, body=f"灯塔接力第 {turn} 轮，已点亮灯塔。")
            self.assertFalse(self.ok(self.confirm(ref))["scheduled"])
            self.post("用户新帖", ref=ref)
        self.assertEqual(self.ok(self.step(model))["state"], "idle")
        self.assertNotIn(SUMMARY, "\n".join(self.c.iterdump()))
        ap_feed.validate(self.c, self.host)

    def test_preexisting_reference_cannot_widen_confirmation_or_other_threads(self):
        self.configure()
        manual = self.post("首帖已授权给两人", ref=REF)
        self.host.audience = ("B",)
        self.assertTrue(self.ok(self.confirm())["scheduled"])
        self.host.audience = ()
        model = Model(({"body": "这条只授权给 B"}, None))
        generated = self.ok(self.step(model))["id"]
        self.assertEqual(model.requests[0]["member"], "B")
        self.host.audience = ("A",)
        self.error(self.send(self.request("feed.detail", {"id": generated})), "forbidden")
        self.assertEqual(self.detail(manual)["post"]["id"], manual)
        self.host.audience = ()
        ap_feed.validate(self.c, self.host)

    def test_manual_comment_can_trigger_one_visible_reply_but_like_never_can(self):
        self.configure(posts=False)
        self.assertFalse(self.ok(self.confirm())["scheduled"])
        root = self.post("有关本轮的想法", ref=REF)
        self.post(PRIVATE)
        self.call("feed.like", dict(id=root, liked=True), expected_rev=1)
        self.assertEqual(self.status()["queued"], 1)
        model = Model((None, None), ({"body": "好的"}, None))
        self.assertEqual(self.ok(self.step(model))["state"], "silent")
        child = self.reply(root, "那再来一次")
        self.ok(self.step(model))
        self.assertEqual(model.requests[1]["parent"], {"author": "我", "body": "那再来一次"})
        self.assertNotIn(PRIVATE, json.dumps(model.requests, ensure_ascii=False))
        view = self.detail(root)
        self.assertEqual(view["comments"][0]["parent_id"], child)
        self.assertEqual(view["post"]["unread_count"], 1)
        self.call("feed.mute", dict(member="A", muted=True))
        self.assertEqual(self.detail(root)["post"]["unread_count"], 0)
        self.assertEqual(self.call("feed.list")["muted"], ["A"])
        self.call("feed.mute", dict(member="A", muted=False))
        self.assertEqual(self.detail(root)["post"]["unread_count"], 1)
        self.assertEqual(self.status()["queued"], 0)
        ap_feed.validate(self.c, self.host)

    def test_mute_before_selection_no_self_reply_or_replay_on_unmute(self):
        self.configure()
        self.confirm()
        self.call("feed.mute", dict(member="A", muted=True))
        model = Model(({"body": "我来发"}, None))
        item = self.ok(self.step(model))["id"]
        self.assertEqual(model.requests[0]["member"], "B")
        self.error(self.step(model), "unavailable")
        self.call("feed.mute", dict(member="A", muted=False))
        self.assertEqual(self.ok(self.step(model))["state"], "idle")
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.detail(item)["comments"], [])
        self.assertEqual(self.status()["room"]["attempts"], 1)
        self.assertFalse(self.host.invitations)

    def test_four_attempts_for_all_rounds_including_failures_and_silence(self):
        self.configure()
        model = Model((RuntimeError(PRIVATE), None), (None, {"total_tokens": False}),
                      ({"score": 5, "body": PRIVATE}, {"total_tokens": 7}),
                      ({}, {"input_tokens": 81}))
        for i, state in enumerate(["failed", "silent", "failed", "silent"]):
            ref = self.host.add(50 + i, round=1 + i, game_type="millions",
                                body=f"百万美金第 {1+i} 轮，委托金 12 百万，2 人获聘，每人分得 6 百万。")
            self.assertTrue(self.ok(self.confirm(ref))["scheduled"])
            self.assertEqual(self.ok(self.step(model))["state"], state)
        fifth = self.host.add(60, round=5, game_type="millions",
                              body="百万美金第 5 轮，委托金 10 百万，无人获聘，委托金全部回港。")
        self.assertFalse(self.ok(self.confirm(fifth))["scheduled"])
        self.assertEqual(self.ok(self.step(model))["state"], "idle")
        self.assertEqual(len(model.requests), 4)
        self.assertEqual(self.status()["room"]["attempts"], 4)
        self.assertEqual(self.status()["today"], dict(attempts=4, known_tokens=7, unknown_tokens=3))
        self.assertEqual(self.call("feed.list")["items"], [])
        self.assertNotIn(PRIVATE, "\n".join(self.c.iterdump()))
        ap_feed.validate(self.c, self.host)

    def test_wolf_projection_includes_no_seats_roles_or_unverified_history(self):
        self.configure()
        public = "狼人杀 · 9 人局，采用屠边规则，开启警长竞选。好人阵营获胜。"
        ref = self.host.add(90, room=22, round=1, game_type="wolf", body=public,
                            roles=[PRIVATE], judge=PRIVATE, log=[PRIVATE], minds=[PRIVATE])
        self.confirm(ref)
        model = Model(({"body": "这局好紧张"}, None))
        self.ok(self.step(model))
        self.assertEqual(model.requests[0]["fact"],
                         dict(room=22, round=1, game_type="wolf", body=public))
        self.assertNotIn(PRIVATE, json.dumps(model.requests, ensure_ascii=False))
        self.assertNotIn(public, "\n".join(self.c.iterdump()))

    def test_structured_output_no_author_override_or_disallowed_emoji(self):
        self.configure()
        for i, result in enumerate(({"body": "x", "emoji": "proud"}, {"emoji": "happy"},
                                    {"body": "x", "emoji": "bad"}, {"invite": 1}, {"invite": True},
                                    {"body": "x", "member": "B"}, {"body": "z"*241},
                                    {"body": "x", "rating": 4.2}, "plain", {"body": "\ud800"},
                                    {"body": SUMMARY}, {"body": "转述 " + SUMMARY})):
            with self.subTest(result=result):
                ref = self.host.add(80 + i, room=30 + i)
                self.assertTrue(self.ok(self.confirm(ref))["scheduled"])
                self.assertEqual(self.ok(self.step(Model((result, None))))["state"], "failed")
        self.assertFalse(self.host.invitations)
        self.assertEqual(self.call("feed.list")["items"], [])
        self.assertIsNone(self.status()["today"]["known_tokens"])

    def test_only_invitation_and_rejected_proposal_transaction(self):
        self.configure(invites=True)
        self.confirm()
        result = self.ok(self.step(Model(({"invite": True}, None))))
        self.assertTrue(result["invited"])
        self.assertNotIn("id", result)
        self.assertEqual(self.status()["room"]["invites"], 1)
        self.assertEqual(self.call("feed.list")["items"], [])

        def reject(c, request):
            c.execute("INSERT INTO ap_feed_mutes VALUES('C')")
            return {"ok": False, "error": {"message": PRIVATE}}

        self.host.propose = reject
        self.confirm(self.host.add(42, room=19))
        result = self.ok(self.step(Model(({"invite": True, "body": "不应提交"}, None))))
        self.assertEqual(result["state"], "failed")
        self.assertEqual(self.status(19)["room"]["attempts"], 1)
        self.assertEqual(self.status(19)["room"]["invites"], 0)
        self.assertEqual(self.call("feed.list")["items"], [])
        self.assertEqual(self.call("feed.list")["muted"], [])
        ap_feed.validate(self.c, self.host)

    def test_competing_workers_see_reserved_attempt_while_model_is_outside_lock(self):
        self.configure()
        self.confirm()
        with self.blocked() as trace:
            self.assertTrue(self.ok(self.confirm())["duplicate"])
            self.assertEqual(self.status()["running"], 1)
            self.assertEqual(self.status()["room"]["attempts"], 1)
            self.assertEqual(self.status()["today"]["unknown_tokens"], 1)
            other = Model()
            self.error(self.step(other), "busy")
            self.assertEqual(other.requests, [])
            self.post("正在调用模型时可以手写")
        self.assertEqual(self.ok(trace["result"])["state"], "done")
        self.assertEqual(len(trace["requests"]), 1)
        self.assertEqual(self.status()["room"]["posts"], 1)
        ap_feed.validate(self.c, self.host)

    def test_simultaneous_confirmation_and_claim_each_win_once(self):
        self.configure()
        barrier = threading.Barrier(2)
        release = threading.Event()
        calls = []

        def confirm():
            barrier.wait(5)
            with self.transaction() as (c, ctx):
                ap_feed.on_ended(c, 17)
                return ap_feed.on_confirmed(c, ctx, REF)

        def model(request, usage):
            calls.append(request)
            release.wait(8)
            return {"body": "一次即可"}

        def compete():
            barrier.wait(5)
            return self.step(model)

        with ThreadPoolExecutor(2) as pool:
            confirmations = [pool.submit(confirm) for _ in range(2)]
            results = [self.ok(f.result(timeout=6)) for f in confirmations]
            self.assertEqual(sum(r["scheduled"] for r in results), 1)
            self.assertEqual(sum(r["duplicate"] for r in results), 1)
            workers = [pool.submit(compete) for _ in range(2)]
            try:
                done, pending = wait(workers, timeout=6, return_when=FIRST_COMPLETED)
                self.assertEqual(len(done), 1)
                self.error(done.pop().result(), "busy")
                ap_feed.validate(self.c, self.host)
            finally:
                release.set()
            self.assertEqual(self.ok(pending.pop().result(timeout=6))["state"], "done")
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.status()["room"]["attempts"], 1)
        self.assertEqual(self.status()["room"]["posts"], 1)

    def test_config_race_explicit_resume_and_same_id_receipts(self):
        rev = self.status()["rev"]
        first = self.request("automation.configure", dict(enabled=True, day_limit=2), expected_rev=rev)
        second = self.request("automation.configure", dict(enabled=True, day_limit=3), expected_rev=rev)
        results = self.race(first, second)
        self.assertEqual(sum(r["ok"] for r in results), 1)
        win = 0 if results[0]["ok"] else 1
        self.error(results[1-win], "conflict")
        self.assertTrue(self.ok(self.send([first, second][win]))["replayed"])
        self.assertEqual(self.status()["rev"], rev + 1)
        for bad in (dict(enabled=1), dict(room_limit=5), dict(day_limit=21), dict(day_limit=False),
                    dict(posts="yes"), dict(room_limit=0), dict(retry=True)):
            self.error(self.send(self.request("automation.configure", bad, expected_rev=rev+1)), "invalid")
        self.confirm()
        self.call("automation.pause", expected_rev=rev+1)
        self.assertEqual(self.status()["mode"], "paused")
        self.assertEqual(self.ok(self.step(Model()))["state"], "paused")
        self.assertEqual(self.status()["queued"], 1)
        self.call("automation.resume", expected_rev=rev+2)
        self.assertEqual(self.ok(self.step(Model((None, None))))["state"], "silent")


class Settlement(Harness):
    def connect(self):
        c = super().connect()
        c.execute("PRAGMA busy_timeout=5")
        return c

    def setUp(self):
        super().setUp()
        self.configure(comments=False)
        self.confirm()
        self.blocked_at = []
        self.transactions = 0
        self.host_lock = threading.Lock()

    @contextmanager
    def transaction(self):
        self.transactions += 1
        with self.host_lock, super().transaction() as scope:
            yield scope

    def contend(self, model, *, release=None, reader=False, retry_of=None):
        # A real second connection stays locked until SQLite reports contention.
        # A reader allows the writes but blocks COMMIT in rollback journal mode.
        def generate(request, usage):
            self.c.execute("BEGIN" if reader else "BEGIN IMMEDIATE")
            self.c.execute("SELECT id FROM ap_job_tasks").fetchall()
            return model(request, usage)

        @contextmanager
        def transaction():
            stage = "begin"
            try:
                with self.transaction() as scope:
                    stage = "finish"
                    yield scope
                    stage = "commit"
            except sqlite3.OperationalError:
                self.blocked_at.append(stage)
                if release:
                    release()
                raise

        try:
            return ap_jobs.step(transaction, generate, retry_of=retry_of)
        finally:
            self.c.rollback()

    def test_lock_after_dispatch_retries_only_the_original_settlement(self):
        model = Model(({"body": "只发布一次"}, {"input_tokens": 40, "output_tokens": 3}))
        with patch("ap_jobs.perf_counter_ns", side_effect=[0, 71_000_000]):
            receipt = self.ok(self.contend(model, release=self.c.rollback))
        self.assertEqual(self.blocked_at, ["begin"])
        self.assertEqual([r["job_id"] for r in model.requests], [receipt["job_id"]])
        self.assertEqual((receipt["state"], receipt["total_tokens"]), ("done", 43))
        self.assertEqual([tuple(row) for row in self.c.execute(
            "SELECT id,state,version,room_slot,day_slot,total_tokens,elapsed_ms FROM ap_job_tasks")],
            [(receipt["job_id"], "done", 3, 1, 1, 43, 71)])
        self.assertEqual([tuple(row) for row in self.c.execute(
            "SELECT id,job_id FROM ap_feed_items")], [(receipt["id"], receipt["job_id"])])
        self.assertEqual(self.status()["today"], dict(attempts=1, known_tokens=43, unknown_tokens=0))
        ap_feed.validate(self.c, self.host)

    def test_retry_receipt_survives_commit_contention_without_a_third_dispatch(self):
        model = Model((RuntimeError(), {"total_tokens": 7}), ({"body": "手动重试成功"}, {"total_tokens": 11}))
        failed = self.ok(self.step(model))
        done = self.ok(self.contend(model, release=self.c.rollback, reader=True, retry_of=failed["job_id"]))
        self.assertEqual(self.blocked_at, ["commit"])
        self.assertEqual([r["job_id"] for r in model.requests], [failed["job_id"], done["job_id"]])
        self.assertEqual([tuple(row) for row in self.c.execute(
            "SELECT state,retry_of,total_tokens FROM ap_job_tasks ORDER BY id")],
            [("failed", None, 7), ("done", failed["job_id"], 11)])
        self.assertEqual(self.status()["today"], dict(attempts=2, known_tokens=18, unknown_tokens=0))
        self.assertEqual(len(self.call("feed.list")["items"]), 1)
        ap_feed.validate(self.c, self.host)

    def block_commit(self, model, release=None):
        # The shared read lock and each rollback are real. Advance only the
        # worker's backoff clock to keep long-reader tests fast.
        self.waited = 0

        def wait(delay):
            self.assertFalse(self.host_lock.locked())
            self.assertGreater(delay, 0)
            self.waited += delay
            self.assertLessEqual(self.waited, 12)

        with patch("ap_jobs.monotonic", lambda: self.waited), patch("ap_jobs.sleep", wait):
            return self.contend(model, release=release, reader=True)

    def test_reader_outlasting_three_commits_does_not_lose_the_original_charge(self):
        def unlock():
            if self.waited >= 1.6:
                self.c.rollback()

        model = Model(({"body": "短暂占读后发布"}, {"total_tokens": 13}))
        result = self.ok(self.block_commit(model, unlock))
        self.assertGreater(self.blocked_at.count("commit"), 3)
        self.assertEqual([r["job_id"] for r in model.requests], [result["job_id"]])
        self.assertEqual(self.status()["today"], dict(attempts=1, known_tokens=13, unknown_tokens=0))
        self.assertEqual([r["id"] for r in self.call("feed.list")["items"]], [result["id"]])
        ap_feed.validate(self.c, self.host)

    def test_revocation_after_multiple_rollbacks_never_revives_the_post(self):
        def revoke():
            if self.waited >= 1.6:
                self.c.rollback()
                with self.c:
                    ap_feed.on_revoked(self.c, REF)

        model = Model(({"body": PRIVATE}, {"total_tokens": 15}))
        result = self.block_commit(model, revoke)
        self.error(result, "stale")
        self.assertTrue(result["advanced"])
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.status()["states"], {"uncertain": 1})
        self.assertEqual(self.status()["today"], dict(attempts=1, known_tokens=15, unknown_tokens=0))
        self.assertNotIn(PRIVATE, "\n".join(self.c.iterdump()))
        ap_feed.validate(self.c, self.host)

    def test_persistent_reader_cannot_extend_its_own_settlement_window(self):
        model = Model(({"body": PRIVATE}, {"total_tokens": 13}))
        result = self.block_commit(model)
        self.error(result, "busy")
        self.assertTrue(result["unsettled"])
        self.assertEqual(self.waited, 8)
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.status()["states"], {"running": 1})
        self.assertEqual(self.call("feed.list")["items"], [])

    def test_reader_changing_to_writer_cannot_get_another_three_entry_windows(self):
        def change_lock():
            if self.blocked_at[-1] == "begin":
                self.waited += 4  # The host has already waited to enter this transaction.
            elif self.waited >= 4:
                self.c.rollback()
                self.c.execute("BEGIN IMMEDIATE")

        model = Model(({"body": PRIVATE}, {"total_tokens": 13}))
        result = self.block_commit(model, change_lock)
        self.error(result, "busy")
        self.assertTrue(result["unsettled"])
        self.assertEqual(self.blocked_at.count("begin"), 1)
        self.assertLessEqual(self.waited, 12)
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.status()["states"], {"running": 1})
        self.assertEqual(self.call("feed.list")["items"], [])

    def test_revoked_while_settlement_blocked_keeps_usage_but_never_publishes(self):
        def revoke():
            with self.c:
                ap_feed.on_revoked(self.c, REF)

        model = Model(({"body": PRIVATE}, {"total_tokens": 13}))
        receipt = self.contend(model, release=revoke)
        self.error(receipt, "stale")
        self.assertTrue(receipt["advanced"])
        self.assertNotIn("unsettled", receipt)
        self.assertEqual(self.blocked_at, ["begin"])
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.status()["states"], {"uncertain": 1})
        self.assertEqual(self.status()["today"], dict(attempts=1, known_tokens=13, unknown_tokens=0))
        self.assertEqual(self.status()["latency"]["measured"], 1)
        self.assertNotIn(PRIVATE, "\n".join(self.c.iterdump()))
        ap_feed.validate(self.c, self.host)

    def test_changed_card_after_rolled_back_publication_rechecks_permissions(self):
        def change_card():
            self.c.rollback()
            self.host.cards["A"]["rev"] += 1

        model = Model(({"body": PRIVATE}, {"total_tokens": 19}))
        result = self.ok(self.contend(model, release=change_card, reader=True))
        self.assertEqual(self.blocked_at, ["commit"])
        self.assertEqual((result["state"], result["total_tokens"]), ("discarded", 19))
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.call("feed.list")["items"], [])
        ap_feed.validate(self.c, self.host)

    def test_model_timeout_remains_uncertain_after_a_busy_settlement(self):
        model = Model((TimeoutError(PRIVATE), {"total_tokens": 21}))
        result = self.ok(self.contend(model, release=self.c.rollback))
        self.assertEqual((result["state"], result["total_tokens"]), ("uncertain", 21))
        self.error(ap_jobs.step(self.transaction, model, retry_of=result["job_id"]), "conflict")
        self.assertEqual(len(model.requests), 1)
        ap_feed.validate(self.c, self.host)

    def test_waits_release_the_host_and_recheck_the_deadline_before_publication(self):
        waits = []

        def wait_outside_transaction(delay):
            self.assertFalse(self.host_lock.locked())
            waits.append(delay)
            if len(waits) == 2:
                self.c.rollback()
                self.host.now += ap_jobs.TIMEOUT

        model = Model(({"body": PRIVATE}, {"total_tokens": 27}))
        with patch("ap_jobs.sleep", side_effect=wait_outside_transaction):
            result = self.ok(self.contend(model))
        self.assertEqual(self.blocked_at, ["begin", "begin"])
        self.assertEqual((result["state"], result["total_tokens"]), ("uncertain", 27))
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.call("feed.list")["items"], [])
        self.assertEqual(self.status()["today"]["attempts"], 0)  # Deadline crossed the local midnight.
        ap_feed.validate(self.c, self.host)

    def test_only_exhausted_settlement_reports_an_outstanding_receipt(self):
        model = Model(({"body": PRIVATE}, {"total_tokens": 17}))
        with self.c:
            self.c.execute("BEGIN IMMEDIATE")
            busy = self.step(model)
        self.error(busy, "busy")
        self.assertNotIn("unsettled", busy)
        self.assertEqual(self.transactions, 1)
        self.assertEqual(model.requests, [])
        result = self.contend(model)
        self.error(result, "busy")
        self.assertTrue(result["unsettled"])
        self.assertNotIn("advanced", result)
        self.assertEqual(self.blocked_at, ["begin"] * 3)
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.status()["states"], {"running": 1})
        self.assertEqual(self.status()["today"], dict(attempts=1, known_tokens=None, unknown_tokens=1))
        self.assertEqual(self.call("feed.list")["items"], [])
        ap_feed.validate(self.c, self.host)

    def test_non_busy_storage_errors_do_not_turn_into_retryable_model_failures(self):
        # "busy" in the name of a missing table is not a SQLite lock error.
        self.c.execute("""CREATE TRIGGER blocked_write BEFORE INSERT ON ap_feed_items
                          BEGIN INSERT INTO missing_busy_log VALUES(1); END""")
        model = Model(({"body": PRIVATE}, {"total_tokens": 23}))
        result = self.step(model)
        self.error(result, "internal")
        self.assertTrue(result["unsettled"])
        self.assertNotIn("advanced", result)
        self.assertEqual(self.transactions, 2)  # Claim, then a single settlement.
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.status()["states"], {"running": 1})
        self.assertEqual(self.call("feed.list")["items"], [])


class Recovery(JobCase):
    def test_bad_receipt_member_day_or_result_link_invalidates_restore(self):
        self.configure()
        self.confirm()
        self.ok(self.step(Model(({"body": "原帖"}, {"total_tokens": 30}))))
        self.ok(self.step(Model((None, None))))
        for sql in ("UPDATE ap_job_tasks SET member='C' WHERE state='silent'",
                    "UPDATE ap_job_tasks SET member='B' WHERE state='done'",
                    "UPDATE ap_job_tasks SET day='2000-01-01'",
                    "UPDATE ap_job_tasks SET day_slot=5 WHERE day_slot=2",
                    "UPDATE ap_job_tasks SET total_tokens='missing' WHERE state='done'",
                     "UPDATE ap_job_tasks SET elapsed_ms='missing' WHERE state='done'",
                    "UPDATE ap_feed_items SET job_id=NULL",
                    "UPDATE ap_feed_items SET emoji='unauthorized'",
                    "UPDATE ap_job_tasks SET version=4 WHERE state='done'"):
            with self.subTest(sql=sql):
                self.c.execute("BEGIN IMMEDIATE")
                try:
                    self.c.execute(sql)
                    with self.assertRaises(ValueError):
                        ap_feed.validate(self.c, self.host)
                finally:
                    self.c.rollback()
        ap_feed.validate(self.c, self.host)

    def test_revocation_and_room_removal_kill_dependencies_not_independent_posts(self):
        self.configure(invites=True)
        self.confirm()
        post = self.ok(self.step(Model(({"body": "局后动态"}, None))))["id"]
        independent = self.post("无关的新话题")
        with self.blocked({"body": "要撤回", "invite": True}) as trace:
            self.assertEqual(self.detail(post)["post"]["comments"], 0)
            with self.c:
                ap_feed.on_revoked(self.c, REF)
            self.error(self.send(self.request("feed.detail", {"id": post})), "stale")
        self.error(trace["result"], "stale")
        self.assertEqual(self.host.invitations, [])
        self.assertEqual(self.status()["room"]["attempts"], 2)
        self.assertEqual(self.status()["room"]["posts"], 1)
        self.assertEqual([r["id"] for r in self.call("feed.list")["items"]], [independent])
        self.error(self.confirm(), "stale")
        other = self.host.add(44, room=19)
        self.confirm(other)
        with self.c:
            ap_feed.on_room_deleted(self.c, 19)
            ap_feed.on_room_deleted(self.c, 19)
            self.assertFalse(ap_feed.on_ended(self.c, 19))
        self.error(self.confirm(other), "stale")
        self.assertEqual(self.status()["queued"], 0)
        ap_feed.validate(self.c, self.host)

    def test_late_completion_rechecks_all_live_permissions_and_exact_source(self):
        self.configure(invites=True)
        for i, change in enumerate(("card", "version", "deleted", "blocked", "other_witness",
                                    "modified", "actor", "guest", "early", "scope", "narrower", "room")):
            with self.subTest(change=change):
                room, key = 100+i, 70+i
                ref = self.host.add(key, room=room)
                self.assertTrue(self.ok(self.confirm(ref))["scheduled"])
                with self.blocked({"body": "过期", "invite": True}) as trace:
                    member = trace["requests"][0]["member"]
                    if change == "card":
                        self.host.cards[member]["rev"] += 1
                    elif change == "version":
                        self.host.add(key, rev=3, room=room)
                    elif change == "deleted":
                        del self.host.facts[key]
                    elif change == "blocked":
                        self.host.blocked.add("B")
                    elif change == "other_witness":
                        self.host.facts[key]["witnesses"].append("C")
                    elif change == "modified":
                        self.host.facts[key]["body"] = "明明不是原来的结算"
                    elif change == "actor":
                        self.host.actor = "另一个人"
                    elif change == "guest":
                        self.host.is_host = False
                    elif change == "early":
                        self.host.early.add(room)
                    elif change == "scope":
                        self.host.audience = ("C",)
                    elif change == "narrower":
                        self.host.audience = ("B",)
                    elif change == "room":
                        self.host.facts[key]["room"] = room+1
                self.host.blocked.clear()
                self.host.actor, self.host.is_host, self.host.audience = "我", True, ()
                self.assertEqual(self.ok(trace["result"])["state"], "discarded")
                self.assertEqual(self.status(room)["room"]["attempts"], 1)
                self.assertEqual(self.status()["queued"], 0)
                self.assertEqual(self.call("feed.list")["items"], [])
                self.assertEqual(self.host.invitations, [])
        self.assertEqual(self.status()["today"]["known_tokens"], 12 * 43)
        ap_feed.validate(self.c)
        with self.assertRaises(ValueError):
            ap_feed.validate(self.c, self.host)

    def test_new_confirmed_revision_cancels_only_previous_version(self):
        self.configure()
        self.confirm()
        new = self.host.add(rev=3, body="校正后的当轮汇总")
        self.assertTrue(self.ok(self.confirm(new))["scheduled"])
        self.assertEqual(self.status()["states"], {"cancelled": 1, "queued": 1})
        with self.c:
            ap_feed.on_revoked(self.c, REF)
        self.error(self.confirm(), "stale")
        model = Model(({"body": "再接再厉"}, None))
        item = self.ok(self.step(model))["id"]
        self.assertEqual(self.detail(item)["post"]["ref"], new)
        self.assertEqual(model.requests[0]["fact"]["body"], "校正后的当轮汇总")
        self.assertEqual(self.status()["room"]["attempts"], 1)
        ap_feed.validate(self.c, self.host)

    def test_disable_pause_and_mute_cannot_be_undone_for_an_issued_request(self):
        self.configure(invites=True)
        for i, action in enumerate(("disable", "pause", "mute", "budget")):
            with self.subTest(action=action):
                room = 200+i
                self.confirm(self.host.add(100+i, room=room))
                with self.blocked({"body": "旧模型结果", "invite": True}) as trace:
                    if action == "disable":
                        self.configure(False)
                        self.assertEqual(self.status()["mode"], "manual")
                        self.configure()
                    elif action == "pause":
                        self.call("automation.pause", expected_rev=self.status()["rev"])
                        self.call("automation.resume", expected_rev=self.status()["rev"])
                    elif action == "mute":
                        member = trace["requests"][0]["member"]
                        self.call("feed.mute", dict(member=member, muted=True))
                        self.call("feed.mute", dict(member=member, muted=False))
                    else:
                        self.configure(room_limit=1)
                self.error(trace["result"], "stale")
                self.assertEqual(self.status(room)["room"]["attempts"], 1)
                self.assertEqual(self.ok(self.step(Model()))["state"], "idle")
                self.assertEqual(self.call("feed.list")["items"], [])
                self.assertEqual(self.host.invitations, [])
        self.assertEqual(self.status()["today"]["known_tokens"], 4 * 43)
        self.assertEqual(self.status()["today"]["unknown_tokens"], 0)
        ap_feed.validate(self.c, self.host)

    def test_parent_hidden_or_deleted_prevents_late_reply_and_proposal(self):
        self.configure(invites=True)
        for i, action in enumerate(("hide", "delete")):
            ref = self.host.add(70+i, room=90+i)
            self.confirm(ref)
            post = self.ok(self.step(Model(({"body": "等待评论"}, None))))["id"]
            with self.blocked({"body": "旧评论", "invite": True}) as trace:
                if action == "hide":
                    self.call("feed.hide", dict(id=post, hidden=True), expected_rev=1)
                    self.call("feed.hide", dict(id=post, hidden=False), expected_rev=1)
                else:
                    self.call("feed.delete", dict(id=post), expected_rev=1)
            self.error(trace["result"], "stale")
            self.assertEqual(self.status(90+i)["room"]["comments"], 0)
            self.assertEqual(self.host.invitations, [])
        ap_feed.validate(self.c, self.host)

    def test_restart_pauses_unsent_and_fences_issued_with_no_automatic_replay(self):
        self.configure()
        self.confirm()
        self.confirm(self.host.add(42, room=18))
        with self.blocked() as trace:
            with self.c:
                ap_feed.initialize(self.c)
            state = self.status()
            self.assertEqual((state["mode"], state["queued"], state["uncertain"]), ("paused", 1, 1))
            with self.c:
                ap_feed.initialize(self.c)
            self.assertEqual(self.status()["rev"], state["rev"])
            self.call("automation.resume", expected_rev=state["rev"])
        self.error(trace["result"], "stale")
        model = Model((None, None))
        self.assertEqual(self.ok(self.step(model))["state"], "silent")
        self.assertEqual([r["fact"]["room"] for r in model.requests], [18])
        self.assertEqual(self.ok(self.step(model))["state"], "idle")
        self.assertEqual(self.status()["today"]["attempts"], 2)
        ap_feed.validate(self.c, self.host)

    def test_process_loss_after_dispatch_and_expiration_on_next_driven_step(self):
        self.configure()
        self.confirm()

        def crash(request, on_usage):
            raise SystemExit()

        with self.assertRaises(SystemExit):
            self.step(crash)
        self.assertEqual(self.status()["running"], 1)
        self.host.now += ap_jobs.TIMEOUT
        self.assertEqual(self.status()["running"], 1)  # No cleanup via status.
        self.assertEqual(self.ok(self.step(Model()))["state"], "idle")
        self.assertEqual(self.status()["uncertain"], 1)
        self.assertFalse(self.ok(self.confirm())["scheduled"])
        self.assertEqual(self.status()["room"]["attempts"], 1)
        ap_feed.validate(self.c, self.host)

    def test_timeout_counted_on_dispatch_day_even_across_midnight(self):
        self.configure()
        self.confirm()
        self.assertEqual(self.status()["day"], "2024-01-01")
        with self.blocked() as trace:
            self.assertEqual(self.status()["today"]["attempts"], 1)
            self.host.now += ap_jobs.TIMEOUT
        self.assertEqual(self.ok(trace["result"])["state"], "uncertain")
        self.assertEqual(self.status()["day"], "2024-01-02")
        self.assertEqual(self.status()["today"]["attempts"], 0)
        self.assertEqual(self.status()["room"]["attempts"], 1)
        self.confirm(self.host.add(42, room=18))
        self.assertEqual(self.ok(self.step(Model((TimeoutError(PRIVATE), None))))["state"], "uncertain")
        self.assertEqual(self.status()["uncertain"], 2)
        self.assertIsNone(self.status()["today"]["known_tokens"])
        self.assertEqual(self.status()["today"]["unknown_tokens"], 1)
        self.assertEqual(self.call("feed.list")["items"], [])
        ap_feed.validate(self.c, self.host)

    def test_twentieth_reservation_blocks_a_different_room_until_local_midnight(self):
        self.configure()
        model = Model(*[(None, None)] * 20)
        for i in range(21):
            self.confirm(self.host.add(100+i, room=300+i))
        for _ in range(19):
            self.assertEqual(self.ok(self.step(model))["state"], "silent")
        with self.blocked({"body": ""}) as trace:
            self.assertEqual(self.status()["today"]["attempts"], 20)
            self.error(self.step(model), "limit")
            self.assertEqual(self.status()["queued"], 1)
            self.assertEqual(self.status(320)["room"]["attempts"], 0)
            self.host.now += 10
            self.assertEqual(self.status()["day"], "2024-01-02")
            self.assertEqual(self.ok(self.step(model))["state"], "silent")
        self.assertEqual(self.ok(trace["result"])["state"], "silent")
        self.assertEqual(self.status()["today"]["attempts"], 1)
        self.assertEqual(len(model.requests), 20)
        self.assertEqual(self.status(320)["room"]["attempts"], 1)
        ap_feed.validate(self.c, self.host)

    def test_task_version_and_claim_commit_must_survive_before_publication(self):
        self.configure()
        self.confirm()

        @contextmanager
        def failed_commit():
            with self.transaction() as scope:
                yield scope
                raise sqlite3.OperationalError(PRIVATE)

        model = Model()
        self.error(ap_jobs.step(failed_commit, model), "internal")
        self.assertEqual(model.requests, [])
        self.assertEqual(self.status()["queued"], 1)
        with self.blocked() as trace, self.c:
            self.c.execute("UPDATE ap_job_tasks SET version=version+1 WHERE state='running'")
        self.error(trace["result"], "stale")
        self.assertEqual(self.call("feed.list")["items"], [])

    def test_no_model_keeps_automatic_work_unsent_but_allows_human_posts(self):
        self.configure()
        self.confirm()
        self.error(self.step(None), "unavailable")
        self.assertEqual(self.status()["queued"], 1)
        item = self.post()
        self.reply(item)
        self.assertEqual(self.detail(item)["post"]["comments"], 1)
        self.assertEqual(self.status()["today"]["attempts"], 0)

    def test_only_deliberate_failed_job_retries_get_new_paid_receipts(self):
        self.configure(room_limit=3)
        self.confirm()
        model = Model((RuntimeError(), None), ({"body": "再试成功"}, None),
                      (RuntimeError(), {"total_tokens": 3}))
        first = self.ok(self.step(model))
        self.assertEqual(first["state"], "failed")
        self.assertEqual(self.ok(self.step(model))["state"], "idle")
        second = self.ok(ap_jobs.step(self.transaction, model, retry_of=first["job_id"]))
        self.assertNotEqual(first["job_id"], second["job_id"])
        self.assertEqual(second["state"], "done")
        self.error(ap_jobs.step(self.transaction, model, retry_of=first["job_id"]), "duplicate")
        self.error(ap_jobs.step(self.transaction, model, retry_of=second["job_id"]), "conflict")
        third = self.ok(self.step(model))
        self.assertEqual(third["state"], "failed")
        self.error(ap_jobs.step(self.transaction, model, retry_of=third["job_id"]), "limit")
        self.assertEqual(len(model.requests), 3)
        self.assertEqual(self.status()["today"], dict(attempts=3, known_tokens=3, unknown_tokens=2))
        self.assertEqual(self.status()["room"]["posts"], 1)
        ap_feed.validate(self.c, self.host)

    def test_uncertain_dispatch_cannot_be_retried_even_by_id(self):
        self.configure()
        self.confirm()
        model = Model((TimeoutError(), None))
        timed_out = self.ok(self.step(model))
        self.error(ap_jobs.step(self.transaction, model, retry_of=timed_out["job_id"]), "conflict")
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.status()["room"]["attempts"], 1)


if __name__ == "__main__":
    unittest.main()
