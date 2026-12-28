"""Only enabled, uniquely identified workspace members can occupy AI seats."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import board
import bonds
import growth
from game_catalog import eligible, players, seats_for
from game_registry import GAMES
import game_service


def team_of(*ids):
    """Independent workspace cards deliberately point to the very same offline model."""
    if not ids:
        ids = ("Alpha", "Beta", *(f"member-{i}" for i in range(3, 13)))
    return {agent: dict(name=f"成员{i}", task_tools=[], provider="openai",
                        connection="fixture", model="offline") for i, agent in enumerate(ids, 1)}


def table_db(case):
    db = sqlite3.connect(":memory:")
    case.addCleanup(db.close)
    db.row_factory = sqlite3.Row
    db.executescript(board.SCHEMA + growth.SCHEMA)
    bonds.initialize(db)
    return db


class GameCatalogTest(unittest.TestCase):
    def setUp(self):
        self.db = table_db(self)
        self.team = team_of()

    def seats(self, selected, online=None, **kw):
        return seats_for(self.db, self.team, dict(seats=selected, **kw), GAMES["beacon"], online)

    def test_directory_has_only_allowed_fields_not_connections_or_text(self):
        self.team["Alpha"].update(instructions="卡片保留字段", name="同伴")
        self.team["Beta"]["name"] = "同伴"
        result = players(self.db, self.team)
        self.assertEqual(len(result), 12)
        self.assertTrue(all(set(r) == {"id", "name", "enabled", "avatar"} for r in result))
        self.assertTrue(all(r["enabled"] is True for r in result))
        self.assertCountEqual([r["id"] for r in result], self.team)
        self.assertEqual([r["name"] for r in result].count("同伴"), 2)
        for hidden in ("offline", "fixture", "卡片保留字段", "openai"):
            self.assertNotIn(hidden, board.encode(result))

    def test_name_only_cards_work_with_binding_and_static_validation(self):
        p = self.team["Alpha"]
        self.assertTrue(eligible("Alpha", p))
        for patch_ in (dict(name=""), dict(name="\t"), dict(name="内部\n换行"), dict(model=""),
                       dict(connection=""), dict(provider=""), dict(enabled=False), dict(enabled=1),
                       dict(timeout=False), dict(timeout=601), dict(timeout="120")):
            with self.subTest(patch=patch_):
                self.assertFalse(eligible("Alpha", dict(p, **patch_)))
        for key in ("我", "", " 未修剪", "尾空格 ", "中\x00间"):
            self.assertFalse(eligible(key, p))
        self.assertFalse(eligible("Alpha", {"name": "仅限离线"}))
        self.assertFalse(eligible("Alpha", None))
        self.assertTrue(eligible("Alpha", dict(p, timeout=2.5)))

    def test_a_partial_offline_profile_cannot_break_or_enter_the_whole_lobby(self):
        self.team["unfinished"] = {"task_tools":[]}
        self.team["blank"] = dict(self.team["Alpha"], name="  ")
        self.team["blocked"] = dict(self.team["Alpha"])
        with patch("game_catalog.local", SimpleNamespace(non_table_members={"blocked"})):
            ids = [r["id"] for r in players(self.db, self.team)]
            self.assertCountEqual(ids, team_of())

    def test_missing_people_and_repeated_members_do_not_allocate_aliases(self):
        self.team["Beta"]["enabled"] = False
        with self.assertRaisesRegex(ValueError, "还缺 2"):
            self.seats(["Alpha", "Beta", "不存在"])
        for duplicate in (["Alpha", "Alpha"], [{"agent":"Alpha"}, "Alpha"], [None, None]):
            with self.assertRaisesRegex(ValueError, "只能占一个席位"):
                self.seats(duplicate)
        for invalid in ("mixed", "empty", "member:Alpha", {"agent":"Alpha", "instance":"old"},
                        {}, True, 0, [], {"agent":None}, {"agent":[]}):
            with self.assertRaises(ValueError):
                self.seats([None, invalid])

    def test_opaque_ids_have_an_unambiguous_object_form(self):
        ids = ("group", "guest:key", "member:x", "empty", "mixed", "__proto__")
        self.team = team_of(*ids)
        self.assertEqual([s["agent"] for s in self.seats([{"agent":a} for a in ids])], list(ids))
        online = SimpleNamespace(seat=lambda k: dict(peer=k, agent=None, name="玩家", private="hidden"))
        guest, member = self.seats(["guest:key", {"agent":"guest:key"}], online)
        self.assertEqual(guest, {"agent":None, "peer":"key", "name":"玩家"})
        self.assertEqual(member["agent"], "guest:key")
        with self.assertRaises(ValueError):
            self.seats(["guest:key", "guest:key"], online)

    def test_duplicate_or_reserved_names_use_seat_numbers_only(self):
        for key, name in zip(self.team, ["朋友", "朋友", "法官", "我", "2号 · 朋友"]):
            self.team[key]["name"] = name
        selected = [None, *list(self.team)[:5]]
        seats = self.seats(selected, host_name="朋友")
        self.assertEqual([s["agent"] for s in seats], selected)
        self.assertEqual(seats[0]["name"], "朋友")
        self.assertEqual(len({s["name"] for s in seats}), 6)
        for i, s in enumerate(seats[1:5], 2):
            self.assertIn(str(i), s["name"])
            self.assertNotIn(s["agent"], s["name"])
        for name in ("法官", " 系统", "上帝", "灯塔站", "港务局", " ", "长"*17, [], 0):
            with self.assertRaises(ValueError):
                self.seats([None, "Alpha"], host_name=name)

    def test_static_entrypoints(self):
        import server
        home = Path("web/index.html").read_text("utf8")
        for path in ("/millions.js", "/millions.css"):
            self.assertIn(path, home)
            self.assertIn(path, server.FILES)
            self.assertTrue((Path("web") / server.FILES[path][0]).is_file())

    def test_host_tool_binds_only_current_choices_and_never_forwards_old_personas(self):
        payload = dict(game_type="millions", seat=1, _identity="本席角色设定",
                       players=[dict(id=1, name="测试员", agent="Beta", instance="旧席位")],
                       action=dict(op="respond", speech=True, options={"accept":"同意退席", "reject":"拒绝退席"}),
                       mind=dict(persona={"style":"旧个性"}, lessons=["旧策略"], note="本人局内判断"))
        args = dict(choice="reject", second="", text="这次想留场。", reads=[], note="")
        with patch("game_service.model_for") as factory:
            adapter = factory.return_value
            adapter.return_value = dict(name="play", arguments=args)
            self.assertEqual(game_service.play(self.team, "Beta", payload, Event()), args)
            messages, tools = adapter.call_args.args
            self.assertEqual(set(factory.call_args.args[0].team), {"Beta"})
            for invalid in (dict(args, lesson="旧策略"), dict(args, choice="offer"), {"choice":"reject"}):
                adapter.return_value = dict(name="play", arguments=invalid)
                with self.assertRaises(ValueError):
                    game_service.play(self.team, "Beta", payload, Event())
        self.assertIn("雾港竞标", messages[0]["content"])
        self.assertIn("本席角色设定", messages[0]["content"])
        self.assertEqual(json.loads(messages[1]["content"])["mind"], {"note":"本人局内判断"})
        for hidden in ("旧个性", "旧策略", "旧席位", "Beta", "_identity"):
            self.assertNotIn(hidden, board.encode(messages))
        spec = tools[0]["parameters"]
        self.assertEqual(set(spec["required"]), {"text", "choice", "second", "reads", "note"})
        self.assertEqual(spec["properties"]["choice"]["enum"], ["accept", "reject"])
        self.assertEqual(spec["properties"]["second"]["enum"], [""])

    def test_model_history_omits_only_redundant_metadata(self):
        table = game_service.MillionTable([dict(agent=a, name=p["name"]) for a,p in list(self.team.items())[:3]])
        table.say("私人回执", to=1)
        table.say("其他人私信", to=2)
        payload = table.prompt()
        before = deepcopy(payload)
        request = game_service.model_input(payload)
        self.assertEqual(before, payload)
        self.assertEqual(len(request["history"]), len(before["history"]))
        for row, sent in zip(before["history"], request["history"]):
            self.assertEqual({k:v for k,v in row.items() if k not in ("ts", "channel")}, sent)
            self.assertIn("ch", sent)
            self.assertNotEqual(sent["text"], "其他人私信")
        self.assertEqual(request["history"][-1]["text"], "私人回执")
        self.assertEqual(request["history"][-1]["ch"], "dm")
