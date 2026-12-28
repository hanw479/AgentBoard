"""Model contracts using a loopback service and synthetic profiles."""
from copy import deepcopy
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import threading
from unittest.mock import patch

from board import encode
from model_checks import SCENES, _example, check_profile, main
from test_openai_model import LoopbackCase, PROFILE, USAGE, DONE, event, function, response, tool_event


def speak():
    return dict(name="speak", description="本次调用者提供的发言规则", parameters={
        "type": "object", "additionalProperties": False, "required": ["text", "done"],
        "properties": {
            "text": {"type": "string"}, "done": {"type": "boolean"},
            "audience": {"type": "array", "items": {"type": "string"}},
            "marker": {"type": "integer"},
        },
    })


MESSAGES = [dict(role="system", content="本轮规则"), dict(role="user", content="本轮输入")]


class GroupContract(LoopbackCase):
    def setUp(self):
        super().setUp()
        self.tool = speak()
        self.original = deepcopy(self.tool)
        self.full = dict(text="公开内容", done=False, audience=["A", "B", "C"], marker=0)
        self.short = dict(text="公开内容", done=False)

    def tearDown(self):
        self.assertEqual(self.tool, self.original)

    def check_rules(self, rules):
        self.assertIn("本轮规则", rules)
        self.assertIn(self.tool["description"], rules)
        for stale in ("card_note", "card_field", "targets", "双方"):
            self.assertNotIn(stale, rules)

    def test_strict_output_preserves_omission_and_zero(self):
        model = self.load()
        for args in (self.short, self.full):
            self.reply = response(encode(dict({"audience": None, "marker": None}, **args)))
            raw = model.structured("本轮输入", self.tool["parameters"], "本轮规则")
            self.assertEqual(json.loads(raw), args)
            body = self.requests[-1][1]
            self.assertEqual(body["messages"], MESSAGES)
            schema = body["response_format"]["json_schema"]["schema"]
            self.assertEqual(set(schema["required"]), set(schema["properties"]))
            self.assertEqual(schema["properties"]["audience"]["anyOf"],
                             [self.tool["parameters"]["properties"]["audience"], {"type": "null"}])

    def test_json_mode_receives_the_actual_speak_definition(self):
        self.configure(tool_mode="json")
        self.reply = response(encode(dict(name="speak", arguments=self.full)))
        self.assertEqual(self.load()(MESSAGES, [self.tool]), dict(name="speak", arguments=self.full))
        body = self.requests[-1][1]
        rules = body["messages"][0]["content"]
        self.check_rules(rules)
        self.assertIn(encode([self.tool]), rules)
        self.assertEqual(body["messages"][-1], MESSAGES[-1])
        self.assertNotIn("tools", body)

    def test_flat_single_call_accepts_only_defined_optional_fields(self):
        self.configure(tool_mode="json")
        model = self.load()
        for args in (self.short, self.full):
            self.reply = response(encode(args))
            self.assertEqual(model(MESSAGES, [self.tool]), dict(name="speak", arguments=args))
        for args in (dict(text="漏必填"), dict(self.short, extra=True),
                     dict(name="play", arguments=self.full)):
            self.reply = response(encode(args))
            self.assertIsNone(model(MESSAGES, [self.tool]))

    def test_cancel_and_receipts_do_not_require_a_preview(self):
        model = self.load()
        model.cancel = threading.Event()
        model.cancel.set()
        usage = []
        model.on_usage = usage.append
        with self.assertRaisesRegex(RuntimeError, "取消"):
            model(MESSAGES, [self.tool])
        self.assertFalse(self.requests)
        self.assertFalse(usage)
        model.cancel.clear()
        self.reply = response(calls=[function("speak", self.full)])
        self.assertEqual(model(MESSAGES, [self.tool])["arguments"], self.full)
        self.assertEqual(len(usage), 1)
        self.assertEqual(usage[0]["total_tokens"], USAGE["total_tokens"])
        self.assertFalse(self.requests[0][1].get("stream"))


