"""Send synthetic Werewolf actions to an isolated Chat Completions server."""
import json
from threading import Event
from unittest.mock import patch

from board import encode
from game_service import play
from live import model_for
from test_openai_model import LoopbackCase, PROFILE, function, response
from werewolf import Table


def deal():
    seats = [dict(agent=f"member-{i}", name=f"player-{i}") for i in range(1, 10)]
    with patch("werewolf.RNG.shuffle", lambda deck: None):
        return Table(seats)


class WolfModelTests(LoopbackCase):
    def invoke(self, mode, payload, arguments, name="play"):
        key = "member-" + str(payload["seat"])
        team = {key: dict(PROFILE, name="base-name", personality="base-trait",
                               style="base-style", instructions="base-rules")}
        cancel = Event()
        self.configure(tool_mode=mode)
        created = []

        def load(board):
            self.assertEqual(board.me, key)
            created.append(model_for(board))
            return created[-1]

        self.reply = (response(calls=[function(name, arguments)]) if mode == "native"
                      else response(encode(dict(name=name, arguments=arguments))))
        count = len(self.requests)
        with patch("game_service.model_for", side_effect=load):
            result = play(team, key, payload, cancel)
        model, = created
        self.assertIs(model.cancel, cancel)
        self.assertEqual(len(self.requests), count + 1)
        body = self.requests[-1][1]
        self.assertFalse(body.get("stream"))
        rules = body["messages"][0]["content"]
        if mode == "native":
            tools = [entry["function"] for entry in body["tools"]]
        else:
            self.assertNotIn("tools", body)
            tools = json.loads(rules.splitlines()[-1])
        self.assertEqual([tool["name"] for tool in tools], ["play"])
        return result, dict(model=model, schema=tools[0]["parameters"], rules=rules,
                            payload=json.loads(body["messages"][-1]["content"]))

    def assert_object(self, schema, types):
        self.assertEqual(schema["type"], "object")
        self.assertIs(schema["additionalProperties"], False)
        self.assertCountEqual(schema["required"], types.keys())
        self.assertEqual({k: v["type"] for k, v in schema["properties"].items()}, types)

    def test_action_and_award_contract(self):
        for mode in ("native", "json"):
            for award in (False, True):
                with self.subTest(mode=mode, award=award):
                    table = deal()
                    if award:
                        table.finish("fixture")
                        args = dict(text="", choice="1", second="2", reads=[], note="")
                    else:
                        read = dict(target=4, suspicion=82, judgment="new-judgment")
                        args = dict(text="plan", choice="say", second="", reads=[read], note="new-note")
                    payload = table.prompt()
                    result, call = self.invoke(mode, payload, args)
                    schema = call["schema"]
                    self.assert_object(schema, dict(text="string", choice="string", second="string",
                                                    reads="array", note="string"))
                    fields = schema["properties"]
                    self.assert_object(fields["reads"]["items"], dict(target="integer", suspicion="integer",
                                                                      judgment="string"))
                    options = list(payload["action"]["options"])
                    self.assertCountEqual(fields["choice"]["enum"], options)
                    self.assertCountEqual(fields["second"]["enum"], options if award else [""])
                    self.assertEqual(result, args)
                    table.act(payload["seat"], **result)

    def test_same_model_seats_have_separate_prompts(self):
        for mode in ("native", "json"):
            with self.subTest(mode=mode):
                table = deal()
                for i in (1, 2, 3):
                    read = dict(target=4, suspicion=10*i, judgment=f"judgment-{i}")
                    table.act(i, "skip", reads=[read], note=f"note-{i}")
                models = []
                for i in (1, 2):
                    args = dict(text="", choice="4", second="", reads=[], note="")
                    payload = dict(table.prompt(), _identity=f"trait-{i} style-{i}",
                                   role_card=[dict(key="策略", body=f"journal-{i}", scope="group_self")])
                    result, call = self.invoke(mode, payload, args)
                    models.append(call["model"])
                    self.assertEqual(call["payload"]["seat"], i)
                    sent = call["rules"] + encode(call["payload"])
                    for key in ("trait", "style", "journal", "judgment", "note"):
                        self.assertIn(f"{key}-{i}", sent)
                        self.assertNotIn(f"{key}-{3-i}", sent)
                    self.assertFalse("base-" in sent, "base profile included in seat prompt")
                    table.act(i, **result)
                self.assertIsNot(models[0], models[1])

    def test_invalid_tool_response_rejected(self):
        payload = deal().prompt()
        for mode in ("native", "json"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.invoke(mode, payload, [])
            with self.subTest(mode=mode, wrong_tool=True), self.assertRaises(ValueError):
                args = dict(text="", choice="skip", second="", reads=[], note="")
                self.invoke(mode, payload, args, name="speak")
