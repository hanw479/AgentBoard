"""Local storage and service boundaries with synthetic profiles and no provider requests."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import trpg
from trpg_service import Campaigns

TEAM = {"pilot": {"provider": "openai", "connection": "local", "model": "none", "enabled": True}}
AI = dict(action="create", story="train", title="甲", mode="ai", gm="pilot", seats=["pilot"], rounds=2)
DEMO = dict(AI, mode="demo", gm="demo", seats=["demo", "demo"])


def standin(team, actor, system, payload, schema, cancel):
    return trpg.offline(dict(payload, seed=0))


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.board = Path(self.tmp.name) / "演练 & 1.db"
        self.s = self.service()
        mock = patch("trpg_model.invoke", side_effect=standin)
        self.fake = mock.start()
        self.addCleanup(mock.stop)
        self.original = mock

    def service(self):
        service = Campaigns(self.board, lambda: TEAM)
        service.demo_delay = 0
        self.addCleanup(service.shutdown)
        return service

    def create(self, **changes):
        return self.s.change(dict(DEMO, **changes))["id"]

    def action(self, key, action, **changes):
        rev = self.s.state(key)["rev"]
        return self.s.change(dict(dict(id=key, rev=rev, action=action), **changes))

    def stopped(self, key):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = self.s.state(key)
            if not state["job"]:
                return state
            time.sleep(.01)
        self.fail("background job did not settle")

    def advance(self, key, action="step", **changes):
        self.action(key, action, **changes)
        state = self.stopped(key)
        self.assertEqual(state["error"], "")
        return state

    def test_timeout_preserves_the_pending_turn_for_an_explicit_retry(self):
        from streaming import ModelTimeout
        key = self.create(**AI)
        start = self.advance(key, "prepare")
        self.fake.side_effect = ModelTimeout("private-prompt")
        self.fake.reset_mock()
        self.action(key, "step")
        paused = self.stopped(key)
        self.assertIn("超时", paused["error"])
        self.assertNotIn("private-prompt", paused["error"])
        self.assertEqual(paused["game"], start["game"])
        self.assertEqual(paused["rev"], start["rev"])
        self.fake.assert_called_once()
        self.fake.side_effect = standin
        self.assertEqual(self.advance(key)["game"]["turn"], 1)

    def test_demo_all_stages_and_independent_resume(self):
        ids = [self.create(story=s["id"], title=s["title"]) for s in trpg.STORIES]
        self.assertEqual(self.s.state(ids[0])["game"]["task"], "character")
        self.assertFalse(self.board.exists())
        self.assertEqual(len(list(self.s.archive.folder.glob("*.sqlite3"))), len(ids))
        self.assertEqual(self.advance(ids[0])["rev"], 2)
        self.assertEqual(self.s.state(ids[1])["rev"], 1)
        for key in ids:
            state = self.advance(key, "prepare")
            self.assertEqual(state["game"]["task"], "act")
            self.assertEqual(state["game"]["missions"], [])
            self.assertNotEqual(self.s.state(key, reveal=True)["game"]["truth"], "")
            with patch("trpg.secrets.randbelow", return_value=19):
                state = self.advance(key)
            self.assertEqual(state["game"]["history"][-1]["roll"]["die"], 20)
            self.assertEqual(state["game"]["turn"], 1)
            self.assertEqual(self.service().state(key), state)
            state = self.advance(key, "run")
            self.assertEqual(state["game"]["task"], "ended")
            self.assertEqual(state["game"]["turn"], 4)
            self.assertEqual(len(state["game"]["missions"]), 2)
            self.assertEqual(len(state["game"]["history"]), 10)
            self.assertRaises(ValueError, self.action, key, "run")
            self.assertRaises(ValueError, self.action, key, "act", text="撤回")
        self.assertFalse(self.fake.called)

    def test_commit_bookmark_fork_preserves_original_and_private_state(self):
        key = self.create()
        self.advance(key, "prepare")
        state = self.advance(key)
        self.action(key, "mark", label="岔路口")
        self.action(key, "mark", label="桥头")
        self.assertEqual(len(self.s.state(key)["checkpoints"]), 1)
        before = self.advance(key, "run")
        self.assertEqual(before["checkpoints"][0]["label"], "桥头")
        other = self.action(key, "fork", checkpoint=before["checkpoints"][0]["id"])["id"]
        self.assertNotEqual(key, other)
        branch = self.s.state(other)
        self.assertEqual(branch["game"]["history"], state["game"]["history"])
        self.assertEqual(branch["game"]["missions"], [])
        self.assertEqual(branch["checkpoints"], [])
        self.assertEqual(self.s.state(key), before)
        self.assertEqual(self.advance(other)["game"]["turn"], 2)
        self.assertEqual(self.s.state(key), before)
        self.assertRaises(ValueError, self.action, key, "fork", checkpoint=999)

    def test_human_action_committed_once_and_waits_for_player(self):
        key = self.create(seats=[None, "demo"])
        state = self.advance(key, "run")
        self.assertEqual(state["game"]["task"], "human")
        self.assertEqual(self.s.state(key, True)["game"]["truth"], "")
        self.assertEqual(len(state["game"]["missions"]), 1)
        self.assertRaises(ValueError, self.action, key, "run")
        self.assertRaises(ValueError, self.action, key, "act", text=" ")
        text = "贴在窗边听听哪边的风更响"
        next_state = self.advance(key, "act", text=text)
        self.assertEqual(next_state["game"]["history"][-2]["text"], text)
        self.assertEqual(next_state["game"]["turn"], 1)
        self.assertRaises(ValueError, self.action, key, "act", text=text, rev=state["rev"])
        self.assertEqual(self.advance(key, "run")["game"]["task"], "human")
        self.assertEqual(self.s.state(key)["game"]["history"].count(next_state["game"]["history"][1]), 1)

    def test_failed_judge_retries_pending_action_not_actor(self):
        def fail_once(*args):
            if args[3]["task"] == "judge":
                raise RuntimeError("sensitive: " + args[3]["goal"])
            return standin(*args)
        key = self.create(**AI)
        self.fake.side_effect = fail_once
        self.action(key, "run")
        state = self.stopped(key)
        self.assertTrue(state["error"])
        self.assertNotIn("sensitive", json.dumps(state))
        self.assertFalse(state["game"]["revealed"])
        self.assertEqual(state["game"]["task"], "judge")
        self.assertEqual(state["game"]["turn"], 0)
        self.assertEqual(state["game"]["history"][-1]["kind"], "act")
        self.fake.side_effect = standin
        self.s = self.service()
        self.assertEqual(self.s.state(key)["game"], state["game"])
        state = self.advance(key)
        self.assertEqual(state["game"]["turn"], 1)
        self.assertEqual([call.args[3]["task"] for call in self.fake.call_args_list],
                         ["character", "opening", "act", "judge", "judge"])

    def test_no_ending_or_reveal_after_gm_failure(self):
        key = self.create(**dict(AI, rounds=1))
        self.advance(key, "prepare")
        self.advance(key)
        self.fake.side_effect = ValueError("bad output")
        self.action(key, "run")
        state = self.stopped(key)
        self.assertTrue(state["error"])
        self.assertEqual(state["game"]["task"], "ending")
        self.assertIsNone(state["game"]["won"])
        self.assertFalse(state["game"]["truth"])
        self.assertEqual(state["game"]["missions"], [])
        self.fake.side_effect = standin
        self.assertEqual(self.advance(key)["game"]["task"], "ended")

    def test_cancel_late_reply_concurrent_reader_and_other_instances(self):
        entered, release = threading.Event(), threading.Event()
        def block(*args):
            entered.set()
            release.wait(4)
            return standin(*args)
        key = self.create(**AI)
        other = self.create()
        cold = self.service()
        self.fake.side_effect = block
        job = self.action(key, "run")["job"]
        try:
            self.assertTrue(entered.wait(1))
            self.assertEqual(self.s.state(key)["rev"], 1)
            self.assertRaises(ValueError, self.action, key, "step")
            self.assertRaises(ValueError, self.action, key, "pause", job="stale-job")
            self.assertEqual(cold.state(key)["rev"], 1)
            self.assertRaises(ValueError, cold.change, dict(id=key, action="step", rev=1))
            self.assertEqual(self.advance(other)["rev"], 2)
            self.action(key, "pause", job=job)
            self.assertTrue(self.s.state(key)["stopping"])
        finally:
            release.set()
        self.assertEqual(self.stopped(key)["rev"], 1)
        self.assertFalse(self.s.state(key)["error"])
        self.assertEqual(self.fake.call_count, 1)
        self.fake.side_effect = standin
        self.assertEqual(self.advance(key)["rev"], 2)

    def test_invalid_paths_damaged_archive_and_stale_writes(self):
        key = self.create()
        for bad in ("../outside", "..\\project.db", "a" * 32, 3, ["a"], " "):
            with self.assertRaises(ValueError):
                self.s.change(dict(id=bad, action="run", rev=1))
        for rev in (True, 0, "1", None, 2):
            self.assertRaises(ValueError, self.action, key, "step", rev=rev)
        self.assertRaises(ValueError, self.action, key, "hack")
        self.s.archive.path("a" * 32).write_text("broken", encoding="utf-8")
        self.assertEqual(self.s.state()["damaged"], 1)
        self.assertEqual([item["id"] for item in self.s.state()["archives"]], [key])
        self.assertEqual(self.advance(key)["rev"], 2)
        self.assertFalse(self.board.exists())

    def test_entire_run_owns_lease_even_between_commits(self):
        key = self.create()
        self.s.demo_delay = 5
        other = self.service()
        job = self.action(key, "run")["job"]
        for _ in range(120):
            if other.state(key)["rev"] == 2:
                break
            time.sleep(.01)
        view = other.state(key)
        self.assertEqual(view["rev"], 2)
        self.assertTrue(view["external"])
        self.assertTrue(other.state()["archives"][0]["running"])
        self.assertRaisesRegex(ValueError, "另一服务", other.change, dict(action="step", id=key, rev=2))
        self.action(key, "pause", job=job)
        self.stopped(key)
        self.assertFalse(other.state(key)["external"])
        self.s = other
        self.assertEqual(self.advance(key)["rev"], 3)

    def test_interrupted_writer_releases_lease_and_rolls_back_only_the_uncommitted_stage(self):
        import subprocess
        import sys

        key = self.create(seats=[None], rounds=1)
        self.advance(key, "prepare")
        with self.s.archive.open(key, write=True) as db:
            rev, _, c = self.s.archive.read(db)
            trpg.propose(c, "我沿着车轮前的脚印查找失踪的乘客。")
            self.s.archive.commit(db, rev, c)
        before = self.s.state(key)
        self.assertEqual(before["game"]["task"], "judge")
        # Only the disposable child exits, with the lease and a write transaction still open.
        child = """
