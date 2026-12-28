"""S6 browser checks. Run with the same Node Playwright setup as social_ui_check."""

import os
import subprocess
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from afterparty_ui_check import OfflineHost, serving
from setup_worktree import APP, setup
from social_ui_check import fixture
from test_public_rounds import MARKER


def prepare(root):
    workspace = fixture(root)
    a, b = list(workspace.config())[:2]
    workspace.memory({"agent": a, "action": "save", "key": "海岸", "scope": "private", "body": "私记紫帆"})
    ratings = {a: 4.673821, b: 4.522761}
    calls = []

    def model(board):
        def answer(messages, tools):
            name = tools[0]["name"]
            calls.append((board.me, name))
            if name == "rate_interest":
                return {"name": name, "arguments": {"motivation": ratings[board.me]}}
            assert name == "speak"
            return {"name": name, "arguments": {"text": "同意先看公开结算。" + board.me, "done": True}}

        return answer

    with patch("discussion.model_for", model):
        topic = workspace.room.change(
            "send",
            members=[a, b],
            mode="free",
            rounds=1,
            text="航程记录开头" + "逐项核对供能与校光。" * 32 + "记录末尾",
        )["topic"]
        worker = workspace.room.worker
        if worker:
            worker.join(10)
            assert not worker.is_alive()
    assert calls == [(member, step) for step in ("rate_interest", "speak") for member in (a, b)]
    last = workspace.state(a, topic, "room")["items"][-1]
    assert last["author"] == b
    workspace.bonds(
        {
            "agent": a,
            "action": "save",
            "kind": "impression",
            "peer": b,
            "source": "room",
            "origin": {"topic": topic, "line": last["id"]},
            "body": "仅甲看到的靛青看法" + "保持观察。" * 43,
        },
        writing=True,
    )
    fact = workspace.bonds({"agent": a, "room": 1})["options"][1]
    saved = workspace.bonds(
        {
            "agent": a,
            "action": "save",
            "kind": "event",
            "source": "game",
            "origin": {"room": 1, "round": fact["round"]},
            "body": fact["body"],
            "request_id": "s6-remember",
        },
        writing=True,
    )
    invite = workspace.afterparty.handle(
        {
            "action": "invite.propose",
            "ref": {"memory_id": saved["id"], "rev": saved["rev"]},
            "request_id": "s6-invite",
            "payload": {"members": [a, b], "host": True, "guests": 0},
        }
    )
    assert invite["ok"] and invite["data"]["status"] == "pending", invite
    return workspace


def main():
    setup()
    with TemporaryDirectory(prefix="s6-ui-") as directory:
        port = int(os.environ.get("PWG_PORT", "0"))
        with (
            ThreadingHTTPServer(("127.0.0.1", port), OfflineHost) as host,
            patch("ap_host.model_for", side_effect=AssertionError("Automation should stay off")) as feed,
            patch("game_service.model_for", side_effect=AssertionError("The owner plays first")) as deal,
            patch("discussion.model_for", side_effect=AssertionError("No more speakers")) as room,
        ):
            workspace = host.workspace = prepare(Path(directory))
            try:
                with serving(host) as address:
                    subprocess.run(
                        ["node", "tests/ap_acceptance.test.js", "--offline-browser", address],
                        cwd=APP,
                        check=True,
                        timeout=150,
                    )
            finally:
                for service in (workspace.games, workspace.room, workspace.afterparty):
                    worker = service.worker
                    if worker:
                        worker.join(5)
                        assert not worker.is_alive()
            for adapter in (feed, deal, room):
                adapter.assert_not_called()
        (invite,) = workspace.afterparty.handle({"action": "invite.list"})["data"]["items"]
        assert invite["status"] == "consumed" and invite["room_id"] == workspace.games.id
        with workspace.conn() as c:
            assert c.execute("SELECT count(*) FROM bond_memories").fetchone()[0] == 2
            assert c.execute("SELECT count(*) FROM bond_memories WHERE rev<>1").fetchone()[0] == 0
            (row,) = c.execute("SELECT id,data FROM wolf_rooms WHERE status='playing'")
            assert row["id"] == invite["room_id"] and MARKER not in row["data"]
            assert all(
                not mind["reads"] and not mind["note"] for mind in workspace.games.table.minds.values()
            )
            assert not c.execute("SELECT 1 FROM ap_job_tasks").fetchone()


if __name__ == "__main__":
    main()