class ScenarioChecks(LoopbackCase):
    def test_documented_examples_load_without_network_and_disclose_limits(self):
        sample = Path(__file__).with_name("openai.example.json")
        with patch.dict("os.environ", AGENTBOARD_OPENAI_CONFIG=str(sample),
                        AGENTBOARD_CHAT_API_KEY=self.secret), \
                patch("http.client.HTTPConnection.connect", side_effect=AssertionError("network")), \
                patch("http.client.HTTPSConnection.connect", side_effect=AssertionError("network")):
            local = check_profile(PROFILE)["checks"]
            remote = check_profile(dict(PROFILE, connection="gateway"))
        self.assertIn("JSON", local["group"]["detail"])
        self.assertEqual(local["stream"]["status"], "unavailable")
        self.assertTrue(remote["ok"])
        self.assertNotIn(self.secret, encode(remote))

    def test_default_checks_do_not_contact_a_provider_or_open_a_database(self):
        with patch("http.client.HTTPConnection.connect", side_effect=AssertionError("network")), \
                patch("sqlite3.connect", side_effect=AssertionError("database")), \
                patch("subprocess.Popen", side_effect=AssertionError("CLI")):
            report = check_profile(PROFILE)
            self.assertTrue(report["ok"])
            self.assertEqual(set(report["checks"]), set(SCENES))
            self.assertEqual({item["status"] for item in report["checks"].values()}, {"configured"})
            for profile in (dict(PROFILE, enabled=False), dict(PROFILE, connection="missing"),
                            dict(PROFILE, provider="other"), dict(PROFILE, model=None)):
                self.assertFalse(check_profile(profile, "group", probe=True)["ok"])
        self.assertFalse(self.requests)

    def test_only_requested_capabilities_affect_the_result(self):
        self.configure(stream=False, tool_mode="json", structured_mode="off")
        self.assertTrue(check_profile(PROFILE, "group")["ok"])
        self.assertIn("JSON", check_profile(PROFILE, "group")["checks"]["group"]["detail"])
        for scene in ("structured", "stream"):
            report = check_profile(PROFILE, scene, probe=True)
            self.assertFalse(report["ok"])
            self.assertEqual(report["checks"][scene]["status"], "unavailable")
        self.assertTrue(check_profile(PROFILE, "cancel", probe=True)["ok"])
        self.assertEqual(check_profile(PROFILE, "timeout", probe=True)["checks"]["timeout"]["status"],
                         "configured")
        self.assertFalse(self.requests)

    def test_text_only_connection_discloses_disabled_scenes_without_probing(self):
        self.configure(tool_mode="off", structured_mode="off", stream=False)
        report = check_profile(PROFILE)
        self.assertFalse(report["ok"])
        for scene, check in report["checks"].items():
            unavailable = scene in ("private", "group", "game", "structured", "stream")
            self.assertEqual(check["status"], "unavailable" if unavailable else "configured")
        self.assertFalse(self.requests)

    def test_game_probe_has_only_live_turn_fields(self):
        tools, expected = _example("game")
        self.assertEqual([tool["name"] for tool in tools], ["play"])
        schema = tools[0]["parameters"]
        fields = {"text", "choice", "second", "reads", "note"}
        self.assertEqual(set(schema["required"]), fields)
        self.assertEqual(set(expected["arguments"]), fields)
        self.assertEqual(set(schema["properties"]), fields)

    def test_probes_use_synthetic_inputs_and_check_return_values(self):
        def simulate(body):
            if "response_format" in body:
                return response('{"text":"OK"}')
            if not body.get("tools"):
                return response("OK")
            requested = json.loads(body["messages"][-1]["content"])
            call = function(requested["name"], requested["arguments"])
            if body.get("stream"):
                return [tool_event(encode(requested["arguments"]), requested["name"]),
                        event({}, "tool_calls"), event({}, choices=[], usage=USAGE), DONE]
            return response(calls=[call])

        self.reply = simulate
        report = check_profile(dict(PROFILE, name="真实称呼", instructions="私人角色指令"), probe=True)
        self.assertTrue(report["ok"], report)
        self.assertEqual(len(self.requests), 7)
        for key in set(SCENES) - {"timeout"}:
            self.assertEqual(report["checks"][key]["status"], "passed")
        for private in ("真实称呼", "私人角色指令", self.secret):
            self.assertNotIn(private, encode(self.requests))
            self.assertNotIn(private, encode(report))

        self.reply = response("不符合自检要求")
        self.assertFalse(check_profile(PROFILE, "text", probe=True)["ok"])
        self.reply = lambda body: dict(simulate(body), usage=None)
        result = check_profile(PROFILE, "usage", probe=True)
        self.assertFalse(result["ok"])
        self.assertIn("回执", result["checks"]["usage"]["detail"])

    def test_no_default_model_is_inferred(self):
        for model in (None, " ", ""):
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, "模型 ID"):
                self.load(model=model)
        self.assertFalse(self.requests)

    def test_invalid_config_and_provider_text_cannot_be_echoed_by_a_check(self):
        self.configure(api_key_env="AGENTBOARD_MOCK_KEY_INVALID")
        with patch.dict("os.environ", AGENTBOARD_MOCK_KEY_INVALID=""):
            report = check_profile(PROFILE, "group", probe=True)
        self.assertIn("环境变量", report["checks"]["group"]["detail"])
        self.assertFalse(self.requests)
        with patch("model_checks.model_for", side_effect=RuntimeError(self.secret)):
            self.assertNotIn(self.secret, encode(check_profile(PROFILE)))

    def test_cli_is_static_by_default_and_never_echoes_remote_errors(self):
        path = self.root / "synthetic.json"
        path.write_text(encode(dict(offline=PROFILE)), "utf8")
        args = ["--profiles", str(path), "--agent", "offline", "--scene", "text"]
        stdout = StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(main(args), 0)
            self.assertFalse(self.requests)
            self.code = 401
            self.reply = dict(error=dict(message=self.secret))
            self.assertEqual(main([*args, "--probe"]), 1)
        self.assertEqual(len(self.requests), 1)
        for private in (self.url, self.secret, str(path), "AGENTBOARD_MOCK_KEY"):
            self.assertNotIn(private, stdout.getvalue())
        self.assertIn("failed", stdout.getvalue())
        self.assertIn("401", stdout.getvalue())

    def test_cli_rejects_invalid_member_ids_before_checking_any_connection(self):
        path = self.root / "synthetic.json"
        for member in ("我", " leading", "trailing ", ""):
            with self.subTest(member=member), redirect_stdout(StringIO()), patch("model_checks.model_for") as load:
                path.write_text(encode({member: PROFILE}), "utf8")
                self.assertEqual(main(["--profiles", str(path), "--agent", member]), 1)
                load.assert_not_called()
        self.assertFalse(self.requests)