import os, sys
from trpg_store import Archive
store = Archive(sys.argv[1])
lease = store.claim(sys.argv[2])
with store.open(sys.argv[2], write=True) as db:
    db.execute('UPDATE current SET rev=rev+1, body=?', ('{}',))
    os._exit(17)
"""
        proc = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", child, str(self.board), key],
                              cwd=Path(__file__).resolve().parent, timeout=15)
        self.assertEqual(proc.returncode, 17)
        self.assertEqual(self.service().state(key), before)
        result = self.advance(key, "run")["game"]
        self.assertEqual([e["kind"] for e in result["history"]], ["opening", "act", "outcome", "ending"])
        self.assertFalse(self.board.exists())

    def test_shutdown_cancels_inflight_and_releases_lock(self):
        started, cleaned = threading.Event(), threading.Event()
        def hanging(*args):
            started.set()
            args[-1].wait(3)
            time.sleep(.02)
            cleaned.set()
            raise RuntimeError("cancelled")
        self.fake.side_effect = hanging
        key = self.create(**AI)
        self.action(key, "run")
        self.assertTrue(started.wait(1))
        self.s.shutdown()
        self.assertTrue(cleaned.is_set())
        other = self.service().state(key)
        self.assertFalse(other["job"] or other["external"])
        self.assertEqual(other["rev"], 1)

    def test_missing_profiles_do_not_prevent_offline_play(self):
        def unavailable():
            raise FileNotFoundError
        self.s.config = unavailable
        self.assertEqual(self.s.state()["agents"], [])
        self.assertRaises(ValueError, self.create, **AI)
        self.assertEqual(self.advance(self.create(), "run")["game"]["task"], "ended")

    def test_numeric_usage_counts_provider_receipts_and_failed_calls_per_branch(self):
        self.original.stop()
        key = self.create(**AI)
        class Provider:
            def structured(self, prompt, schema, rules):
                self.on_usage(dict(input_tokens=11, output_tokens=4, secret="hidden"))
                return json.dumps(trpg.offline(dict(json.loads(prompt), seed=1)))
        with patch("trpg_model.model_for", side_effect=lambda board: Provider()):
            s = self.advance(key)
            self.assertEqual(s["usage"]["calls"], 1)
            self.assertEqual(s["usage"]["tokens"], 15)
            self.assertNotIn("hidden", json.dumps(s))
            self.action(key, "mark", label="捏人完成")
            branch = self.action(key, "fork", checkpoint=1)["id"]
            self.assertEqual(self.s.state(branch)["usage"]["calls"], 0)
            with patch.object(Provider, "structured", side_effect=RuntimeError):
                self.action(key, "step")
                bad = self.stopped(key)
                self.assertEqual(bad["usage"]["calls"], 2)
                self.assertEqual(bad["usage"]["measured"], 1)
                self.assertEqual(bad["usage"]["tokens"], 15)
                self.assertEqual(bad["rev"], s["rev"])

    def test_one_incomplete_document_or_bad_timestamp_cannot_break_the_list(self):
        first = self.create()
        for column, value in (("body", '{"version":1}'), ("updated", b"binary"), ("body", '["x"]')):
            key = self.create()
            with self.s.archive.open(key, write=True) as db:
                db.execute(f"UPDATE current SET {column}=?", (value,))
            self.assertRaises(ValueError, self.s.state, key)
        state = self.s.state()
        self.assertEqual(state["damaged"], 3)
        self.assertEqual([x["id"] for x in state["archives"]], [first])

    def test_archived_roll_is_verified_not_rerolled(self):
        key = self.create(seats=["demo"], rounds=1)
        self.advance(key, "run")
        with self.s.archive.open(key, write=True) as db:
            rev, _, campaign = self.s.archive.read(db)
            roll = campaign["history"][2]["roll"]
            roll["passed"] = not roll["passed"]
            self.s.archive.commit(db, rev, campaign)
        with patch("trpg.secrets.randbelow", side_effect=AssertionError("unexpected roll")):
            self.assertRaises(ValueError, self.s.state, key)
            self.assertEqual(self.s.state()["damaged"], 1)

    def test_untrusted_events_or_private_data_cannot_reenter_public_history(self):
        key = self.create()
        self.advance(key, "prepare")
        self.advance(key)
        self.action(key, "mark", label="安全")
        with self.s.archive.open(key, write=True) as db:
            _, _, good = self.s.archive.read(db)
            for mutate in (
                lambda c: c["history"][0].update(secret=c["truth"]),
                lambda c: c["history"][1].update(text=c["goals"][1]),
                lambda c: c["history"][2].update(reason=c["truth"]),
                lambda c: c["achieved"].__setitem__(1, True),
                lambda c: c["goals"].__setitem__(1, c["goals"][0]),
                lambda c: c["cards"][1].update(name=c["cards"][0]["name"]),
            ):
                damaged = json.loads(json.dumps(good))
                mutate(damaged)
                db.execute("UPDATE checkpoints SET body=?", (json.dumps(damaged),))
                self.assertRaises(ValueError, self.s.archive.rewind, db, 1)
        self.assertRaises(ValueError, self.action, key, "fork", checkpoint=1)
        self.assertEqual(len(self.s.state()["archives"]), 1)
        self.assertNotIn(good["truth"], json.dumps(self.s.state(key), ensure_ascii=False))

    def test_host_rejects_cross_seat_leaks_before_opening_is_published(self):
        key = self.create(**dict(AI, seats=["pilot", None]))
        self.advance(key)
        self.advance(key)
        for secret in ("幕后真相", "二号的信物"):
            self.fake.side_effect = None
            self.fake.return_value = dict(scene="站台上空无一人", truth="幕后真相",
                                          goal_1="你还知道"+secret, goal_2="二号的信物")
            self.action(key, "step")
            bad = self.stopped(key)
            self.assertTrue(bad["error"])
            self.assertEqual(bad["game"]["task"], "opening")
            self.assertEqual(bad["game"]["history"], [])
            self.assertFalse(bad["game"]["missions"] or bad["game"]["truth"])

    def test_creation_cannot_publish_after_config_load_was_overtaken_by_shutdown(self):
        def slow_config():
            self.s.shutdown()
            return TEAM
        self.s.config = slow_config
        self.assertRaisesRegex(ValueError, "关闭", self.create, **AI)
        self.assertFalse(self.s.archive.folder.exists())

    def test_failed_worker_start_keeps_submitted_action_and_allows_a_judge_retry(self):
        key = self.create(seats=[None], rounds=1)
        state = self.advance(key, "prepare")
        with patch("trpg_service.threading.Thread.start", side_effect=RuntimeError):
            with self.assertRaisesRegex(ValueError, "行动已保存"):
                self.action(key, "act", text="我到列车尽头检查车钩。")
        saved = self.s.state(key)
        self.assertEqual(saved["rev"], state["rev"] + 1)
        self.assertEqual(saved["game"]["task"], "judge")
        self.assertIn("行动已保存", saved["error"])
        self.assertFalse(saved["external"] or saved["job"])
        outcome = self.advance(key, "run")
        self.assertFalse(outcome["error"])
        self.assertEqual([e["kind"] for e in outcome["game"]["history"]], ["opening","act","outcome","ending"])

    def test_disabled_actor_can_be_restored_without_an_unbilled_attempt_or_lost_turn(self):
        key = self.create(**AI)
        before = self.advance(key, "prepare")
        self.assertEqual(before["game"]["task"], "act")
        self.s.config = lambda: {}
        self.original.stop()
        with patch("trpg_model.model_for") as model:
            self.action(key, "step")
            paused = self.stopped(key)
            model.assert_not_called()
        self.assertIn("未配置或未启用", paused["error"])
        self.assertEqual((paused["rev"], paused["usage"]), (before["rev"], before["usage"]))
        self.s.config = lambda: TEAM
        with patch("trpg_model.invoke", side_effect=standin):
            after = self.advance(key)
        self.assertEqual(after["game"]["turn"], 1)
        self.assertFalse(after["error"])

    def test_slow_archive_listing_does_not_hold_the_other_campaign_lock(self):
        self.create()
        checked = []
        def inspect_lock(key):
            def reader():
                if self.s.lock.acquire(timeout=1):
                    checked.append(key)
                    self.s.lock.release()
            worker = threading.Thread(target=reader)
            worker.start()
            worker.join(2)
            return False
        with patch.object(self.s.archive, "busy", side_effect=inspect_lock):
            rows = self.s.state()["archives"]
        self.assertEqual(checked, [rows[0]["id"]])

    def test_good_checkpoint_can_rescue_a_broken_current_without_overwriting_it(self):
        key = self.create()
        self.advance(key, "prepare")
        self.action(key, "mark", label="站台")
        self.advance(key)
        good = self.s.state(key, reveal=True)
        self.action(key, "mark", label="已检定")
        req = dict(action="recover", id=key, checkpoint=2, rev=good["rev"])
        self.assertRaises(ValueError, self.s.change, req)
        self.assertEqual(self.s.state()["recovery"], [])
        with self.s.archive.open(key, write=True) as db:
            db.execute("UPDATE current SET body='{}'")
            db.execute("UPDATE checkpoints SET body='{}' WHERE id=1")
        old_bytes = self.s.archive.path(key).read_bytes()
        self.assertRaises(ValueError, self.s.change, dict(req, action="run"))
        info = self.s.state()
        self.assertEqual((info["archives"], info["damaged"]), ([], 1))
        self.assertEqual(len(info["recovery"]), 1)
        item, = info["recovery"]
        self.assertEqual(item["id"], key)
        self.assertEqual([x["label"] for x in item["checkpoints"]], ["已检定"])
        visible = json.dumps(info, ensure_ascii=False)
        self.assertNotIn(good["game"]["truth"], visible)
        for mission in good["game"]["missions"]:
            self.assertNotIn(mission["goal"], visible)
        self.assertRaises(ValueError, self.s.change, dict(req, rev=1))
        self.assertRaises(ValueError, self.s.change, dict(req, checkpoint=1))
        other = self.service()
        lease = other.archive.claim(key)
        try:
            self.assertRaises(ValueError, self.s.change, req)
        finally:
            lease.close()
        with patch("trpg.secrets.randbelow", side_effect=AssertionError("reroll")):
            new = self.s.change(req)["id"]
            result = other.state(new, reveal=True)
        self.assertNotEqual(key, new)
        self.assertEqual(result["rev"], 1)
        for field in ("history", "turn", "cards", "truth", "missions", "progress"):
            self.assertEqual(result["game"][field], good["game"][field])
        self.assertFalse(other.state(new)["game"]["truth"])
        self.assertEqual(self.s.archive.path(key).read_bytes(), old_bytes)
        self.assertEqual(self.advance(new, "run")["game"]["task"], "ended")

    def test_archive_becomes_visible_only_after_commit_and_failed_creation_leaves_no_file(self):
        import trpg_store
        other = self.service()
        def interrupted(value):
            observed = other.state()
            self.assertEqual(observed["damaged"], 0)
            self.assertFalse(observed["archives"])
            raise OSError("simulated data write failure")
        with patch.object(trpg_store, "encode", side_effect=interrupted):
            self.assertRaises(OSError, self.create)
        self.assertFalse(list(self.s.archive.folder.iterdir()))
        key = self.create()
        self.assertEqual(other.state()["archives"][0]["id"], key)
