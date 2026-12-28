"""Optional browser acceptance using Node Playwright on a disposable, offline host."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.parse import urlsplit

from board import encode
from game_archive import dump_table
from server import Handler, Workspace
from setup_worktree import APP, setup
from test_public_rounds import deal, finish_wolf, play_round


class OfflineHost(Handler):
    def do_POST(self):
        if urlsplit(self.path).path not in ("/api/room", "/api/bonds", "/api/afterparty"):
            self.close_connection = True
            self.respond({"error": "Disabled in the offline fixture."}, 405)
            return
        super().do_POST()


def scripted(board):
    def decide(messages, tools):
        assert len(tools) == 1
        prompt = json.loads(messages[1]["content"])
        assert board.me == prompt["speaker"]
        if tools[0]["name"] == "rate_interest":
            assert not decide.on_text
            assert set(tools[0]["parameters"]["properties"]) == {"motivation", "leave"}
            if prompt["user_message"] == "暂别验收":
                return dict(name="rate_interest", arguments=dict(motivation=1, leave=True))
            if prompt["user_message"].startswith("@Gamma ") and prompt["history"][-1]["author"] == "我":
                return dict(name="rate_interest", arguments=dict(motivation=5 if board.me == "Gamma" else 1))
            first = len(prompt["history"]) == 1
            score = {"Gamma": 4.8, "Beta": 4.4}.get(board.me, 4.0) if first else 2
            return dict(name="rate_interest", arguments=dict(motivation=score))
        assert tools[0]["name"] == "speak"
        if prompt["mode"] == "free":
            assert board.me in ("Gamma", "Beta")
            if prompt["user_message"].startswith("@Gamma "):
                assert list(prompt["members"]) == ["Beta", "Gamma"]
                return dict(name="speak", arguments=dict(text="收到新的邀请。", done=False))
            if board.me == "Beta":
                assert prompt["history"][-1]["author"] == "Gamma"
            text = "这是值得补充的一点。" if board.me == "Gamma" else "顺着这个观点再补充一句。"
            return dict(name="speak", arguments=dict(text=text, done=False))
        if prompt["user_message"] == "静默验收":
            text = "保留这句建议。\n【done=true】" if board.me == "Alpha" else ""
        else:
            text = "一次完整的模拟发言 " + board.me
        if decide.on_text:
            decide.on_text(text[:5])
        return dict(name="speak", arguments=dict(text=text, done=True))
    return decide


def fixture(root):
    # Static labels exercise all provider views without invoking installation,
    # reading credentials or using any of the machine's configured profiles.
    profiles = root / "profiles.json"
    cases = [("Alpha", "openai"), ("Beta", "openai"), ("Gamma", "openai"), ("Delta", "openai"),
             ("Extra", "test"), ("Local", "openai"), ("Another", "test"), ("Disabled", "test")]
    team = {key: dict(name=key, provider=provider, task_tools=[], enabled=key != "Disabled",
                      model="offline", connection="local") for key, provider in cases}
    profiles.write_text(encode(team), "utf8")
    db = root / "test.db"
    workspace = Workspace(db, profiles)
    with workspace.conn() as c:
        for kind, rounds in (("beacon", 3), ("millions", 6), ("wolf", 0)):
            table = deal(kind)
            if kind == "wolf":
                finish_wolf(table)
            else:
                for _ in range(rounds):
                    play_round(table)
                table.skip_review()
            c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                VALUES(?,?,?,?,?)""", (len(table.players), table.status, table.result, dump_table(table), kind))
    return Workspace(db, profiles)


def main():
    setup()
    with TemporaryDirectory(prefix="social-ui-") as tmp, patch("discussion.model_for", scripted):
        with ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PWG_PORT", 0))), OfflineHost) as http:
            ws = http.workspace = fixture(Path(tmp))
            worker = Thread(target=http.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
            worker.start()
            try:
                address = f"http://127.0.0.1:{http.server_port}"
                subprocess.run(["node", "tests/social_flow.test.js", "--offline-browser", address],
                               cwd=APP, check=True, timeout=180)
            finally:
                http.shutdown()
                worker.join(5)
                with ws.lock:
                    room_worker = ws.room.worker
                if room_worker:
                    room_worker.join(5)


if __name__ == "__main__":
    main()
