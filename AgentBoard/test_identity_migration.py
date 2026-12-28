"""Exercise the actual workspace with synthetic profiles and captured adapter calls."""
from dataclasses import dataclass
import json
from pathlib import Path
import random
import tempfile
import threading
import unittest
from unittest.mock import patch

import backup
from board import encode
from server import Workspace
from game_archive import load_table
from test_legacy_tables import (MARKER, advance_to_scoring, complete_review, insert_room,
                                old_deal, seed_notebook)


@dataclass
class Request:
    agent: str
    model: str
    system: str
    data: dict
    tools: list
    text: str


def move(data):
    """Choose from the offered actions. No access to the referee, deck or other seats."""
    action = data["action"]
    op, seat = action["op"], data["seat"]
    if op == "review":
        return dict(choice=op, round=1, suggestion="下次先核实本轮公开目标再决定。")
    options = list(action["options"])
    choice = {"seal": "鉴宝:2" if seat == 1 else "领航:0", "negotiate": "stay",
              "final": "stay", "contribute": "power", "brew": "pass"}.get(op, options[0])
    text = ""
    if "say" in options:
        choice = "say"
        text = "狼队限定信号" if op == "plan" else "本轮协商发言"
    return dict(choice=choice, text=text, second=options[-1] if op == "award" else "",
                reads=[], note="" if op == "award" else f"本局私记第{seat}席")


