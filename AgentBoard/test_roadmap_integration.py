"""Exercise a cold restore while both a chat and a game are mid-turn."""
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from backup import restore_backup
from board import Board, encode
from server import Workspace
from test_private_turns import CREATE, FINISH, Model


class WorkspaceRecovery(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        profiles = self.root / "profiles.json"
        profiles.write_text(encode({k: dict(name=k, task_tools=["create"],
                                            provider="openai", connection="fixture", model="offline")
                                    for k in ("Alpha", "Beta")}), "utf8")
        self.ws = Workspace(self.root / "test.db", profiles)

    def wait(self, ws):
        deadline = time.monotonic() + 5
        while ws.running and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertFalse(ws.running)

    def test_restore_and_resume_reuses_commit_without_touching_original(self):
        ws = self.ws
        host = "Alpha"
        game = ws.games
        with patch("game_service.Games.start"):
            room = game.change(dict(action="new", game_type="millions",
                                    seats=[None, "Beta", host]))["room"]
            game.change(dict(action="preference", room=room, round=1, version=0, enabled=True))
            game.change(dict(action="move", room=room, rev=game.table.rev, choice="护航:1"))
        entered, release = threading.Event(), threading.Event()

        class WaitForBackup(Model):
            def __call__(self, messages, tools):
                if self.calls:
                    entered.set()
                    release.wait(10)
                return super().__call__(messages, tools)

        with patch("server.model_for", return_value=WaitForBackup(CREATE, FINISH)):
            try:
                sent = ws.send(host, 0, "整理验收任务", "keep-request")
                self.assertTrue(entered.wait(5))
                copy = ws.backup(dict(action="create", agent=host))
                self.assertTrue(copy["verified"], copy)
                trial = ws.backup(dict(action="trial", agent=host, id=copy["id"]))
                self.assertTrue(trial["verified"], trial)
                self.assertEqual(trial["rooms"], 1)
            finally:
                release.set()
                self.wait(ws)
        destination = self.root / "recovered"
        restore_backup(self.root / "backups" / copy["id"], destination)
        restored = Workspace(destination / "project.db", destination / "profiles.json")
        self.assertEqual(restored.games.id, room)
        self.assertTrue(restored.games.table.paused)
        self.assertTrue(restored.games.table.view()["preference"]["enabled"])
        self.assertEqual(restored.games.table.player(1)["escrow"], 1)
        self.assertEqual(restored.games.table.queue[0], ["seal", 2])
        chat = sent["chat"]
        items = restored.state(host, chat, "chat")["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["turn"]["status"], "interrupted")
        self.assertEqual(items[0]["turn"]["operations"][0]["name"], "create")
        with patch("server.model_for", return_value=Model(CREATE, FINISH)):
            restored.send(host, chat, "", sent["request_id"], resume=True, expected_attempt=1)
            self.wait(restored)
        for workspace, attempt in [(ws, 1), (restored, 2)]:
            entries = workspace.state(host, chat, "chat")["items"]
            self.assertEqual([m["role"] for m in entries], ["user", "assistant"])
            self.assertEqual(entries[0]["turn"]["attempt"], attempt)
            self.assertEqual(entries[1]["reply_to"], entries[0]["id"])
            self.assertEqual(len(Board(workspace.db, host, workspace.profiles).tasks()), 1)
        self.assertTrue(restored.backup(dict(action="create", agent=host))["verified"])
        self.assertFalse(ws.games.table.paused)
