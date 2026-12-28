"""Offline game metering and seat-scoped history tests."""
from copy import deepcopy
import json
import sqlite3
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from board import encode
from test_game_catalog import team_of, table_db
import game_service
from game_service import Games, MillionTable, model_input
from live import model_for
from test_openai_model import DONE, LoopbackCase, PROFILE, SPEAK, event, function, response, tool_event


def reply(choice):
    if choice == "review":
        return dict(name="play", arguments=dict(choice=choice, round=1, suggestion="下次先核对各职位收益。"))
    return dict(name="play", arguments=dict(choice=choice, text="", second="", reads=[], note=""))


class UsageFixture(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.db = table_db(self)
        self.team = team_of()
        self.team["Beta"].update(PROFILE, model="model-A", style="敏感档案")
        self.team["Alpha"].update(PROFILE, model="model-B")
        self.ws = SimpleNamespace(lock=RLock(), conn=lambda: self.db, config=lambda: self.team)
        for blocker in (patch.object(Games, "start"),
                        patch("subprocess.Popen", side_effect=AssertionError("external process")),
                        patch("game_service.model_for", side_effect=AssertionError("live model"))):
            blocker.start()
            self.addCleanup(blocker.stop)
        self.games = Games(self.ws)

    def new(self, seats=None):
        return self.games.change(dict(action="new", game_type="millions",
                                      seats=seats or ["Beta", None, "Alpha"]))["room"]

    def run_model(self, respond):
        class Model:
            def __call__(self, messages, tools):
                return respond(self, json.loads(messages[1]["content"]))
        with patch("game_service.model_for", side_effect=lambda _: Model()):
            self.games.loop()


class GameUsageTest(UsageFixture):
    def test_wolf_actions_hidden_until_reveal_unless_god_mode_is_explicit(self):
        with patch("werewolf.RNG.shuffle", lambda deck: None):
            self.games.change(dict(action="new", seats=["Beta", None, "Alpha", *list(self.team)[2:8]]))
        self.run_model(lambda model, body: reply("skip"))
        plain = self.games.state()["usage"]
        self.assertTrue(plain.get("hidden"))
        self.assertEqual(plain["rows"], [])
        self.assertNotIn("total", plain)
        self.assertNotIn("model-A", encode(plain))
        self.assertEqual(self.games.state(god=1)["usage"]["rows"], [])
        revealed = self.games.state(god=True)["usage"]
        self.assertEqual(revealed["rows"][0]["action"], "plan")
        self.assertEqual(revealed["total"]["calls"], 1)
        self.games.change(dict(action="finish", room=self.games.id))
        self.assertEqual(self.games.state()["usage"], revealed)

    def test_bid_lengths_and_private_contributions_stay_hidden_until_reveal(self):
        for kind, choice in (("millions", "鉴宝:2"), ("beacon", "say")):
            room = self.games.change(dict(action="new", game_type=kind,
                                          seats=["Beta", None, "Alpha"]))["room"]

            def respond(model, body):
                model.on_usage(dict(input_tokens=160, output_tokens=31))
                action = reply(choice)
                if kind == "beacon":
                    action["arguments"]["text"] = "我来蓄能"
                return action

            self.run_model(respond)
            ordinary = self.games.state()["usage"]
            self.assertTrue(ordinary["limited"])
            self.assertEqual(ordinary["rows"], [])
            self.assertEqual(ordinary["total"]["calls"], 1)
            self.assertEqual(set(ordinary["total"]),
                             {"calls", "succeeded", "failed", "cancelled", "elapsed_ms", "retries"})
            detailed = self.games.state(god=True)["usage"]
            self.assertEqual(detailed["total"]["input_tokens"], 160)
            self.assertTrue(detailed["total"]["input_chars"])
            self.games.change(dict(action="finish", room=room))
            self.assertEqual(self.games.state()["usage"], detailed)

    def test_remote_view_never_contains_model_costs_or_ids(self):
        self.ws.online = SimpleNamespace(seat=lambda key: dict(agent=None, peer=key, name="来客"),
                                         signal=lambda: None, dealt=lambda: None)
        self.new(["Beta", "guest:guest-id", None])
        self.run_model(lambda model, body: reply("护航:0"))
        self.assertEqual(self.games.state()["usage"]["total"]["calls"], 1)
        guest = self.games.table.view(True, peer="guest-id")
        self.assertNotIn("usage", guest)
        self.assertNotIn("model-A", encode(guest))

    def test_new_receipt_cannot_mix_stale_totals_or_incomplete_breakdowns(self):
        self.new()

        def respond(model, body):
            model.on_usage(dict(input_tokens=10, output_tokens=1, total_tokens=11))
            model.on_usage(dict(input_tokens=21, output_tokens=4))
            return reply("护航:0")
        self.run_model(respond)
        self.assertEqual(self.games.state(god=True)["usage"]["total"]["total_tokens"], 25)

    def test_record_only_host_aggregates_by_action_model_room_after_reload(self):
        room = self.new(["Beta", "Alpha", None])
        self.assertIn("usage", self.games.state())
        self.assertEqual(self.games.state()["usage"]["rows"], [])
        self.games.table.say("私人秘密", to=1)
        self.games.table.minds["1"]["note"] = "不可外泄"
        contents = []

        def respond(model, body):
            contents.append(encode(body))
            if body["seat"] == 1:
                model.on_usage(dict(input_tokens=50, output_tokens=5, total_tokens=55))
            return reply("领航:0")
        self.run_model(respond)
        usage = self.games.state(god=True)["usage"]
        self.assertEqual(len(contents), 2)
        rows = {(r["model"], r["action"]): r for r in usage["rows"]}
        self.assertEqual(set(rows), {("model-A", "seal"), ("model-B", "seal")})
        self.assertEqual(rows["model-A", "seal"]["provider"], "openai")
        self.assertIsNone(rows["model-B", "seal"]["input_tokens"])
        total = usage["total"]
        self.assertEqual((total["calls"], total["succeeded"], total["failed"],
                          total["cancelled"], total["retries"]), (2, 2, 0, 0, 0))
        self.assertEqual(total["input_chars"], sum(map(len, contents)))
        self.assertEqual(total["estimated_input_tokens"], sum((len(s.encode()) + 2) // 3 for s in contents))
        self.assertEqual((total["measured_calls"], total["input_tokens"], total["output_tokens"],
                          total["total_tokens"]), (1, 50, 5, 55))
        self.assertGreaterEqual(total["elapsed_ms"], 0)
        self.assertNotIn("usage", self.games.table.view(True))
        self.assertNotIn("usage", contents[1])
        self.games.change(dict(action="finish", room=room))
        self.new()
        restored = Games(self.ws)
        self.assertEqual(restored.state(selected=room)["usage"], usage)
        self.assertEqual(restored.state()["usage"]["total"]["calls"], 0)
        stored = [dict(r) for r in self.db.execute("SELECT * FROM game_usage")]
        self.assertEqual(len(stored), 2)
        for secret in ("Beta", "Alpha", "私人秘密", "不可外泄", "敏感档案", "领航:0",
                       "seat", "arguments", "turn_key", "text", "personality"):
            self.assertNotIn(secret, encode([usage, stored]))

    def test_invalid_action_retries_once_then_manual_resume_succeeds_without_inventing_receipts(self):
        room = self.new()

        def invalid(model, body):
            return reply("不存在的选择")
        self.run_model(invalid)
        self.assertTrue(self.games.table.paused)
        self.assertIn("usage", self.games.state())
        first = self.games.state(god=True)["usage"]["total"]
        self.assertEqual((first["calls"], first["failed"], first["retries"]), (2, 2, 1))
        self.assertEqual(first["measured_calls"], 0)
        self.assertIsNone(first["total_tokens"])
        self.games = Games(self.ws)
        self.games.change(dict(action="resume", room=room))
        self.run_model(lambda model, body: reply("护航:1"))
        last = self.games.state()["usage"]["total"]
        self.assertEqual((last["calls"], last["succeeded"], last["retries"]), (3, 1, 2))

    def test_cancellation_even_with_late_exception_stays_in_original_room(self):
        room = self.new()

        def cancelled(model, body):
            self.games.change(dict(action="finish", room=room))
            self.new([None, "Beta", "Alpha"])
            raise TypeError("私有异常消息")
        self.run_model(cancelled)
        self.assertFalse(self.games.table.paused)
        self.assertIn("usage", self.games.state())
        self.assertEqual(self.games.state()["usage"]["total"]["calls"], 0)
        old = self.games.state(selected=room)["usage"]
        self.assertEqual((old["total"]["calls"], old["total"]["cancelled"], old["total"]["failed"]), (1, 1, 0))
        self.assertNotIn("私有异常消息", encode(old))

    def test_timeout_records_partial_usage_without_storing_error_or_stale_counts(self):
        self.new()

        def timeout(model, body):
            model.on_usage(dict(input_tokens=17, output_tokens=False, total_tokens=-1, reasoning="敏感推理"))
            raise RuntimeError("模型调用超过 30 秒。私人诊断")
        self.run_model(timeout)
        self.assertTrue(self.games.table.paused)
        self.assertIn("usage", self.games.state())
        usage = self.games.state(god=True)["usage"]
        total = usage["total"]
        self.assertEqual((total["calls"], total["failed"], total["retries"]), (1, 1, 0))
        self.assertEqual((total["measured_calls"], total["input_tokens"]), (1, 17))
        self.assertIsNone(total["output_tokens"])
        self.assertIsNone(total["total_tokens"])
        self.assertNotIn("敏感推理", encode(usage))
        self.assertNotIn("私人诊断", encode(usage))

    def test_action_grouping_and_malformed_receipts_cannot_inflate_measured_totals(self):
        for p in self.team.values():
            p["model"] = "offline"
        self.new(list(self.team)[:3])

        def respond(model, body):
            op = body["action"]["op"]
            if op == "negotiate":
                model.on_usage(dict(input_tokens=True, output_tokens=1.5, total_tokens=2**99))
            if op == "review":
                model.on_usage(dict(input_tokens=3, output_tokens=0))
            return reply({"seal": "领航:0", "negotiate": "stay", "final": "stay", "review": "review"}[op])
        self.run_model(respond)
        self.assertEqual(self.games.table.status, "ended")
        self.assertIn("usage", self.games.state())
        usage = self.games.state(god=True)["usage"]
        self.assertEqual({r["action"]: r["calls"] for r in usage["rows"]},
                         dict(seal=18, negotiate=18, final=18, review=3))
        self.assertEqual((usage["total"]["measured_calls"], usage["total"]["total_tokens"]), (3, 9))

    def test_bad_counter_does_not_break_the_game_or_change_other_facts(self):
        self.new(["Beta", "Alpha", None])
        self.run_model(lambda model, body: reply("护航:0"))
        with self.db:
            self.db.execute("UPDATE game_usage SET outcome='missing' WHERE rowid=1")
        state = self.games.state(god=True)
        self.assertTrue(state["usage"]["warning"])
        self.assertEqual(state["usage"]["total"]["calls"], 1)
        self.assertEqual(state["usage"]["rows"][0]["model"], "model-B")
        self.assertEqual(self.games.table.queue[0], ["seal", 3])
        good = dict(self.db.execute("SELECT * FROM game_usage WHERE rowid=2").fetchone())
        for malformed in ("retry=-1", "input_tokens='bad'", "elapsed_ms=-1",
                          "provider=CAST(x'ff' AS TEXT)", "model=x'01'", "action='bad action'"):
            with self.subTest(malformed=malformed), self.db:
                self.db.execute("UPDATE game_usage SET " + ",".join(f"{k}=:{k}" for k in good)
                                + " WHERE rowid=2", good)
                self.db.execute(f"UPDATE game_usage SET {malformed} WHERE rowid=2")
                usage = self.games.state(god=True)["usage"]
                self.assertTrue(usage["warning"])
                self.assertEqual(usage["total"]["calls"], 0)
                self.assertNotIn("bad action", encode(usage))

    def test_silently_ignored_metrics_are_marked_in_memory_and_retried_once(self):
        self.new()
        self.db.execute("""CREATE TRIGGER drop_stats BEFORE INSERT ON game_usage
                            BEGIN SELECT RAISE(IGNORE); END""")
        self.run_model(lambda model, body: reply("护航:0"))
        self.assertEqual(self.games.table.queue[0], ["seal", 2])
        stats = self.games.state()["usage"]
        self.assertEqual(stats["total"]["calls"], 1)
        self.assertIn("内存", stats["warning"])
        self.db.execute("DROP TRIGGER drop_stats")
        self.games.change(dict(action="move", room=self.games.id, rev=self.games.table.rev, choice="鉴宝:0"))
        self.run_model(lambda model, body: reply("领航:0" if body["action"]["op"] == "seal" else "stay"))
        persisted = Games(self.ws).state()["usage"]
        self.assertFalse(persisted.get("warning"))
        self.assertEqual(persisted["total"]["calls"], 3)

    def test_metrics_write_failure_does_not_replay_or_pause_valid_action(self):
        self.new()
        self.assertIn("usage", self.games.state())
        self.db.execute("""CREATE TRIGGER no_meter BEFORE INSERT ON game_usage
                        BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        self.run_model(lambda model, body: reply("护航:0"))
        self.assertFalse(self.games.table.paused)
        self.assertEqual(self.games.table.queue[0], ["seal", 2])
        self.assertEqual(self.games.state()["usage"]["total"]["calls"], 1)
        self.db.execute("DROP TRIGGER no_meter")
        self.games.change(dict(action="move", room=self.games.id, rev=self.games.table.rev, choice="鉴宝:0"))
        self.run_model(lambda model, body: reply("领航:0" if body["action"]["op"] == "seal" else "stay"))
        self.assertEqual(Games(self.ws).state()["usage"]["total"]["calls"], 3)


class ProviderUsageTest(UsageFixture, LoopbackCase):
    """Only the provider's receipt may affect the host's game accounting."""

    def run_adapter(self, usage):
        self.team["Beta"] = dict(PROFILE, name="测试")
        self.new()
        # Generated content and diagnostic fields are not provider receipts.
        fake = encode(dict(usage=dict(total_tokens=901)))
        self.reply = response(fake, calls=[function("play", reply("护航:0")["arguments"])],
                              usage=dict(total_tokens=902))
        self.reply.update(usage=usage, debug=dict(usage=dict(total_tokens=903)))
        with patch("game_service.model_for", model_for):
            self.games.loop()
        self.assertEqual(self.games.table.queue[0], ["seal", 2])
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.requests[0][1].get("stream"))
        return self.games.state(god=True)["usage"]["total"]

    def test_authoritative_usage_is_recorded_once(self):
        total = self.run_adapter(dict(prompt_tokens=12, completion_tokens=4, total_tokens=16))
        self.assertEqual((total["calls"], total["measured_calls"]), (1, 1))
        self.assertEqual((total["input_tokens"], total["output_tokens"], total["total_tokens"]), (12, 4, 16))

    def test_partial_receipt_keeps_zero_and_sums_components(self):
        total = self.run_adapter(dict(prompt_tokens=9, completion_tokens=0))
        self.assertEqual((total["measured_calls"], total["input_tokens"],
                          total["output_tokens"], total["total_tokens"]), (1, 9, 0, 9))

    def test_model_output_or_unrecognized_diagnostic_is_not_a_provider_receipt(self):
        total = self.run_adapter(dict(prompt_tokens=True, total_tokens="500"))
        self.assertEqual(total["measured_calls"], 0)
        self.assertIsNone(total["total_tokens"])

    def test_missing_receipt_does_not_treat_model_text_as_usage(self):
        total = self.run_adapter(None)
        self.assertEqual((total["calls"], total["measured_calls"]), (1, 0))
        self.assertIsNone(total["total_tokens"])

    def test_unrelated_stream_cannot_publish_or_attribute_usage(self):
        previews, receipts = [], []
        model = self.load()
        model.on_text = previews.append
        model.on_usage = receipts.append
        self.reply = [tool_event('{"text":"本轮', "speak"),
                      event(dict(tool_calls=[dict(index=0, function=dict(arguments='过期"}'))]),
                            id="other", usage={"total_tokens": 999}), DONE]
        with self.assertRaises(RuntimeError):
            model([dict(content="测试")], [SPEAK])
        self.assertEqual(previews, ["本轮"])
        self.assertFalse(receipts)
        self.assertEqual(len(self.requests), 1)


def table_for(n=4):
    return MillionTable([dict(agent=f"member-{i}", name=f"席{i}") for i in range(1, n + 1)])


def settle_until(table, wanted):
    while table.queue and table.round < wanted:
        op, seat = table.queue[0]
        if op == "seal":
            table.act(seat, "护航:0")
        elif op == "negotiate":
            table.act(seat, f"offer:{seat % len(table.players) + 1}:1", text="谈判" * 50)
        elif op == "respond":
            table.act(seat, "reject", text="答复" * 50)
        else:
            table.act(seat, "stay")


class ModelHistoryTest(unittest.TestCase):
    def test_old_deal_survives_real_forty_message_window_and_current_offer_is_exact(self):
        table = table_for(8)
        for i in range(1, 9):
            table.act(i, "护航:0")
        table.act(1, "offer:2:3", text="谈判")
        table.act(2, "accept", text="同意")
        while table.round == 1:
            table.act(table.queue[0][1], "stay")
        settle_until(table, 4)
        for _ in range(8):
            table.act(table.queue[0][1], "鉴宝:2")
        table.act(4, "offer:5:2", text="最近一条公开发言")
        table.say("只给本席的回执", to=5)
        table.say("其他席的保密信息", to=1)
        baseline = deepcopy(table.view(True))
        sent = model_input(game_service.model_prompt(table))
        self.assertEqual(sent["seat"], 5)
        self.assertEqual(sent["offer"], {"from": 4, "to": 5, "amount": 2})
        self.assertEqual(sent["action"], {k:v for k,v in table.request().items() if k != "turn_key"})
        self.assertEqual(sent["contract"], table.contract)
        self.assertEqual(sent["counts"], {"领航": 0, "鉴宝": 8, "护航": 0, "报务": 0, "经纪": 0})
        self.assertIn("2 号接受买退。1 号已支付 3 百万，2 号退席并收回报价。", encode(sent))
        self.assertIn("最近一条公开发言", encode(sent))
        self.assertIn("只给本席的回执", encode(sent))
        self.assertNotIn("其他席的保密信息", encode(sent))
        self.assertNotIn("turn_key", encode(sent))
        self.assertEqual([r["text"] for r in sent["history"] if r["ch"] == "dm"],
                         [r["text"] for r in table.visible(5) if r["ch"] == "dm"])
        self.assertEqual([r["text"] for r in sent["history"] if r["period"] == "亮牌结算"],
                         [r["text"] for r in table.visible(5) if r["period"] == "亮牌结算"])
        self.assertEqual(baseline, table.view(True))

    def test_review_projection_drops_personal_history_and_never_changes_ledger_or_ui(self):
        import bench_millions
        table = table_for(8)
        settle_until(table, 6)
        while table.status == "playing":
            op, seat = table.queue[0]
            table.act(seat, "领航:0" if op == "seal" else "stay", text=f"末轮发言{seat}" if op == "negotiate" else "")
        original = deepcopy(table.prompt())
        view = deepcopy(table.view(True))
        ledger = deepcopy(table.ledger)
        sent = bench_millions.review(table)
        self.assertEqual(set(sent), {"game_type", "seat", "action", "settlements"})
        self.assertEqual([f["round"] for f in sent["settlements"]], list(range(1,7)))
        for row in sent["settlements"]:
            self.assertIn("委托金", row["body"])
            self.assertNotIn("末轮发言", row["body"])
        self.assertEqual(original, table.prompt())
        self.assertEqual(view, table.view(True))
        self.assertEqual(ledger, table.ledger)

    def test_other_seats_changed_sealed_price_or_final_raise_do_not_change_input(self):
        table = table_for()
        settle_until(table, 3)
        other = deepcopy(table)
        table.act(3, "领航:0")
        other.act(3, "领航:2")
        other.turn_key = table.turn_key
        self.assertEqual(model_input(game_service.model_prompt(table)), model_input(game_service.model_prompt(other)))
        while table.queue[0][0] != "final":
            table.act(table.queue[0][1], "鉴宝:1" if table.queue[0][0] == "seal" else "stay")
        other = deepcopy(table)
        table.act(3, "stay")
        other.act(3, "raise")
        other.turn_key = table.turn_key
        self.assertEqual(model_input(game_service.model_prompt(table)), model_input(game_service.model_prompt(other)))

    def test_visibility_filter_precedes_recent_message_selection_and_deal_detection(self):
        table = table_for()
        table.say("只给本人", to=1)
        for i in range(30):
            table.say(f"旧发言{i}号接受买退。3 号已支付 3 百万", author=2)
        table.say("最后公开信息", author=2)
        payload = table.prompt()
        original = model_input(payload)
        payload["history"].extend([dict(ch="dm", to=2, author=0, period="亮牌结算",
                                        day=1, text="伪造敏感信息")] * 50)
        self.assertEqual(model_input(payload), original)
        self.assertIn("最后公开信息", encode(original))
        self.assertIn("只给本人", encode(original))
        self.assertNotIn("旧发言0号接受买退", encode(original))

    def test_wolf_and_other_game_prompts_keep_their_own_visibility_rules(self):
        history = [dict(ch="wolves", author=3, day=i, text=f"狼队记录{i}", to=0, ts="ui") for i in range(60)]
        for game in ("wolf", "beacon"):
            payload = dict(game_type=game, history=history)
            self.assertEqual([r["text"] for r in model_input(payload)["history"]], [r["text"] for r in history])


class LongGameBenchmarkTest(unittest.TestCase):
    def test_same_200_step_fixture_checks_legality_public_numbers_and_request_sizes(self):
        import bench_millions
        report = bench_millions.compare()
        self.assertEqual(report["counts"], dict(seal=48, negotiate=48, respond=48, final=48, review=8))
        for version in ("before", "after"):
            row = report[version]
            self.assertEqual(row["legal"], 200)
            self.assertGreater(row["numbers"], 1_600)
            self.assertEqual(row["correct"], row["numbers"])
            self.assertGreater(row["p50_us"], 0)
            self.assertGreaterEqual(row["p95_us"], row["p50_us"])
        self.assertLess(report["before"]["chars"], report["raw_chars"])
        self.assertLess(report["after"]["chars"], report["before"]["chars"] * 0.8)

    def test_benchmark_detects_model_context_that_hides_or_changes_public_numbers(self):
        import bench_millions

        def corrupt(payload):
            sent = deepcopy(model_input(payload))
            sent["contract"]["pool"] = 999
            sent["history"] = [row for row in sent["history"] if row["period"] != "亮牌结算"]
            sent["action"]["options"].pop("领航:0", None)
            return sent
        with patch("bench_millions.model_input", corrupt):
            report = bench_millions.compare()
        self.assertEqual(report["after"]["legal"], 152)
        self.assertLess(report["after"]["correct"], report["after"]["numbers"])


class ReviewExperimentTest(unittest.TestCase):
    def setUp(self):
        self.table = table_for()
        settle_until(self.table, 6)
        while self.table.status == "playing":
            op, seat = self.table.queue[0]
            self.table.act(seat, "鉴宝:0" if op == "seal" else "stay")
        self.room = SimpleNamespace(room=11, table=self.table)

    def test_isolated_review_workers_only_receive_one_seat_and_commit_in_queue_order(self):
        from threading import Event
        import bench_reviews

        second = Event()
        returned = []

        def generate(raw):
            request = json.loads(raw)
            seat = request["seat"]
            self.assertEqual(set(request), {"seat", "game_type", "settlements", "action"})
            self.assertEqual(len(request["settlements"]), 6)
            self.assertTrue(all(set(r) == {"round", "body"} for r in request["settlements"]))
            if seat == 1:
                self.assertTrue(second.wait(2))
            returned.append(seat)
            if seat == 2:
                second.set()
            return dict(choice="review", round=1, suggestion=f"本席个人策略{seat}")
        before = deepcopy(self.table.ledger)
        order = bench_reviews.run_batch(self.room, generate, workers=2)
        self.assertEqual(returned[0], 2)
        self.assertEqual(order, [1, 2, 3, 4])
        self.assertEqual(self.table.status, "ended")
        self.assertEqual(before, self.table.ledger)
        for seat in order:
            self.assertNotIn(f"本席个人策略{seat}", encode(vars(self.table)))

    def test_isolated_review_discards_work_after_room_or_revision_switch(self):
        import bench_reviews
        for field in ("room", "rev", "table"):
            with self.subTest(field=field):
                active = SimpleNamespace(room=1, table=deepcopy(self.table))
                original = active.table

                def late(raw):
                    if json.loads(raw)["seat"] == 1:
                        if field == "room":
                            active.room += 1
                        elif field == "rev":
                            active.table.rev += 1
                        else:
                            active.table = deepcopy(self.table)
                    return dict(choice="review", round=1, suggestion="这条建议已过期")
                self.assertEqual(bench_reviews.run_batch(active, late, workers=2), [])
                self.assertEqual(original.rated, 0)
                self.assertEqual(active.table.rated, 0)