class WorkspaceCase(unittest.TestCase):
    """Keep the SQLite transactions, worker loops, model prompts and validators intact."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.team = {agent: dict(name="同伴", task_tools=[], model="joint-model", provider="openai",
                                 connection="fixture", style=f"表达标记{agent}", instructions="卡内补充专用")
                     for agent in ("Alpha", "Beta", "Gamma", "D", "E", "F", "G", "H", "I")}
        profiles = root / "profiles.json"
        profiles.write_text(encode(self.team), encoding="utf-8")
        self.calls = []
        for module in ("game_service", "discussion", "server", "ap_host"):
            stub = patch(module + ".model_for", new=self.adapter)
            stub.start()
            self.addCleanup(stub.stop)
        # Drive the referee synchronously. The game can still stop at a human turn.
        start = patch("game_service.Games.start")
        start.start()
        self.addCleanup(start.stop)
        self.ws = Workspace(root / "project.db", profiles)
        for agent in ("Alpha", "Beta"):
            for scope, marker in (("shared", "共享标记"), ("private", "私聊笔记")):
                self.ws.memory(dict(action="save", agent=agent, key=scope, scope=scope, body=marker + agent))

    def adapter(self, board):
        def send(messages, tools):
            request = Request(board.me, board.team[board.me]["model"], messages[0]["content"],
                              json.loads(messages[1]["content"]), [t["name"] for t in tools],
                              encode([messages, tools]))
            self.calls.append(request)
            if hasattr(send, "on_usage"):
                send.on_usage(dict(total_tokens=11))
            return self.answer(request)
        return send

    def answer(self, request):
        if request.tools == ["play"]:
            return dict(name="play", arguments=move(request.data))
        if request.tools == ["speak"]:
            return dict(name="speak", arguments=dict(text="公开回答" + request.agent, done=True,
                                                     card_note="在场自记" + request.agent))
        if "finish" in request.tools:
            return dict(name="finish", arguments=dict(answer="私聊已回应", progress="完成", next_step="停止"))
        raise AssertionError(request.tools)

    def wait_worker(self, service):
        worker = service.worker
        if worker:
            worker.join(10)
            self.assertFalse(worker.is_alive())

    def restore(self):
        original = self.ws.db.read_bytes(), self.ws.profiles.read_bytes()
        report = self.ws.backup(dict(action="create", agent="Alpha"))
        self.assertTrue(report["verified"], report)
        trial = self.ws.backup(dict(action="trial", id=report["id"], agent="Beta"))
        self.assertEqual(trial, report)
        folder = self.ws.db.parent
        target = folder / "restored"
        backup.restore_backup(folder / "backups" / report["id"], target)
        self.assertEqual((self.ws.db.read_bytes(), self.ws.profiles.read_bytes()), original)
        return Workspace(target / "project.db", target / "profiles.json")


class IdentityMigration(WorkspaceCase):
    def prepare_group(self):
        ws = self.ws
        self.calls.clear()
        ws.room.change("send", members=["Alpha", "Beta"], text="双人话题", rounds=1)
        self.wait_worker(ws.room)
        self.assertEqual([r.agent for r in self.calls], ["Alpha", "Beta"])
        for r in self.calls:
            self.assertIn("共享标记" + r.agent, r.text)
            self.assertNotIn("私聊笔记", r.text)
            self.assertNotIn("私聊历史标记", r.text)
        topic = ws.state("Alpha", 0, "room")
        anchor = dict(topic=topic["room"]["id"], line=topic["items"][1]["id"])
        event = dict(action="save", agent="Alpha", source="room", origin=anchor, kind="event", body="二人共同约定")
        ws.bonds(event, writing=True)
        ws.bonds(dict(event, kind="impression", peer="Beta", body="甲看乙的看法"), writing=True)

    def test_one_card_from_group_to_three_games_and_back_to_private_chat(self):
        ws = self.ws
        chat = self.private_message("私聊历史标记")
        self.prepare_group()
        with patch("werewolf.RNG", random.Random(24)):
            room, original = self.run_game("wolf", list(self.team))
        base = ws.state("Alpha", 0, "card")["card"]
        ws.save_card("Alpha", dict(base, name="改称之后"), base)
        ws.save("Alpha", dict(model="updated-model", steps=4, timeout=30, task_tools=[]))

        for kind, seats in (("millions", ["Alpha", "Beta", "Gamma"]), ("beacon", ["Alpha", "Beta"])):
            with self.subTest(game=kind):
                self.run_game(kind, seats)
                self.assertEqual(ws.games.table.players[0]["name"], "改称之后")
                self.assertIn("改称之后", next(r.system for r in self.calls if r.agent == "Alpha"))
        with ws.conn() as c:
            self.assertEqual(c.execute("SELECT data FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0], original)
        self.assertEqual(ws.games.state(selected=room)["game"]["players"][0]["name"], "1号 · 同伴")
        self.private_message("还记得我们讨论了什么？", chat)
        private = self.calls[-1]
        self.assertEqual((private.agent, private.model), ("Alpha", "updated-model"))
        for text in ("私聊笔记Alpha", "共享标记Alpha", "改称之后", "二人共同约定",
                     "甲看乙的看法", "在场自记Alpha", "私聊历史标记"):
            self.assertIn(text, private.text)
        for text in ("私聊笔记Beta", "共享标记Beta", "狼队限定信号", "本局私记"):
            self.assertNotIn(text, private.text)

    def private_message(self, text, chat=0):
        done = threading.Event()
        reply = self.ws.reply

        def notify(*args):
            try:
                reply(*args)
            finally:
                done.set()

        with patch.object(self.ws, "reply", notify):
            sent = self.ws.send("Alpha", chat, text)
            self.assertTrue(done.wait(5))
        self.assertEqual(self.ws.state("Alpha", sent["chat"], "chat")["items"][-1]["body"], "私聊已回应")
        return sent["chat"]

    def run_game(self, kind, seats):
        self.calls.clear()
        games = self.ws.games
        games.change(dict(action="new", game_type=kind, seats=seats, social=True))
        games.loop()
        self.assertEqual(games.table.status, "ended", games.table.error)
        self.assertEqual([p["agent"] for p in games.table.players], seats)
        self.check_projections(kind, seats)
        with self.ws.conn() as c:
            raw, = c.execute("SELECT data FROM wolf_rooms WHERE id=?", (games.id,)).fetchone()
            self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='wolf_lessons'").fetchone())
        for secret in ("私聊笔记", "共享标记", "甲看乙的看法", "表达标记", "二人共同约定", "在场自记",
                       '"instance"', '"persona"', '"lessons"'):
            self.assertNotIn(secret, raw)
        response = self.ws.afterparty.handle(dict(action="candidate.list", payload=dict(room=games.id)))
        self.assertTrue(response["ok"], response)
        options = response["data"]["options"]
        self.assertEqual(len(options), {"wolf": 1, "millions": 6, "beacon": 3}[kind])
        for item in options:
            self.assertEqual(item["witnesses"], seats)
            self.assertIsNone(item["ref"])
            for private in ("狼队限定信号", "本轮协商发言", "本局私记", "鉴宝", "你已选择供能", "MVP"):
                self.assertNotIn(private, item["body"])
        return games.id, raw

    def check_projections(self, kind, seats):
        self.assertEqual({r.agent for r in self.calls}, set(seats))
        for r in self.calls:
            self.assertEqual(r.tools, ["play"])
            self.assertIn("表达标记" + r.agent, r.system)
            self.assertEqual(r.model, "updated-model" if kind != "wolf" and r.agent == "Alpha" else "joint-model")
            self.assertNotIn("卡内补充专用", r.text)
            self.assertNotIn("私聊笔记", r.text)
            self.assertNotIn("私聊历史标记", r.text)
            data = r.data
            seat = data["seat"]
            self.assertEqual(seats[seat - 1], r.agent)
            op = data["action"]["op"]
            playing = op not in ("review", "award")
            for other in ("Alpha", "Beta"):
                self.assertEqual("表达标记" + other in r.text, r.agent == other)
                self.assertEqual("共享标记" + other in r.text, playing and r.agent == other)
                self.assertEqual("在场自记" + other in r.text, playing and kind == "beacon" and r.agent == other)
            self.assertEqual("二人共同约定" in r.text, playing and kind == "beacon")
            self.assertEqual("甲看乙的看法" in r.text, playing and kind == "beacon" and r.agent == "Alpha")
            if op == "review":
                self.assertNotIn("本局私记", r.text)
                self.assertNotIn("本轮协商发言", r.text)
                self.assertIn("settlements", data)
                continue
            for p in data["players"]:
                if p["id"] == seat:
                    continue
                self.assertNotIn(f"本局私记第{p['id']}席", r.text)
                if kind == "millions":
                    self.assertEqual((p["role"], p["bid"]), ("", None))
                elif kind == "beacon":
                    self.assertEqual((p["choice"], p["specialty"]), ("", ""))
            if kind == "wolf" and playing and data["players"][seat - 1]["role"] != "狼人":
                self.assertNotIn("狼队限定信号", r.text)
        if kind == "wolf":
            self.assertTrue(any("狼队限定信号" in r.text and r.data["action"]["op"] == "kill"
                                for r in self.calls))
        elif kind == "millions":
            self.assertTrue(any(r.data["players"][0]["bid"] == 2 for r in self.calls
                                if r.agent == "Alpha" and r.data["action"]["op"] == "negotiate"))
        else:
            self.assertTrue(any("你已选择供能" in r.text for r in self.calls))

    def test_resume_two_legacy_seats_then_restore_mixed_history_and_isolate_a_damaged_room(self):
        ws = self.ws
        with ws.conn() as c:
            seed_notebook(c, "beacon")
            old = load_table(old_deal("beacon", version=None))
            advance_to_scoring(old)
            complete_review(old)
            history = insert_room(c, old)
            current = load_table(old_deal("beacon"))
            current.minds["1"]["note"] = "一号私有思路"
            active = insert_room(c, current)
        ws = self.ws = Workspace(ws.db, ws.profiles)
        self.assertTrue(ws.games.table.paused)
        ws.games.change(dict(action="resume", room=ws.games.id))
        ws.games.loop()
        self.assertEqual(ws.games.table.status, "ended", ws.games.table.error)
        self.assertEqual({r.agent for r in self.calls}, {"Alpha"})
        self.assertEqual({r.data["seat"] for r in self.calls}, {1, 2})
        self.assertIn("一号私有思路", self.calls[0].text)
        for r in self.calls:
            for secret in (MARKER, "手工修订", "共享标记", "私聊笔记"):
                self.assertNotIn(secret, r.text)
            if r.data["seat"] == 2:
                self.assertNotIn("一号私有思路", r.text)
        ws.games.change(dict(action="new", game_type="beacon", seats=["Alpha", "Beta"]))
        restored = self.restore()
        self.assertTrue(restored.games.table.paused)
        self.assertEqual(restored.games.table.snapshot_version, 2)
        self.assertEqual(restored.games.state(selected=history)["game"]["status"], "ended")
        with restored.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM wolf_lesson_versions").fetchone()[0], 2)
            self.assertEqual(c.execute("SELECT body FROM wolf_lessons").fetchone()[0], "手工修订")
            c.execute("UPDATE wolf_rooms SET data='损坏标记' WHERE id=?", (history,))
        broken = restored.games.state(selected=history)
        self.assertIsNone(broken["game"])
        self.assertNotIn("损坏标记", broken["archive_error"])
        self.assertEqual(restored.games.state(selected=active)["game"]["status"], "ended")
        restored.games.change(dict(action="resume", room=restored.games.id))
        restored.games.loop()
        self.assertEqual(restored.games.table.status, "ended")
        with restored.conn() as c:
            self.assertEqual(c.execute("SELECT data FROM wolf_rooms WHERE id=?", (history,)).fetchone()[0], "损坏标记")
