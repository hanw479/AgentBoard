"""Fresh installs, host-only connection references and old offline trees."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from board import encode, read_profiles
from game_catalog import eligible
from live import model_for
from server import Workspace, initialize_profiles
import server
import setup_worktree
import trpg


class PortableWorkspace(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = self.root / "project.db"
        self.path = self.root / "profiles.json"
        self.sample = self.root / "profiles.example.json"
        self.sample.write_bytes(Path(__file__).with_name(self.sample.name).read_bytes())

    def test_first_run_is_offline_and_preserves_any_existing_profile(self):
        with patch("socket.create_connection", side_effect=AssertionError("external call")):
            initialize_profiles(self.root)
            self.assertEqual(self.sample.read_bytes(), self.path.read_bytes())
            self.assertFalse(self.db.exists())
            ws = Workspace(self.db, self.path)
            self.assertEqual(ws.state(None, 0, "chat")["agent"], "Alpha")
            self.assertEqual(trpg.agents(ws.config()), [])
            for member in ws.config().values():
                self.assertFalse({"provider", "connection", "model"} & member.keys())
            custom = encode({"personal": dict(name="手写", task_tools=[])}).encode()
            self.path.write_bytes(custom)
            initialize_profiles(self.root)
            self.assertEqual(self.path.read_bytes(), custom)

    def test_failed_profile_copy_leaves_no_file_and_can_be_retried(self):
        with patch("server.os.fsync", side_effect=OSError("write interrupted")), self.assertRaises(OSError):
            initialize_profiles(self.root)
        self.assertEqual(list(self.root.iterdir()), [self.sample])
        initialize_profiles(self.root)
        self.assertEqual(self.path.read_bytes(), self.sample.read_bytes())

    def test_profile_created_during_bootstrap_wins_the_race(self):
        def concurrent_save(fd):
            self.path.write_bytes(b"already saved")

        with patch("server.os.fsync", side_effect=concurrent_save):
            initialize_profiles(self.root)
        self.assertEqual(self.path.read_bytes(), b"already saved")
        self.assertCountEqual(self.root.iterdir(), [self.path, self.sample])

    def test_never_pair_restored_data_with_the_example(self):
        for file in (self.db, self.root / "project.db-wal", self.root / "project.db.campaigns"):
            with self.subTest(name=file.name):
                file.touch()
                with self.assertRaisesRegex(ValueError, "恢复"):
                    initialize_profiles(self.root)
                self.assertFalse(self.path.exists())
                file.unlink()

    def launch(self, inspect, *args):
        with (patch.object(server, "ROOT", self.root), patch.object(server, "PROFILES", self.path),
              patch("sys.argv", ["server.py", "--port", "0", *args]),
              patch.object(server.ThreadingHTTPServer, "serve_forever", inspect),
              patch.object(server, "print", create=True)):
            server.main()

    def test_fresh_campaign_host_can_open_the_workbench_after_playing_offline(self):
        games = []

        def start(http):
            self.assertFalse(self.db.exists())
            demo = dict(action="create", story="train", title="先开独立入口", mode="demo",
                        gm="demo", seats=["demo", "demo"], rounds=1)
            games.append(http.workspace.campaigns["/api/campaign"].change(demo)["id"])

        def reopen(http):
            service = http.workspace.campaigns["/api/campaign"]
            self.assertEqual(service.state(games[0])["game"]["title"], "先开独立入口")
            self.assertEqual(http.workspace.state(None, 0, "chat")["agent"], "Alpha")

        self.launch(start, "--campaigns-only")
        self.assertFalse(self.db.exists())
        self.launch(reopen)
        self.assertEqual(self.path.read_bytes(), self.sample.read_bytes())

    def test_standalone_preserves_missing_profiles_for_explicit_paths_or_old_data(self):
        def check(http):
            self.assertIsInstance(http.workspace, server.CampaignHost)
            self.assertFalse(self.path.exists())

        self.launch(check, "--campaigns-only", "--db", str(self.db))
        self.launch(check, "--campaigns-only", "--profiles", str(self.path))
        for name in ("project.db", "project.db-wal", "project.db.campaigns"):
            with self.subTest(name=name):
                item = self.root / name
                if name.endswith(".campaigns"):
                    item.mkdir(exist_ok=True)
                else:
                    item.touch()
                self.launch(check, "--campaigns-only")
                with self.assertRaisesRegex(ValueError, "恢复"):
                    self.launch(check)
                self.assertFalse(self.path.exists())
                if item.is_file():
                    item.unlink()

    def test_modified_example_cannot_add_a_live_connection(self):
        self.sample.write_text(encode({"member": dict(name="甲", task_tools=[], provider="openai",
                                                       model="fixture", connection="local")}), "utf8")
        with self.assertRaises(ValueError):
            initialize_profiles(self.root)
        self.assertFalse(self.path.exists())

    def test_an_already_initialized_worktree_retains_its_old_example(self):
        app = self.root / "AgentBoard"
        app.mkdir()
        (self.root / ".git").touch()
        paths = [self.root, self.root / "tree-git", self.root / "common"]
        before = encode({"previous": dict(name="旧版", task_tools=[])}).encode()
        path = app / "profiles.json"
        path.write_bytes(before)
        with (patch.object(setup_worktree, "APP", app), patch.object(setup_worktree, "SAMPLE", self.sample),
              patch("subprocess.check_output", return_value="\n".join(map(str, paths)))):
            with self.assertRaisesRegex(SystemExit, "left intact"):
                setup_worktree.setup()
        self.assertEqual(path.read_bytes(), before)

    def test_static_membership_does_not_require_the_connection_file_or_disclose_it(self):
        good = dict(name="自选", task_tools=[], model="fixture", provider="openai", connection="host-only")
        rejected = [dict(good, enabled=False), dict(good, provider="unsupported"), dict(good, model=""),
                    dict(good, connection=""), dict(good, connection="../invalid"), dict(good, headers={})]
        team = {"custom": good, **{f"invalid{i}": p for i, p in enumerate(rejected)}}
        self.path.write_text(encode(team), "utf8")
        with patch.dict("os.environ", AGENTBOARD_OPENAI_CONFIG=str(self.root / "not-installed.json")):
            self.assertEqual(read_profiles(self.path), team)
            ws = Workspace(self.db, self.path)
            self.assertNotIn("host-only", encode(ws.state(None, 0, "chat")))
            self.assertEqual(trpg.agents(team), ["custom"])
            for kind in ("wolf", "millions", "beacon"):
                self.assertEqual({c["id"] for c in ws.games.cast(game_type=kind)["players"]}, {"custom"})
            with self.assertRaises(ValueError):
                model_for(SimpleNamespace(team=team, me="invalid1"))
            before = self.path.read_bytes()
            with self.assertRaises(ValueError):
                ws.save("invalid1", dict(model="fixture", timeout=90, steps=6, task_tools=[]))
            self.assertEqual(before, self.path.read_bytes())

    def test_openai_timeout_validation_matches_both_game_entries(self):
        from openai_model import ConnectionConfigError, OpenAIModel
        profile = dict(name="测试", provider="openai", connection="local", model="fixture")
        for timeout in (False, 0, 601, "120", None, -1, float("inf"), float("nan"), 0.1, 600):
            with self.subTest(timeout=timeout):
                team = {"member": dict(profile, timeout=timeout)}
                try:
                    OpenAIModel("fixture", base_url="http://127.0.0.1:1/v1", timeout=timeout)
                except ConnectionConfigError:
                    expected = False
                else:
                    expected = True
                self.assertEqual(bool(trpg.agents(team)), expected)
                self.assertEqual(eligible("member", team["member"]), expected)

    def test_game_state_reports_eligibility_without_connection_aliases(self):
        profile = dict(name="甲", task_tools=[], provider="openai", model="fixture", connection="host-only")
        self.path.write_text(encode({"member": profile}), "utf8")
        ws = Workspace(self.db, self.path)
        for changes, expected in [({"model": ""}, False), ({}, True), ({"connection": ""}, False),
                                  ({"connection": "other-host-only"}, True), ({"enabled": False}, False)]:
            with self.subTest(changes=changes):
                self.path.write_text(encode({"member": dict(profile, **changes), "idle": dict(task_tools=[])}), "utf8")
                result = ws.state("member", 0, "games")
                self.assertIs(result["agents"]["member"]["tableEligible"], expected)
                self.assertNotIn("host-only", encode(result))
                self.assertNotIn("connection", result["agents"]["member"])
                self.assertEqual(bool(ws.games.cast()["players"]), expected)

    def test_custom_member_round_trips_without_creating_a_game_notebook(self):
        team = {"custom": dict(name="自选", task_tools=[], model="fixture",
                               provider="openai", connection="host-only")}
        self.path.write_text(encode(team), "utf8")
        ws = Workspace(self.db, self.path)
        with patch.object(ws.games, "start"):
            ws.games.change(dict(action="new", seats=[None, "custom"], game_type="beacon"))
        with ws.conn() as c:
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertFalse({"wolf_lessons", "wolf_lesson_versions"} & tables)
            self.assertIn("game_review_candidates", tables)
        backup = ws.backup(dict(action="create", agent="custom"))
        self.assertTrue(ws.backup(dict(action="trial", id=backup["id"], agent="custom"))["verified"])
        self.assertEqual(read_profiles(self.path), team)
        restored = Workspace(self.db, self.path).games
        self.assertTrue(restored.table.paused)
        self.assertEqual(restored.table.player(2)["agent"], "custom")
        self.assertEqual(restored.table.snapshot_version, 2)
