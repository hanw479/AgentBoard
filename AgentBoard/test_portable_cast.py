"""Cross-game privacy, authentic member IDs and the read-only boundary for old saves."""
from copy import deepcopy
import json
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from board import encode, save_note
import bonds
from game_archive import ArchiveError, MissingTableExtension, dump_table, load_table
from game_registry import GAMES
from game_service import Games
from public_rounds import options
from test_game_catalog import table_db, team_of
from test_public_rounds import deal, play_round


FIRST = "stable-id-not-a-display-name"
SECOND = "second-stable-id"
MARKER = "只有这张卡的主人才有的标记"
OLD = "旧人物的私密策略不能进入任何新请求"


def example_guest(key):
    return dict(agent=None, peer=key, name="朋友"+key)


class WorkspaceSeats(unittest.TestCase):
    def setUp(self):
        self.team = team_of(FIRST, SECOND, *[f"user-{i}" for i in range(3,13)])
        self.team[FIRST].update(personality="本人性格", instructions="私人指令")
        self.team[SECOND].update(personality="另一位的性格")
        for blocker in (patch.object(Games, "start"),
                        patch("game_service.model_for", side_effect=AssertionError("live model"))):
            blocker.start()
            self.addCleanup(blocker.stop)

    def workspace(self, team=None):
        db = table_db(self)
        team = self.team if team is None else team
        online = SimpleNamespace(seat=example_guest, dealt=lambda:None, signal=lambda:None)
        return Games(SimpleNamespace(lock=RLock(), conn=lambda:db, config=lambda:team, online=online))

    def test_every_supported_size_uses_exact_ids_no_generated_persona_or_legacy_tables(self):
        for game, spec in GAMES.items():
            for size in spec.sizes:
                with self.subTest(game=game, size=size):
                    games = self.workspace()
                    selected = list(self.team)[:size]
                    games.change(dict(action="new", game_type=game, seats=[{"agent":a} for a in selected]))
                    stored = json.loads(games.saved)
                    self.assertEqual(stored["snapshot_version"], 2)
                    self.assertEqual(stored["game_type"], game)
                    self.assertFalse(stored["social"])
                    self.assertEqual([p["agent"] for p in stored["players"]], selected)
                    self.assertEqual(set(stored["minds"]), set(map(str, range(1, size+1))))
                    for mind in stored["minds"].values():
                        self.assertEqual(set(mind), {"reads","note","period","day"})
                    self.assertFalse(any("instance" in p for p in stored["players"]))
                    self.assertNotIn("本人性格", encode(stored))
                    self.assertNotIn("私人指令", encode(stored))
                    reloaded = Games(games.ws)
                    self.assertEqual(reloaded.table.players, games.table.players)
                    self.assertEqual(reloaded.table.queue, games.table.queue)
                    self.assertTrue(reloaded.table.paused)
                    self.assertEqual(reloaded.saved, games.saved)
                    with games.ws.conn() as c:
                        self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'wolf_lesson%'").fetchone())

    def test_badges_or_nicknames_do_not_change_identity_when_host_extension_is_toggled(self):
        fake = SimpleNamespace(legacy_pair=(SECOND, FIRST), legacy_table_members=(), non_table_members=())
        for kind, spec in GAMES.items():
            for first, second in ((fake,None),(None,fake)):
                games = self.workspace()
                with patch("game_catalog.local", first), patch("legacy_tables.local", first):
                    games.change(dict(action="new", game_type=kind, seats=list(self.team)[:spec.default]))
                with patch("game_catalog.local", second), patch("legacy_tables.local", second):
                    restored = Games(games.ws)
                    self.assertFalse(restored.damaged or restored.unavailable)
                    self.assertEqual(restored.saved, games.saved)
                    self.assertEqual(restored.table.players, games.table.players)
                    self.assertEqual(restored.cast(game_type=kind), games.cast(game_type=kind))
                    restored.change(dict(action="resume", room=1))
                    self.assertFalse(restored.table.paused)

    def test_legacy_fields_cannot_reappear_in_a_v2_game(self):
        for kind, spec in GAMES.items():
            games = self.workspace()
            games.change(dict(action="new", game_type=kind, seats=list(self.team)[:spec.default]))
            for location in ("room", "seat", "mind"):
                raw = json.loads(games.saved)
                target = {"room":raw, "seat":raw["players"][0], "mind":raw["minds"]["1"]}[location]
                target.update(persona={}, lesson=OLD, instance="stale")
                with self.subTest(kind=kind, location=location), self.assertRaises(ArchiveError):
                    load_table(raw)

    def test_guest_view_hides_member_ids_and_other_judgments_before_and_after_a_restart(self):
        for kind, game in GAMES.items():
            games = self.workspace()
            seats = ["guest:one", "guest:two", *list(self.team)[:game.default-2]]
            games.change(dict(action="new", game_type=kind, seats=seats, social=True))
            self.assertFalse(games.table.social)
            games.table.minds["1"]["note"] = "一号单独判断"
            games.table.minds["2"]["note"] = "二号单独判断"
            for early in (False, True):
                if early:
                    games.table.finish(game.early_end)
                restored = load_table(json.loads(dump_table(games.table)), expected_type=kind)
                for peer, own, other in (("one", 1, 2), ("two", 2, 1)):
                    view = restored.view(peer=peer)
                    self.assertEqual(view, games.table.view(peer=peer))
                    self.assertEqual(view["my_mind"]["note"], games.table.minds[str(own)]["note"])
                    for hidden in (FIRST, SECOND, "私人指令", "本人性格", games.table.minds[str(other)]["note"]):
                        self.assertNotIn(hidden, encode(view))
                    self.assertNotIn("minds", view)
                    for p in view["players"]:
                        self.assertIs(type(p["agent"]), bool)
                        self.assertFalse({"instance", "peer", "avatar", "portrait", "model"} & p.keys())

    def test_all_human_games_do_not_require_or_create_a_model(self):
        for kind, game in GAMES.items():
            games = self.workspace({})
            seats = [None] + [f"guest:{n}" for n in range(1,game.default)]
            games.change(dict(action="new", game_type=kind, seats=seats))
            games.loop()
            games.change(dict(action="finish", room=games.id))
            self.assertEqual(games.table.status, "ended")
            self.assertFalse(games.state()["reviews"])
            self.assertEqual(games.state()["usage"]["total"]["calls"], 0)

    def seeded(self):
        games = self.workspace()
        with games.ws.conn() as c:
            save_note(c, FIRST, "设定", MARKER, "本人设定", 0, "shared", "user")
            save_note(c, FIRST, "私有", "绝不对外的私人内容", "私人", 0, "private", "user")
            save_note(c, SECOND, "设定", "另一位成员的共享设定", "本人设定", 0, "shared", "user")

            def confirmed(kind, seats):
                table = deal(kind, seats)
                play_round(table)
                table.finish(GAMES[kind].early_end)
                room = c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                    VALUES(?,?,?,?,?)""", (len(seats), table.status, table.result,
                                           dump_table(table), kind)).lastrowid
                fact, = options(c, self.team, room)
                return bonds.save(c, source="game", origin={"room":room,"round":fact["round"]},
                                  kind="event", body=fact["body"], witnesses=fact["witnesses"])

            shared = confirmed("beacon", [FIRST, SECOND])
            self.fact = shared["body"]
            self.other_fact = confirmed("millions", [FIRST, "user-3", None])["body"]
            for owner, peer, text in ((FIRST,SECOND,"我对对方的看法"),(SECOND,FIRST,"他人对我的想法")):
                bonds.save(c, source="game", origin=shared["origin"], kind="impression",
                           body=text, witnesses=[FIRST,SECOND], owner=owner, peer=peer)
        return Games(games.ws)

    def test_permissions_are_applied_before_the_actual_model_messages(self):
        for seats, social, memory, impressions in (
                ([FIRST, SECOND], False, True, False),
                ([FIRST, SECOND], True, True, True),
                ([FIRST, None], True, False, False),
                ([FIRST, None, SECOND], False, False, False),
                ([FIRST, None, SECOND], True, True, True),
                ([FIRST, "guest:friend", SECOND], True, False, False)):
            with self.subTest(seats=seats, social=social):
                games = self.seeded()
                games.change(dict(action="new", game_type="millions" if len(seats)==3 else "beacon",
                                  seats=seats, social=social))
                model = Mock(side_effect=RuntimeError("offline"))
                with patch("game_service.model_for", return_value=model):
                    games.loop()
                model.assert_called_once()
                messages, tools = model.call_args.args
                data = encode(messages)
                self.assertIn("本人性格", messages[0]["content"])
                self.assertEqual(MARKER in data, memory)
                self.assertEqual(self.fact in data, memory)
                self.assertEqual("我对对方的看法" in data, impressions)
                self.assertEqual([t["name"] for t in tools], ["play"])
                for hidden in ("他人对我的想法", self.other_fact, "另一位成员的共享设定",
                               "绝不对外的私人内容", "私人指令", "另一位的性格", FIRST, SECOND):
                    self.assertNotIn(hidden, data)
                self.assertNotIn(MARKER, games.saved.decode("utf8"))

    def test_card_or_memory_change_discards_the_real_prepared_output(self):
        copies = {"impression": "我对对方的看法", "shared": MARKER,
                  "split": MARKER[:6], "identity": "本人性格"}
        for field in ("profile", "note", "history", "event", *copies):
            with self.subTest(field=field):
                games = self.seeded()
                games.change(dict(action="new", game_type="beacon", seats=[FIRST, SECOND], social=True))
                before = games.saved
                def answer(messages, tools):
                    text = "这份输入已经过期"
                    with games.ws.conn() as c:
                        if field == "profile":
                            self.team[FIRST]["model"] = "changed"
                        elif field == "note":
                            c.execute("UPDATE notes SET rev=rev+1 WHERE agent=? AND key='设定'", (FIRST,))
                        elif field == "history":
                            c.execute("UPDATE bond_memories SET rev=rev+1 WHERE kind='event'")
                        else:
                            text = self.fact if field == "event" else copies[field]
                    note = MARKER[6:] if field == "split" else ""
                    return dict(name="play", arguments=dict(choice="say", text=text, second="", reads=[], note=note))
                model = Mock(side_effect=answer)
                with patch("game_service.model_for", return_value=model):
                    games.loop()
                model.assert_called_once()
                self.assertTrue(games.table.paused)
                self.assertEqual(games.saved, before)
                self.assertEqual(Games(games.ws).saved, before)
                self.assertNotIn("这份输入已经过期", encode(games.state()))
                if field in copies:
                    self.assertNotIn(copies[field], games.table.error)
                    self.assertIn("复述", games.table.error)
                usage = games.state(god=True)["usage"]["total"]
                self.assertEqual((usage["calls"], usage["cancelled"]), (1,1))

    def legacy(self, kind, *, bare=False, keys=True, scoring=False, version=1):
        games = self.workspace(team_of("Former", "Alpha"))
        spec = GAMES[kind]
        table = spec.create([dict(agent=a, name=p["name"]) for a,p in
                             list(self.team.items())[:spec.default]], {})
        if scoring:
            if kind == "wolf":
                table.finish(spec.early_end)
            while table.status == "playing":
                op, seat = table.queue[0]
                choice = next(iter(table.options())) if kind == "beacon" else "领航:0" if op=="seal" else "stay"
                table.act(seat, choice, text="先配合" if op == "talk" else "")
        payload = deepcopy(vars(table))
        payload.pop("social")
        if version:
            payload["snapshot_version"] = version
        else:
            payload.pop("snapshot_version")
        for p in payload["players"]:
            p["agent"] = "Former" if bare else "Alpha"
            p["instance"] = ""
            if keys:
                prefix = {"wolf":"", "millions":"m_", "beacon":"b_"}[kind]
                p["instance"] = f"{prefix}dragon{p['id']:02d}"
            payload["minds"][str(p["id"])].update(persona={"style":OLD}, lesson="", lessons=[OLD])
        with games.ws.conn() as c:
            c.execute("INSERT INTO wolf_rooms(size,status,result,data,game_type) VALUES(?,?,?,?,?)",
                      (spec.default, table.status, table.result, encode(payload), kind))
        return games.ws, payload

    def test_unresolved_old_identity_keeps_unfinished_room_reachable_and_names_exact_seats(self):
        addon = SimpleNamespace(legacy_pair=("Former","Other"), legacy_table_members=())
        for kind in GAMES:
            for keys in (True,False):
                with self.subTest(kind=kind, keys=keys), patch("legacy_tables.local", None):
                    ws, source = self.legacy(kind, bare=True, keys=keys)
                    games = Games(ws)
                    if keys:
                        self.assertIn("第 1、2", games.state()["archive_error"])
                        self.assertIn(1, games.unavailable)
                        self.assertFalse(games.damaged)
                        error = MissingTableExtension
                    else:
                        self.assertIn("第 1、2", games.state()["game"]["error"])
                        error = ValueError
                    with self.assertRaises(error):
                        games.change(dict(action="new", game_type="beacon", seats=[None, "Alpha"]))
                    with self.assertRaises(ValueError):
                        games.change(dict(action="resume", room=1))
                    self.assertEqual(ws.conn().execute("SELECT count(*) FROM wolf_rooms").fetchone()[0], 1)
                    with patch("legacy_tables.local", addon):
                        resumed = Games(ws)
                        self.assertEqual(resumed.saved, encode(source).encode("utf8"))
                        self.assertEqual(resumed.table.queue, source["queue"])
                        resumed.change(dict(action="resume", room=1))
                        self.assertFalse(resumed.table.paused)
                        self.assertEqual(resumed.table.queue, source["queue"])

    def test_old_duplicate_controllers_keep_seats_without_memory_or_paid_blank_reviews(self):
        for kind in GAMES:
            for version in (None,1):
                with self.subTest(kind=kind, version=version):
                    ws, source = self.legacy(kind, keys=False, version=version, scoring=True)
                    games = Games(ws)
                    self.assertEqual(games.table.queue, source["queue"])
                    games.change(dict(action="resume", room=1))
                    with patch("game_service.play", return_value=dict(choice="1", second="2")) as play:
                        games.loop()
                    self.assertEqual(games.table.status, "ended", games.table.error)
                    if kind == "wolf":
                        self.assertEqual(play.call_count, len(source["players"]))
                        for call in play.call_args_list:
                            self.assertNotIn(OLD, encode(call.args[2]))
                    else:
                        play.assert_not_called()
                        self.assertEqual(games.state()["usage"]["total"]["calls"], 0)
                    self.assertFalse(games.state()["reviews"])
                    self.assertEqual(Games(ws).table.status, "ended")
                    self.assertFalse(ws.conn().execute("SELECT 1 FROM notes").fetchone())

    def test_old_duplicate_controller_play_is_restricted_and_keeps_original_archive_fields(self):
        for kind in GAMES:
            with self.subTest(kind=kind):
                ws, source = self.legacy(kind, keys=False)
                with ws.conn() as c:
                    save_note(c,"Alpha","设定",MARKER,"合成",0,"shared","user")
                games = Games(ws)
                games.change(dict(action="resume", room=1))
                model = Mock(side_effect=RuntimeError("pause"))
                with patch("game_service.model_for", return_value=model):
                    games.loop()
                model.assert_called_once()
                messages = encode(model.call_args.args[0])
                self.assertNotIn(OLD, messages)
                self.assertNotIn(MARKER, messages)
                self.assertEqual(games.table.queue, source["queue"])
                self.assertEqual(json.loads(games.saved)["minds"]["1"]["lessons"], [OLD])
