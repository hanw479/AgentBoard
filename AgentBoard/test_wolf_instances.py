"""One card per seat for new games, with model calls isolated by the real referee."""
import json
import random
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from board import encode, save_note
from game_service import Games
from test_game_catalog import table_db, team_of


class WolfMembers(unittest.TestCase):
    def setUp(self):
        self.db = table_db(self)
        self.team = team_of()
        self.members = list(self.team)
        self.ws = SimpleNamespace(lock=RLock(), conn=lambda:self.db, config=lambda:self.team)
        self.g = Games(self.ws)
        for blocker in (patch.object(Games, "start"), patch("werewolf.RNG.shuffle", lambda deck:None),
                        patch("game_service.model_for", side_effect=AssertionError("external call"))):
            blocker.start()
            self.addCleanup(blocker.stop)

    def deal(self, seats=None, **options):
        self.g.change(dict(action="new", seats=self.members[:9] if seats is None else seats, **options))
        return self.g.table

    def test_reserved_names_and_replaced_commands_are_rejected_before_dealing(self):
        for name in ("法官", "匿名\x00", "系统", "上帝"):
            with self.assertRaises(ValueError):
                self.deal([None]+self.members[1:9], host_name=name)
        for retired in ("instance", "instances", "persona", "lessons", "lesson"):
            with self.assertRaisesRegex(ValueError, "刷新"):
                self.deal(**{retired:None})
        with self.assertRaises(ValueError):
            self.g.change(dict(action="new", seats=self.members[:9]), peer="outsider")
        with self.assertRaisesRegex(ValueError, "只能占"):
            self.deal(["Alpha"]*12)
        self.assertFalse(self.g.state()["rooms"])

    def test_personal_judgments_are_local_and_retired_move_fields_cannot_write(self):
        t = self.deal([None]+self.members[1:9])
        move = dict(action="move", room=1, rev=t.view()["rev"], choice="say", text="一起开局",
                    reads=[dict(target=3, suspicion=23, judgment="暂时相信")], note="先听听")
        before = self.g.saved
        with self.assertRaisesRegex(ValueError, "刷新"):
            self.g.change(dict(move, lesson="伪造记忆", instance="old", persona={"style":"坏值"}))
        self.assertEqual(self.g.saved, before)
        self.g.change(move)
        self.assertEqual(t.view()["my_mind"]["note"], "先听听")
        self.assertEqual(t.view()["my_mind"]["reads"][0]["suspicion"], 23)
        self.assertNotIn("伪造记忆", encode(t.view(True)))
        self.assertNotIn("先听听", encode(t.prompt()))
        self.assertNotIn("坏值", encode(t.view(True)))

    def test_turn_id_survives_interruptions_but_not_next_action(self):
        self.deal([None]+self.members[1:9])
        key = self.g.state()["game"]["action"]["turn_key"]
        self.g.change(dict(action="pause", room=1))
        self.assertEqual(self.g.state(god=True)["game"]["action"]["turn_key"], key)
        games = Games(self.ws)
        games.change(dict(action="resume", room=1))
        self.assertEqual(games.state()["game"]["action"]["turn_key"], key)
        games.change(dict(action="move", choice="skip", rev=games.table.view()["rev"], room=1))
        self.assertIsNone(games.state()["game"]["action"])
        self.assertNotIn(key, encode(games.table.prompt()))
        with patch("game_service.play", return_value=dict(choice="skip")):
            games.loop()
        self.assertNotEqual(games.state()["game"]["action"]["turn_key"], key)

    def test_full_twelve_seat_game_uses_one_authorized_card_and_one_short_term_mind_per_request(self):
        rng = random.Random(12)
        for index, agent in enumerate(self.members, 1):
            self.team[agent].update(personality=f"性格标记[{index}]", instructions="私聊工具指令")
            with self.db:
                save_note(self.db, agent, "约定", f"共享设定[{index}]", "测试", 0, "shared", "user")
                save_note(self.db, agent, "私聊", f"私人标记[{index}]", "测试", 0, "private", "user")
        collected, awards = [], []
        def provider(board):
            controller = board.me
            self.assertEqual(list(board.team), [controller])

            class Model:
                def __call__(model, messages, tools):
                    rules, body = [m["content"] for m in messages]
                    data = json.loads(body)
                    i = data["seat"]
                    collected.append(i)
                    self.assertEqual(controller, self.members[i-1])
                    self.assertEqual(encode(messages).count("性格标记"), 1)
                    self.assertIn(f"性格标记[{i}]", rules)
                    self.assertNotIn("私聊工具指令", rules)
                    self.assertNotIn("私人标记", body)
                    self.assertTrue(all(type(p["agent"]) is bool for p in data["players"]))
                    action = data["action"]
                    options = list(action["options"])
                    self.assertEqual([tool["name"] for tool in tools], ["play"])
                    self.assertNotIn("lesson", encode(tools))
                    for j in range(1,13):
                        if j != i:
                            self.assertNotIn(f"本局笔记[{j}]", body)
                    if action["op"] == "award":
                        awards.append(i)
                        self.assertNotIn("role_card", data)
                        args = dict(choice=str(i), second=options[0], text="", note="", reads=[])
                    else:
                        self.assertEqual(body.count("共享设定"), 1)
                        self.assertIn(f"共享设定[{i}]", body)
                        choice = rng.choice(options)
                        args = dict(choice=choice, text="先核对发言。" if choice=="say" else "", second="",
                                    reads=[dict(target=i%12+1, suspicion=0, judgment="待观察")], note=f"本局笔记[{i}]")
                    return dict(name="play", arguments=args)
            return Model()

        with patch("werewolf.RNG", rng), patch("game_service.model_for", side_effect=provider):
            t = self.deal(self.members)
            for _ in range(4):
                self.g.loop()
                if t.status == "ended":
                    break
                self.assertTrue(t.stale==0 and t.paused, t.error)
                self.g.change(dict(action="resume", room=1))
        self.assertEqual(t.status, "ended", t.error)
        self.assertGreater(len(collected), 12)
        self.assertCountEqual(awards, range(1,13))
        self.assertEqual(len(t.ratings), 12)
        self.assertEqual(len({p["agent"] for p in t.players}), 12)
        self.assertNotIn("本局笔记", encode(t.view()))
        self.assertIn("本局笔记", encode(t.view(True)))
        for private in ("性格标记", "私聊工具指令", "私人标记", "共享设定"):
            self.assertNotIn(private, self.g.saved.decode("utf8"))
        self.assertEqual(self.g.state()["usage"]["total"]["succeeded"], len(collected))
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0], 24)
        self.assertFalse(self.g.state()["reviews"])

    def test_renamed_member_does_not_rewrite_public_history_or_reuse_judgments(self):
        t = self.deal()
        old = t.player(1)["name"]
        self.g.change(dict(action="finish", room=self.g.id))
        with patch("game_service.play", return_value=dict(choice="1", second="2")):
            self.g.loop()
        self.assertEqual(t.status, "ended")
        self.team["Alpha"].update(name="新称呼", model="new-model")
        fresh = self.deal()
        self.assertEqual(fresh.player(1)["agent"], "Alpha")
        self.assertEqual(fresh.player(1)["name"], "新称呼")
        self.assertEqual(self.g.state(selected=1)["game"]["players"][0]["name"], old)
        self.assertTrue(all(not m["reads"] and not m["note"] for m in fresh.minds.values()))
        self.assertFalse(fresh.ratings)
