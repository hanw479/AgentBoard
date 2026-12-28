"""Integration boundaries for the versioned PF2e ledger. No external provider or user DB."""
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from board import encode
import pf_campaign as pf
import pf_engine as engine
import pf_library
import pf_world
import trpg
import trpg_lore
from trpg_service import Campaigns
from trpg_store import decode

TEAM = {"shared": {"provider": "openai", "connection": "local", "model": "never", "instructions": "LOCAL CONFIG ONLY"}}
DEMO = dict(action="create", title="港口演武", ruleset_id="pf2e", mode="demo", gm="demo",
            seats=["demo", "demo"], builds=["scholar", "sentinel"])
AI = dict(DEMO, mode="ai", gm="shared", npc="shared", seats=["shared", "shared"])


def create(**options):
    return trpg.create(dict(DEMO, **options), TEAM)


def step(c):
    return trpg.advance(c, TEAM, threading.Event())


def wait(service, key):
    until = time.monotonic() + 8
    while time.monotonic() < until:
        state = service.state(key)
        if not state["job"] and not state["external"]:
            return state
        time.sleep(.01)
    raise AssertionError("campaign did not settle")


class CampaignTests(unittest.TestCase):
    def test_new_and_legacy_campaigns_are_separate_and_pinned(self):
        classic = trpg.create(dict(story="train", title="旧日", mode="demo", gm="demo",
                                   seats=["demo"], rounds=2), {})
        self.assertEqual(classic["ruleset_id"], "classic")
        old = {k: v for k, v in classic.items() if k not in trpg.classic_pin(classic)}
        self.assertEqual(trpg.stage(decode(encode(old))), ("character", 1))
        self.assertRaises(trpg_lore.VersionConflict, decode, encode(dict(classic, books=["shan"])))
        c = create()
        for field in ("worldbook_version", "worldbook_hash", "ruleset_version", "rules_version",
                      "dataset_fingerprint", "ruleset_id"):
            bad = deepcopy(c)
            bad["pin"][field] = "old"
            with self.subTest(field=field), self.assertRaises(trpg_lore.VersionConflict):
                decode(encode(bad))
        for change in (dict(ruleset_id="other"), dict(ruleset_version="legacy"),
                       dict(builds=["scholar", "invented"]), dict(builds=["scholar"]),
                       dict(seats=[None, None]), dict(level=99), dict(extended_world=1),
                       dict(pin={}), dict(worldbook="../../file"), dict(extended_rules="yes")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                create(**change)

    def test_one_provider_three_kinds_of_identity_uses_only_its_own_view(self):
        calls = []
        c = create(**AI)
        def answer(team, profile, prompt, payload, schema, cancel):
            self.assertEqual(profile, "shared")
            self.assertFalse(schema["additionalProperties"])
            self.assertNotIn("LOCAL CONFIG ONLY", encode(payload))
            calls.append(deepcopy(payload))
            if payload["task"] == "act":
                ident = payload["role"]["identity"]["id"]
                return dict(id="strike.p1" if ident == "foe" else "barrage.3")
            return dict(scene="旗手向选手点头示意。")
        with patch("trpg_model.invoke", side_effect=answer), patch("pf_campaign.secrets.randbelow", return_value=0):
            for _ in range(7):
                step(c)
                c = decode(encode(c))
        self.assertEqual([x["role"]["identity"]["id"] for x in calls],
                         ["gm", "p1", "gm", "p2", "gm", "foe", "gm"])
        for payload in calls:
            role = payload["role"]["identity"]["id"]
            out = encode(payload)
            for key, row in c["roles"].items():
                self.assertEqual(row["goal"] in out, key == role and role != "gm")
                self.assertEqual(row["inventory"][0] in out, key == role and role != "gm")
            self.assertNotIn("蓝色封蜡", out)
            for actor, card in payload["role"]["encounter"]["actors"].items():
                self.assertEqual("equipment" in card, actor == role)
            if payload["task"] == "judge":
                self.assertTrue(payload["rules"])
                self.assertIn("settled", payload["role"])
                event = payload["role"]["settled"]
                encounter = payload["role"]["encounter"]
                self.assertIn(event["text"], payload["history"])
                self.assertEqual(encounter["sequence"], event["sequence"])
                if "hp_after" in event:
                    self.assertEqual(encounter["actors"][event["target"]]["hp"], event["hp_after"])
        full, public = trpg.view(c, True), trpg.view(c)
        self.assertTrue(full["truth"] and full["missions"])
        self.assertIn("蓝色封蜡", encode(full["pf"]["personal"]))
        self.assertEqual(public["pf"]["details"], {})
        self.assertFalse(public["truth"] or public["missions"])
        for row in c["roles"].values():
            self.assertNotIn(row["goal"], encode(public))
            self.assertNotIn(row["inventory"][0], encode(public))
        self.assertNotIn("蓝色封蜡", encode(public))
        trace = public["pf"]["narration"]
        self.assertEqual(trace["payload_hash"], pf_library.digest(calls[-1]))
        self.assertEqual(trace["payload_bytes"], len(encode(calls[-1]).encode()))
        self.assertEqual([row["id"] for row in trace["hits"]], [row["id"] for row in calls[-1]["worldbook"]])
        self.assertEqual(trace["rules"], [row["stable_id"] for row in calls[-1]["rules"]])
        self.assertEqual(trace["tokens"]["context"], pf_world.DEFAULT_TOKENS)
        self.assertGreaterEqual(trace["elapsed_ms"], 0)
        self.assertTrue(all("text" not in row for row in trace["hits"]))
        self.assertNotIn("narration", public["history"][-1])
        for bad in (dict(payload_hash="altered"), dict(elapsed_ms=-1), dict(elapsed_ms=True),
                    dict(rules=[]), dict(hits=[]), dict(prompt="hidden")):
            draft = deepcopy(c)
            draft["history"][-1]["narration"].update(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                decode(encode(draft))
        trace["hits"].clear()
        self.assertTrue(trpg.view(c)["pf"]["narration"]["hits"])

    def test_model_cannot_edit_resolution_or_reveal_scoped_text(self):
        c = create(**AI)
        with patch("trpg_model.invoke", return_value={"scene": "船尾的铜钟响起。"}):
            step(c)
        before = deepcopy(c)
        for fake in (dict(id="strike", damage=100), dict(id="strike", target="p1"),
                     dict(id="end", cost=-1), dict(id="fireball"), dict(id=True)):
            with patch("trpg_model.invoke", return_value=fake), self.assertRaises(ValueError):
                step(c)
            self.assertEqual(c, before)
        with patch("trpg_model.invoke", return_value={"id": "barrage.1"}):
            step(c)
        pending = deepcopy(c)
        for fake in (dict(scene="HP +99"), dict(scene="完成", won=True),
                     dict(scene=c["roles"]["gm"]["goal"]),
                     dict(scene="蓝色封蜡下面是教官为补考生准备的航海推荐信。")):
            with patch("trpg_model.invoke", return_value=fake), self.assertRaises(ValueError):
                step(c)
            self.assertEqual(c, pending)

    def test_recheck_existing_provider_allowlist_on_every_invocation_after_restore(self):
        c = decode(encode(create(**AI)))
        with patch("trpg_model.invoke", return_value={"scene": "风吹起信旗。"}) as invoke:
            for change in (dict(provider="another"), dict(enabled=False), dict(model=""), dict(connection="")):
                with patch.dict(TEAM["shared"], change), self.assertRaises(pf.trpg_model.ModelUnavailable):
                    step(c)
            invoke.assert_not_called()
            with patch.dict(TEAM["shared"], connection="another-host"):
                step(c)
            invoke.assert_called_once()
            with patch.dict(TEAM["shared"], provider="another"), self.assertRaises(pf.trpg_model.ModelUnavailable):
                step(c)
            invoke.assert_called_once()
            self.assertIsNone(c["pending"])

    def test_ledger_rejects_rewritten_data_even_if_json_is_well_formed(self):
        c = create()
        step(c)
        self.assertIsNone(trpg.view(c)["pf"]["narration"])
        step(c)
        self.assertIsNotNone(c["pending"])
        bad = deepcopy(c)
        bad["pending"]["event"]["damage"] = 1000
        self.assertRaises(ValueError, decode, encode(bad))
        step(c)
        self.assertEqual(decode(encode(c)), c)
        mutations = (
            lambda x: x["combat"]["actors"]["p1"].update(slots=99),
            lambda x: x["combat"]["actors"]["p2"].update(hp=True),
            lambda x: x["history"][1]["event"].update(rule_ids=[]),
            lambda x: x["history"][1]["event"].update(hidden="spoiler"),
            lambda x: x["history"][1]["event"]["rolls"][0].update(value=1000),
            lambda x: x["history"][1].update(text=x["roles"]["gm"]["goal"]),
            lambda x: x["history"][1].update(receipt="auto-34"),
            lambda x: x["timers"]["public"]["view"].update(gm=True),
            lambda x: x["timers"].clear(),
            lambda x: x["timers"]["public"].update(turn=0),
            lambda x: x.update(public_before=None),
            lambda x: x["roles"]["p1"].update(achieved=None),
            lambda x: x["world_state"].update(status="通过"),
            lambda x: x.update(won=True),
            lambda x: x.update(turn=True),
        )
        for mutate in mutations:
            bad = deepcopy(c)
            mutate(bad)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                decode(encode(bad))

    def test_human_seat_is_limited_even_with_reveal_and_cannot_forge_choices(self):
        c = create(seats=[None, "demo"])
        step(c)
        view = trpg.view(c, True)
        self.assertEqual(view["task"], "human")
        self.assertEqual([m["seat"] for m in view["missions"]], [1])
        self.assertEqual(list(view["pf"]["details"]), ["p1"])
        self.assertFalse(view["revealed"])
        self.assertNotIn(c["roles"]["p2"]["goal"], encode(view))
        before = deepcopy(c)
        for choice in (None, {"id": "strike"}, [], "kill", "strike.p2", "bond.3"):
            with self.assertRaises(ValueError):
                pf.propose(c, choice)
        self.assertEqual(before, c)
        pf.propose(c, "barrage.2", "one")
        self.assertEqual(c["combat"], before["combat"])
        self.assertEqual(trpg.stage(c)[0], "judge")
        self.assertRaises(ValueError, pf.propose, c, "barrage.1")
        self.assertNotIn("rolls", encode(trpg.view(c)))
        step(c)
        self.assertEqual(c["combat"]["actors"]["p1"]["slots"], 2)
        self.assertEqual(c["combat"]["actions"], 1)
        self.assertRaises(ValueError, pf.propose, c, "barrage.2")
        self.assertRaisesRegex(ValueError, "已结算", pf.propose, c, "barrage.1", "one")

    def test_all_builds_finish_offline_without_model_calls(self):
        for build in engine.build_options():
            with self.subTest(build=build["id"]), patch("trpg_model.invoke", side_effect=AssertionError):
                c = create(builds=[build["id"]], seats=["demo"])
                for _ in range(400):
                    step(c)
                    if c["won"] is not None:
                        break
                self.assertIsNotNone(c["won"])
                self.assertEqual(trpg.stage(c), ("ended", 0))
                self.assertEqual(decode(encode(c)), c)
                self.assertRaises(ValueError, step, c)

    def test_explicit_numeric_receipt_cannot_block_next_implicit_choice(self):
        c = create(seats=[None, "demo"])
        step(c)
        pf.propose(c, "strike", "2")
        step(c)
        pf.propose(c, "strike")
        step(c)
        self.assertEqual(c["turn"], 2)
        self.assertEqual(decode(encode(c)), c)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "offline.db"
        self.service = self.new()

    def new(self):
        service = Campaigns(self.path, lambda: TEAM)
        service.demo_delay = 0
        self.addCleanup(service.shutdown)
        return service

    def test_cancel_between_model_response_and_reservation_has_no_draw(self):
        s = self.service
        key = s.change(AI)["id"]
        with patch("trpg_model.invoke", return_value={"scene": "钟声响起。"}):
            s.change(dict(action="prepare", id=key, rev=1))
            opened = wait(s, key)
        picked, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def choose(*args):
            picked.set()
            self.assertTrue(release.wait(4))
            return {"id": "strike"}
        with patch("trpg_model.invoke", side_effect=choose), patch("pf_campaign.secrets.randbelow") as dice:
            job = s.change(dict(action="step", id=key, rev=opened["rev"]))
            self.assertTrue(picked.wait(4))
            s.change(dict(action="pause", id=key, job=job["job"]))
            release.set()
            stopped = wait(s, key)
            dice.assert_not_called()
        self.assertEqual(stopped["game"], opened["game"])
        self.assertEqual(stopped["rev"], opened["rev"])

    def test_classic_restored_profile_switch_blocks_calls_but_manual_card_stays_local(self):
        setup = dict(action="create", mode="ai", gm="shared", seats=["shared"],
                     story="train", rounds=2, title="试车")
        hero = dict(name="明珠", job="制图师", trait="细致", bond="寻找地图", skill="洞察")
        auto = self.service.change(setup)["id"]
        human = self.service.change(dict(setup, seats=[None], hero=hero))["id"]
        restored = self.new()
        with patch.dict(TEAM["shared"], connection=""), patch("trpg_model.invoke") as call:
            restored.change(dict(id=auto, action="step", rev=1))
            blocked = wait(restored, auto)
            self.assertIn("未配置或未启用", blocked["error"])
            self.assertEqual((blocked["rev"], blocked["usage"]["calls"]), (1, 0))
            restored.change(dict(id=human, action="step", rev=1))
            first = wait(restored, human)
            self.assertEqual(first["game"]["cards"][0]["name"], hero["name"])
            restored.change(dict(id=human, action="step", rev=first["rev"]))
            second = wait(restored, human)
            self.assertEqual(second["rev"], first["rev"])
            self.assertIn("未配置或未启用", second["error"])
            call.assert_not_called()
        with patch.dict(TEAM["shared"], connection="another-host"), patch("trpg_model.invoke", return_value=hero) as call:
            restored.change(dict(id=auto, action="step", rev=1))
            self.assertEqual(wait(restored, auto)["rev"], 2)
            call.assert_called_once()

    def test_commit_replays_only_the_verified_delta_and_rejects_prior_history_or_dice_changes(self):
        archive = self.service.archive
        key = self.service.change(DEMO)["id"]
        with archive.open(key, write=True) as db:
            for rev in range(1, 5):
                _, _, c = archive.read(db, rev)
                step(c)
                archive.commit(db, rev, c)
            _, _, pending = archive.read(db, 5)
            self.assertIsNotNone(pending["pending"])
            finished = deepcopy(pending)
            step(finished)
            for alter in (lambda c: c["history"][0].update(text="改写开场"),
                          lambda c: c["history"][-1].update(receipt="auto-50"),
                          lambda c: c["history"][-1]["event"]["rolls"][0].update(value=9),
                          lambda c: c["roles"]["p2"].update(memory=[]),
                          lambda c: c["combat"]["actors"]["p1"].update(hp=1)):
                bad = deepcopy(finished)
                alter(bad)
                with self.subTest(alter=alter), self.assertRaises(ValueError):
                    archive.commit(db, 5, bad)
                self.assertEqual(archive.read(db, 5)[2], pending)
            with patch("pf_engine.apply_event", wraps=engine.apply_event) as replay:
                archive.commit(db, 5, finished)
                self.assertEqual(archive.read(db, 6)[2], finished)
                self.assertEqual(replay.call_count, 1)
                pf._VERIFIED.clear()  # New process without the digest cache.
                self.assertEqual(archive.read(db, 6)[2], finished)
                self.assertEqual(replay.call_count, 3)

    def test_mixing_valid_snapshots_cannot_grant_a_seat_or_fork_another_campaign(self):
        s = self.service
        key = s.change(DEMO)["id"]
        s.change(dict(action="mark", id=key, rev=1, label="开局"))
        other = create(seats=[None, "demo"])
        with s.archive.open(key, write=True) as db:
            db.execute("UPDATE checkpoints SET body=?", (encode(other),))
        self.assertRaisesRegex(ValueError, "校验", s.change,
                               dict(action="fork", id=key, rev=1, checkpoint=1))
        with s.archive.open(key, write=True) as db:
            db.execute("UPDATE current SET body=?", (encode(other),))
        self.assertRaisesRegex(ValueError, "校验", s.state, key)
        self.assertFalse(s.state()["recovery"])
        self.assertRaisesRegex(ValueError, "校验", s.change,
                               dict(action="recover", id=key, rev=1, checkpoint=1))

    def test_narration_budget_blocked_before_any_model_call(self):
        s = self.service
        key = s.change(AI)["id"]
        with patch.dict(TEAM["shared"], context_tokens=120), patch("trpg_model.invoke") as invoke:
            s.change(dict(action="prepare", id=key, rev=1))
            stopped = wait(s, key)
        self.assertIn("预算不足", stopped["error"])
        self.assertFalse(stopped["game"]["history"])
        invoke.assert_not_called()

    def local_book(self, name, rows):
        source = self.path.parent / f"{name}.json"
        target = self.path.parent / f"{name}.sqlite3"
        source.write_text(encode({"entries": rows}), encoding="utf-8")
        pf_library.build(target, book=source, public=True)
        return str(target)

    def test_private_constants_that_cannot_fit_block_creation_before_any_save(self):
        s = self.service
        for who in ("p1", "p2", "foe", "gm"):
            scope = (dict(visibility="gm", scope="gm") if who == "gm" else
                     dict(actor=who, visibility="character", scope="character"))
            rows = [dict(content=f"临时私密提示第{i}条。", constant=True, **scope) for i in range(11)]
            book = self.local_book(who, rows)
            with self.subTest(who=who), patch.dict(os.environ, AGENTBOARD_PF_LIBRARY=book):
                setup = dict(DEMO, seats=[None, "demo"], extended_world=True)
                self.assertRaisesRegex(ValueError, "超出数量", s.change, setup)
                self.assertEqual(s.state()["archives"], [])
                self.assertFalse(s.archive.folder.exists())

    def test_delayed_private_constants_block_only_the_new_step_and_keep_a_readable_save(self):
        s = self.service
        rows = [dict(content=f"仅一号知道的临时线索{i}。", constant=True, delay=1,
                     visibility="character", scope="character", actor="p1") for i in range(11)]
        with patch.dict(os.environ, AGENTBOARD_PF_LIBRARY=self.local_book("delayed", rows)):
            key = s.change(dict(DEMO, seats=[None, "demo"], extended_world=True))["id"]
            s.change(dict(id=key, action="prepare", rev=1))
            first = wait(s, key)
            self.assertEqual(first["game"]["task"], "human")
            with patch("pf_campaign.secrets.randbelow", side_effect=[1, 2]):
                s.change(dict(id=key, rev=first["rev"], action="act", choice="barrage.2"))
                blocked = wait(s, key)
            self.assertIn("常驻", blocked["error"])
            self.assertEqual(blocked["rev"], first["rev"]+1)
            self.assertEqual(blocked["game"]["task"], "judge")
            self.assertEqual(blocked["game"]["history"], first["game"]["history"])
            self.assertEqual(blocked["game"]["pf"]["details"]["p1"]["slots"], 3)
            self.assertNotIn("仅一号知道", encode(blocked))
            other = self.new()
            self.assertEqual(other.state(key)["game"], blocked["game"])
            self.assertEqual(other.state()["damaged"], 0)
            with patch("pf_campaign.secrets.randbelow", side_effect=AssertionError("no reroll")):
                other.change(dict(id=key, rev=blocked["rev"], action="step"))
                retried = wait(other, key)
            self.assertEqual(retried["game"], blocked["game"])
            self.assertEqual(retried["rev"], blocked["rev"])
            self.assertIn("常驻", retried["error"])

    def test_replacing_world_during_narration_preserves_revision_dice_and_usage(self):
        s = self.service
        original = self.local_book("a", [dict(content="甲本资料。", key=["旗手"], sticky=2)])
        changed = self.local_book("b", [dict(content="乙本资料。", key=["旗手"], sticky=2)])
        def snapshot(key):
            with s.archive.open(key) as db:
                return tuple(db.execute("SELECT rev,updated,body FROM current").fetchone())

        class Provider:
            def structured(self, prompt, schema, system):
                self.on_usage(dict(total_tokens=77))
                os.environ["AGENTBOARD_PF_LIBRARY"] = changed
                return encode(dict(scene="旗手举起右手。"))

        def interrupt(key, command):
            before = snapshot(key)
            with patch("trpg_model.model_for", side_effect=lambda _: Provider()):
                s.change(dict(id=key, rev=before[0], **command))
                with s.lock:
                    job = s.jobs.get(key)
                if job:
                    job.worker.join(5)
                    self.assertFalse(job.worker.is_alive())
            self.assertEqual(os.environ["AGENTBOARD_PF_LIBRARY"], changed)
            self.assertEqual(snapshot(key), before)
            self.assertRaises(trpg_lore.VersionConflict, s.state, key)
            self.assertEqual((s.state()["incompatible"], s.state()["recovery"]), (1, []))
            os.environ["AGENTBOARD_PF_LIBRARY"] = original
            state = s.state(key)
            self.assertIn("版本", state["error"])
            return state

        with patch.dict(os.environ, AGENTBOARD_PF_LIBRARY=original):
            key = s.change(dict(AI, extended_world=True, seats=[None, "shared"]))["id"]
            halted = interrupt(key, dict(action="prepare"))
            self.assertEqual(halted["game"]["history"], [])
            self.assertEqual((halted["rev"], halted["usage"]["calls"], halted["usage"]["tokens"]), (1, 1, 77))
            with patch("trpg_model.invoke", return_value={"scene": "起锚了。"}):
                s.change(dict(id=key, action="prepare", rev=1))
                opened = wait(s, key)
            with patch("trpg_model.invoke", side_effect=RuntimeError), \
                    patch("pf_campaign.secrets.randbelow", side_effect=[1, 2]):
                s.change(dict(id=key, rev=opened["rev"], action="act", request_id="kept", choice="barrage.2"))
                pending = wait(s, key)
            self.assertEqual(pending["game"]["task"], "judge")
            with patch("pf_campaign.secrets.randbelow", side_effect=AssertionError("no redraw")):
                halted = interrupt(key, dict(action="step"))
                self.assertEqual(halted["game"], pending["game"])
                self.assertEqual((halted["usage"]["calls"], halted["usage"]["tokens"]), (2, 154))
                with patch("trpg_model.invoke", return_value={"scene": "旗手举起右手。"}):
                    s.change(dict(id=key, rev=halted["rev"], action="step"))
                    done = wait(s, key)
            self.assertEqual(done["game"]["turn"], 1)
            self.assertEqual(done["game"]["pf"]["details"]["p1"]["slots"], 2)
            self.assertEqual(done["game"]["history"][-1]["event"]["damage"], 7)
            self.assertNotIn("乙本资料", encode(done))
            self.assertIn("甲本资料", encode(done))
            self.assertEqual(self.new().state(key)["game"], done["game"])

    def test_failed_narration_survives_process_restart_and_pending_fork(self):
        s = self.service
        key = s.change(dict(AI, seats=[None, "shared"]))["id"]
        with patch("trpg_model.invoke", return_value={"scene": "铜钟响起。"}):
            s.change(dict(id=key, action="prepare", rev=1))
            opened = wait(s, key)
        self.assertEqual(opened["game"]["task"], "human")
        action = dict(action="act", id=key, rev=opened["rev"], request_id="u01", choice="barrage.2")
        with patch("pf_campaign.secrets.randbelow", side_effect=[1, 2]) as dice, \
                patch("trpg_model.invoke", side_effect=RuntimeError("untrusted provider error")):
            s.change(action)
            failed = wait(s, key)
            self.assertEqual(dice.call_count, 2)
        self.assertTrue(failed["error"])
        self.assertNotIn("untrusted", encode(failed))
        self.assertEqual(failed["game"]["pf"]["combat"], opened["game"]["pf"]["combat"])
        self.assertEqual(failed["game"]["task"], "judge")
        self.assertEqual(failed["game"]["pf"]["details"]["p1"]["slots"], 3)
        self.assertRaisesRegex(ValueError, "进度已改变", s.change, action)
        s.change(dict(action="mark", id=key, rev=failed["rev"], label="待叙述"))
        s.shutdown()
        fresh = self.new()
        with patch("pf_campaign.secrets.randbelow", side_effect=AssertionError("reroll")), \
                patch("trpg_model.invoke", return_value={"scene": "靶心亮了一下。"}):
            branch = fresh.change(dict(action="fork", id=key, rev=failed["rev"], checkpoint=1))["id"]
            for ident in (key, branch):
                self.assertEqual(fresh.state(ident)["game"]["task"], "judge")
                rev = fresh.state(ident)["rev"]
                fresh.change(dict(action="step", id=ident, rev=rev))
                after = wait(fresh, ident)
                self.assertEqual(after["error"], "")
                self.assertEqual(after["game"]["turn"], 1)
                self.assertEqual(after["game"]["pf"]["details"]["p1"]["slots"], 2)
                self.assertEqual(after["game"]["pf"]["combat"]["actions"], 1)
                event = after["game"]["history"][-1]["event"]
                self.assertEqual([r["value"] for r in event["rolls"]], [2, 3])
                self.assertEqual(event["damage"], 7)
                self.assertRaisesRegex(ValueError, "已结算", fresh.change,
                                       dict(action, id=ident, rev=after["rev"], choice="strike"))
            original = fresh.state(key)
            fresh.change(dict(action="act", id=branch, choice="end", rev=after["rev"]))
            wait(fresh, branch)
            self.assertEqual(original, fresh.state(key))
        self.assertFalse(self.path.exists())

    def test_two_hosts_and_altered_versions_are_explicit(self):
        s = self.service
        key = s.change(DEMO)["id"]
        other = self.new()
        other.change(dict(action="prepare", id=key, rev=1))
        opened = wait(other, key)
        self.assertEqual(s.state(key), opened)
        s.change(dict(id=key, action="mark", rev=opened["rev"], label="有效快照"))
        opened = other.state(key)
        self.assertRaisesRegex(ValueError, "进度已改变", s.change, dict(action="step", id=key, rev=1))
        for extra in (dict(ruleset_id="classic"), dict(hp=40), dict(rolls=[20])):
            self.assertRaises(ValueError, s.change, dict(id=key, action="step", rev=opened["rev"], **extra))
        self.assertEqual(s.state(key), opened)
        with s.archive.open(key, write=True) as db:
            rev, _, data = s.archive.read(db)
            data["pin"]["worldbook_hash"] = "bad"
            self.assertRaises(trpg_lore.VersionConflict, s.archive.commit, db, rev, data)
            db.execute("UPDATE current SET body=?", (encode(data),))
        self.assertRaisesRegex(ValueError, "校验", other.state, key)
        damaged = other.state()
        self.assertEqual((damaged["damaged"], damaged["incompatible"]), (1, 0))
        self.assertEqual(damaged["recovery"][0]["id"], key)
        original = s.archive.path(key).read_bytes()
        recovery = dict(id=key, action="recover", checkpoint=1, rev=opened["rev"])
        restored = other.change(recovery)["id"]
        self.assertEqual(other.state(restored)["game"]["history"], opened["game"]["history"])
        self.assertEqual(s.archive.path(key).read_bytes(), original)
        with s.archive.open(key, write=True) as db:
            db.execute("UPDATE pf_integrity SET checksum=? WHERE point=0", (pf_library.digest(data),))
        self.assertRaisesRegex(trpg_lore.VersionConflict, "指纹", other.state, key)
        self.assertRaises(trpg_lore.VersionConflict, other.change, recovery)
        index = other.state()
        self.assertEqual([row["id"] for row in index["archives"]], [restored])
        self.assertEqual((index["incompatible"], index["damaged"], index["recovery"]), (1, 0, []))
