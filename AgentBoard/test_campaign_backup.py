"""A workspace restore and a separately saved adventure can be resumed together."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from backup import restore_backup
from board import Board, encode
from server import CampaignHost, Workspace


class CampaignBackupTests(unittest.TestCase):
    def campaigns(self, host):
        service = host.campaigns["/api/campaign"]
        service.demo_delay = 0
        self.addCleanup(service.shutdown)
        return service

    def advance(self, service, key, action="step"):
        service.change(dict(action=action, id=key, rev=service.state(key)["rev"]))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = service.state(key)
            if not state["job"]:
                self.assertEqual(state["error"], "")
                self.assertFalse(state["external"])
                return state
            time.sleep(.01)
        self.fail("campaign did not finish the requested step")

    @patch("trpg.secrets.randbelow", side_effect=[19, 0])
    def test_restore_workspace_then_resume_a_separately_copied_campaign(self, dice):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        profiles = root / "roles.json"
        agent = "example-host"
        profiles.write_text(encode({agent: dict(name=agent, task_tools=["create"])}), encoding="utf8")
        workspace = Workspace(root / "演练.db", profiles)
        goal = "核对工作台与战役的恢复范围"
        Board(workspace.db, agent, profiles).create(goal)
        source = self.campaigns(workspace)
        key = source.change(dict(action="create", title="恢复测试", story="train", mode="demo",
                                 gm="demo", seats=["demo", "demo"], rounds=2))["id"]
        self.advance(source, key, "prepare")
        first = self.advance(source, key)
        self.assertEqual(first["game"]["history"][-1]["roll"]["die"], 20)
        source.change(dict(action="mark", id=key, rev=first["rev"], label="首次检定"))
        saved = source.state(key)
        point, = saved["checkpoints"]
        self.assertEqual((point["label"], point["rev"]), ("首次检定", first["rev"]))
        self.assertEqual(saved["game"]["truth"], "")
        self.assertEqual(saved["game"]["missions"], [])
        revealed = source.state(key, reveal=True)
        self.assertTrue(revealed["game"]["truth"])
        self.assertEqual(len(revealed["game"]["missions"]), 2)
        original = root / "演练.db.campaigns" / (key + ".sqlite3")
        original_bytes = original.read_bytes()

        # A successful board backup must not silently include private campaign files.
        backup = workspace.backup(dict(action="create", agent=agent))
        folder = root / "backups" / backup["id"]
        self.assertTrue(backup["verified"], backup)
        self.assertEqual({p.name for p in folder.iterdir()}, {"project.db", "profiles.json", "manifest.json"})
        destination = root / "恢复副本"
        restore_backup(folder, destination)
        db, roles = destination / "project.db", destination / "profiles.json"
        restored = self.campaigns(Workspace(db, roles))
        standalone = self.campaigns(CampaignHost(db, roles))
        self.assertEqual([task["goal"] for task in Board(db, agent, roles).tasks()], [goal])
        for service in (restored, standalone):
            self.assertEqual(service.state()["archives"], [])

        # Only the idle adventure is copied, retaining its ID and leaving .runs behind.
        target = destination / "project.db.campaigns" / original.name
        target.parent.mkdir(exist_ok=True)
        self.assertFalse(target.exists())
        shutil.copyfile(original, target)
        for service in (restored, standalone):
            self.assertEqual([row["id"] for row in service.state()["archives"]], [key])
            self.assertEqual(service.state(key), saved)
            self.assertEqual(service.state(key, reveal=True), revealed)

        advanced = self.advance(standalone, key)
        self.assertEqual(advanced["game"]["turn"], 2)
        self.assertEqual([event["roll"]["die"] for event in advanced["game"]["history"]
                          if event["kind"] == "outcome"], [20, 1])
        self.assertEqual(advanced["checkpoints"], [point])
        self.assertEqual(advanced["game"]["truth"], "")
        self.assertEqual(advanced["game"]["missions"], [])
        self.assertEqual(restored.state(key), advanced)
        with self.assertRaisesRegex(ValueError, "进度已改变"):
            restored.change(dict(action="step", id=key, rev=saved["rev"]))
        self.assertEqual(standalone.state(key), advanced)

        # The named checkpoint must still open the original turn without rerolling.
        branch = restored.change(dict(action="fork", id=key, rev=advanced["rev"], checkpoint=point["id"]))
        fork = standalone.state(branch["id"])["game"]
        self.assertEqual(fork["history"], saved["game"]["history"])
        self.assertEqual(fork["missions"], [])
        self.assertFalse(fork["truth"])
        fork_revealed = standalone.state(branch["id"], reveal=True)["game"]
        self.assertEqual(fork_revealed["truth"], revealed["game"]["truth"])
        self.assertEqual(fork_revealed["missions"], revealed["game"]["missions"])
        self.assertEqual(standalone.state(key), advanced)
        self.assertEqual(dice.call_count, 2)
        self.assertEqual(original.read_bytes(), original_bytes)
