"""Host-only HTTP boundary for rooms, memories and verified table facts."""
from unittest.mock import patch
import unittest

import test_public_rounds as games
import test_workspace_routes as routes
from board import encode
from game_archive import dump_table


class SocialHTTP(unittest.TestCase):
    request = routes.WorkspaceRoutes.request

    def setUp(self):
        routes.WorkspaceRoutes.setUp(self)
        team = self.workspace.config()
        team.update(C=dict(name="丙", task_tools=[]), D=dict(name="丁", task_tools=[]))
        self.workspace.profiles.write_text(encode(team), "utf8")
        self.group = ["Alpha", "Beta", "C"]

        def model(board):
            def speak(messages, tools):
                return dict(name="speak", arguments=dict(text="公开发言 " + board.me, done=True))
            return speak
        stub = patch("discussion.model_for", model)
        stub.start()
        self.addCleanup(stub.stop)
        self.addCleanup(self.join)

    def join(self):
        worker = self.workspace.room.worker
        if worker:
            worker.join(5)
            self.assertFalse(worker.is_alive())

    def room(self):
        topic = self.request("room", dict(agent="C", action="send", members=self.group,
                                          mode="panel", rounds=2, text="公开讨论"))["topic"]
        self.join()
        return dict(action="save", agent="Beta", kind="event", source="room", body="解决了一个难题",
                    origin=dict(topic=topic, line=1))

    def test_ordered_room_http_and_legacy_pair(self):
        bad = dict(agent="C", action="auto", members=self.group, rounds=1)
        for extras in (dict(mode=None), dict(first="C"), dict(second="C"), dict(members=None),
                       dict(mode="unknown"), dict(members=["C", "C"]), dict(members=["C", "other"])):
            self.request("room", dict(bad, **extras), 400)
        self.assertIsNone(self.request("state?view=room")["room"])
        self.room()
        state = self.request("state?view=room")
        self.assertTrue(state["blind"] and state["multi"])
        self.assertEqual((state["room"]["mode"], state["room"]["members"]), ("panel", self.group))
        self.assertEqual([m["author"] for m in state["items"]], ["我", *self.group])
        self.request("room", dict(bad, action="resume", topic=1), 400)
        self.request("room", dict(agent="C", action="auto", first="Beta", second="D", rounds=1))
        self.join()
        self.assertEqual(self.request("state?view=room")["room"]["members"], ["Beta", "D"])
        self.assertEqual(self.request("state?view=room&chat=1")["room"]["members"], self.group)

    def test_free_only_uses_a_host_verified_topic_threshold_and_two_distinct_calls(self):
        start = dict(agent="C", action="send", text="一起聊聊", members=self.group, mode="free", budget=2)
        for invalid in (None, False, "3.5", 5, 0, []):
            self.request("room", dict(start, threshold=invalid), 400)
        self.request("room", dict(start, threshold=3, mode="round"), 400)
        calls = []
        def model(board):
            def speak(messages, tools):
                tool = tools[0]["name"]
                calls.append((board.me, tool))
                if tool == "rate_interest":
                    raw = {"Alpha": 4, "Beta": 4.1, "C": 5}[board.me]
                    return dict(name=tool, arguments=dict(motivation=raw))
                return dict(name=tool, arguments=dict(text="第二步生成的发言", done=False))
            return speak
        with patch("discussion.model_for", model):
            self.request("room", dict(start, threshold=4))
            self.join()
        state = self.request("state?view=room")
        self.assertEqual([m["author"] for m in state["items"]], ["我", "C", "Beta"])
        self.assertEqual(calls, [(k, "rate_interest") for k in self.group] + [("C", "speak"), ("Beta", "speak")])
        self.assertEqual(state["room"]["threshold"], 4)
        self.assertNotIn("motivation", encode(state))
        self.request("room", dict(agent="C", action="resume", topic=1, threshold=3.9), 400)

    def test_host_curates_a_single_versioned_event_with_verified_origin(self):
        command = self.room()
        preview = self.request("bonds?agent=C&topic=1&line=1")
        self.assertEqual(preview["witnesses"], self.group)
        self.assertEqual(preview["author"], "我")
        self.request("bonds", command, 403, origin="https://other.example")
        for extra in (dict(witnesses=["C", "D"]), dict(agent="D"), dict(origin=dict(topic=1, line=True)),
                      dict(origin=dict(topic=2, line=1)), dict(peer="C"), dict(writer="agent"),
                      dict(body="  "), dict(body="x"*241), dict(kind="fact")):
            self.request("bonds", dict(command, **extra), 400)
        for query in ("agent=C&agent=D", "agent=C&peer=C", "agent=C&before=-1", "agent=C&before=",
                      "agent=D&topic=1&line=1", "agent=C&topic=1", "agent=C&all=1", "agent=unknown"):
            self.request("bonds?" + query, status=400)
        first = self.request("bonds", command)
        self.assertEqual(self.request("bonds", command), first)
        self.request("bonds", dict(command, body="第二次提交不应覆盖"), 400)
        edit = dict(agent="C", action="revise", id=first["id"], rev=1, body="复核后的经历")
        self.assertEqual(self.request("bonds", edit)["rev"], 2)
        self.request("bonds", edit, 400)
        self.assertEqual(self.request("bonds?agent=Beta&peer=C")["items"][0]["body"], edit["body"])
        self.assertEqual(self.request("bonds?agent=D")["items"], [])
        page = self.request("state?view=room")
        self.assertTrue(page["bond_lines"]["1"]["event"])
        self.assertNotIn(edit["body"], encode(page))
        card = self.request("state?view=card&agent=C")
        self.assertEqual(card["bonds"]["items"][0]["author"], "我")
        self.assertNotIn(edit["body"], encode(card["items"]))
        forget = dict(agent="C", action="forget", id=first["id"], rev=1)
        self.request("bonds", forget, 400)
        self.request("bonds", dict(forget, rev=2, agent="D"), 400)
        self.assertTrue(self.request("bonds", dict(forget, rev=2))["deleted"])
        self.assertFalse(self.request("bonds?agent=Alpha")["items"])
        self.assertEqual(len(self.request("state?view=room")["items"]), 4)

    def test_observation_is_not_reciprocal_or_in_the_public_feed(self):
        command = dict(self.room(), kind="impression", peer="C", body="只属于乙的观察")
        for person in ("Beta", "D", "unknown"):
            self.request("bonds", dict(command, peer=person), 400)
        item = self.request("bonds", command)
        self.assertEqual((item["owner"], item["peer"], item["writer"]), ("Beta", "C", "user"))
        self.assertEqual(self.request("bonds?agent=Beta&peer=C")["items"][0]["id"], item["id"])
        self.assertNotIn(command["body"], encode(self.request("bonds?agent=C&topic=1&line=1")))
        self.assertIn(command["body"], encode(self.request("bonds?agent=Beta&topic=1&line=1")))
        self.assertEqual(self.request("bonds?agent=Beta&peer=Alpha")["items"], [])
        for url in ("state?view=card&agent=C", "state?view=room", "state?view=chat&agent=Beta",
                    "bonds?agent=C", "bonds?agent=D", "bonds?agent=Alpha"):
            self.assertNotIn(command["body"], encode(self.request(url)))
        self.request("bonds", dict(action="forget", agent="C", id=item["id"], rev=1), 400)
        self.assertFalse(self.request("state?view=room")["bond_lines"]["1"]["event"])

    def test_game_rechecks_ledger_and_audience_and_never_accepts_arbitrary_text(self):
        table = games.deal("beacon")
        for _ in range(3):
            games.play_round(table)
        table.skip_review()
        with self.workspace.conn() as c:
            room = c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                VALUES(?,?,?,?,?)""", (len(table.players), table.status, table.result,
                                        dump_table(table), table.game_type)).lastrowid
        route = f"bonds?agent=Beta&room={room}"
        self.request(f"bonds?agent=C&room={room}", status=400)
        options = self.request(route)["options"]
        self.assertEqual(len(options), 3)
        self.assertNotIn(games.MARKER, encode(options))
        command = dict(agent="Beta", action="save", kind="event", source="game",
                       body=options[1]["body"], origin=dict(room=room, round=2))
        for extras in (dict(body="伪造的结算"), dict(agent="C"), dict(kind="impression", peer="Alpha"),
                       dict(origin=dict(room=room, round=4)), dict(origin=dict(room=room, round=1))):
            self.request("bonds", dict(command, **extras), 400)
        event = self.request("bonds", command)
        self.assertEqual([row["saved"] for row in self.request(route)["options"]], [False, True, False])
        self.assertEqual(self.request("bonds?agent=Alpha")["items"][0], event)
        self.assertFalse(self.request("bonds?agent=C")["items"])
        self.request("bonds", dict(agent="Beta", action="revise", id=event["id"], rev=1, body="改写结果"), 400)
        self.assertTrue(self.request("backup", dict(agent="Beta", action="create"))["verified"])
        self.request("bonds", dict(agent="Beta", action="forget", id=event["id"], rev=1))
        self.assertFalse(self.request(route)["options"][1]["saved"])

    def test_connection_alias_is_preserved_and_not_exposed_through_settings(self):
        profile = self.workspace.config()
        profile["C"].update(provider="openai", model="example-v1", timeout=100, connection="offline_alias")
        self.workspace.profiles.write_text(encode(profile), "utf8")
        settings = dict(model="example-v2", timeout=120, steps=8, task_tools=[])
        for extra in (dict(effort="high"), dict(connection="other"), dict(base_url="https://example.invalid")):
            self.request("settings", dict(agent="C", values=dict(settings, **extra)), 400)
        self.request("settings", dict(agent="C", values=settings))
        saved = self.workspace.config()["C"]
        self.assertEqual(saved["connection"], "offline_alias")
        self.assertEqual(saved["model"], "example-v2")
        self.assertNotIn("effort", saved)
        self.assertNotIn("offline_alias", encode(self.request("state?view=room")))
