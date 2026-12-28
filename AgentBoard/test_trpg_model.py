"""Structured campaign decisions through the local Chat Completions test server."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event
from unittest.mock import MagicMock, patch

from board import encode
from streaming import ModelTimeout
from test_openai_model import LoopbackCase, PROFILE, RECEIPT, response
import trpg_model


TEAM = {"actor": dict(PROFILE, instructions="private-profile", personality="private-persona")}
FIELDS = dict(text=dict(type="string"), move=dict(type="string", enum=["找", "走"]),
              difficulty=dict(type="integer"), done=dict(type="boolean"))
SCHEMA = dict(type="object", properties=FIELDS, required=list(FIELDS), additionalProperties=False)
ANSWER = dict(text="我仔细搜查柜台。", move="找", difficulty=12, done=False)
SYSTEM = "只为本席给出行动。"


class StructuredTests(LoopbackCase):
    def setUp(self):
        super().setUp()
        self.cancel = Event()

    def invoke(self, payload=None, schema=SCHEMA):
        return trpg_model.invoke(TEAM, "actor", SYSTEM, payload or {"seat": 1}, schema, self.cancel)

    def test_timeout_keeps_its_type_without_exposing_provider_details(self):
        with patch("openai_model.OpenAIModel.structured", side_effect=ModelTimeout("private-prompt")):
            with self.assertRaisesRegex(ModelTimeout, "超时") as error:
                self.invoke()
        self.assertNotIn("private-prompt", str(error.exception))
        self.assertFalse(self.requests)

    def test_raw_provider_contracts_and_fresh_contexts(self):
        self.reply = response(encode(ANSWER))
        for mode in ("json_schema", "json_object", "prompt"):
            self.configure(structured_mode=mode)
            for seat in (1, 2):
                with self.subTest(mode=mode, seat=seat):
                    data = {"seat": seat, "history": ['中文 "本席" ' + str(seat)]}
                    self.assertEqual(self.invoke(data), ANSWER)
                    body = self.requests[-1][1]
                    self.assertEqual(body["model"], PROFILE["model"])
                    self.assertFalse(body.get("stream"))
                    self.assertNotIn("tools", body)
                    self.assertNotIn("private-", encode(body))
                    system, user = body["messages"]
                    self.assertEqual(system["role"], "system")
                    self.assertIn(SYSTEM, system["content"])
                    self.assertEqual(user, {"role": "user", "content": encode(data)})
                    if mode == "json_schema":
                        self.assertEqual(body["response_format"]["json_schema"]["schema"], SCHEMA)
                    else:
                        self.assertIn(encode(SCHEMA), system["content"])
        self.assertEqual(len(self.requests), 6)

    def test_malformed_response_is_rejected_without_retry_or_echo(self):
        invalid = [None, "bad", [], {"name": "speak", "arguments": ANSWER},
                   dict(ANSWER, extra="private-key"), dict(ANSWER, difficulty=True),
                   dict(ANSWER, difficulty=1.0), dict(ANSWER, done=1), dict(ANSWER, text=[]),
                   dict(ANSWER, move="other"), {k: v for k, v in ANSWER.items() if k != "text"}]
        responses = [*map(encode, invalid), "not JSON private-key",
                     '{"text":"private-key",' + encode(ANSWER)[1:]]
        for n, raw in enumerate(responses, 1):
            with self.subTest(raw=raw):
                # Check both the adapter and campaign validation independently.
                self.reply = response(raw)
                with self.assertRaises(RuntimeError) as error:
                    self.invoke()
                self.assertEqual(len(self.requests), n)
                self.assertNotIn("private-key", str(error.exception))
                with patch("openai_model.OpenAIModel.structured", return_value=raw) as structured:
                    with self.assertRaises(ValueError) as error:
                        self.invoke()
                structured.assert_called_once()
                self.assertNotIn("private-key", str(error.exception))

    def test_invalid_schema_never_launches(self):
        for bad in [dict(SCHEMA, additionalProperties=True), dict(SCHEMA, required=["text"]),
                    dict(SCHEMA, properties=dict(FIELDS, text={"type": "array"})),
                    dict(SCHEMA, properties=dict(FIELDS, text={"type": "object"})),
                    dict(SCHEMA, properties=dict(FIELDS, text={"type": "string", "enum": [1]}))]:
            with self.subTest(schema=bad), self.assertRaises(ValueError):
                self.invoke(schema=bad)
        self.assertFalse(self.requests)

    def test_silent_provider_is_interruptible(self):
        self.reply = None
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(self.invoke)
            try:
                self.assertTrue(self.started.wait(2))
                self.cancel.set()
                with self.assertRaisesRegex(RuntimeError, "取消"):
                    pending.result(timeout=2)
            finally:
                self.release.set()
        self.assertEqual(len(self.requests), 1)

    def test_structured_receipts_without_publishing_deltas(self):
        from trpg_service import Signal
        self.cancel = Signal()
        self.reply = response(encode(ANSWER))
        with patch("openai_model.visible", side_effect=AssertionError("partial response")):
            self.assertEqual(self.invoke({"task": "act"}), ANSWER)
        self.assertFalse(self.requests[0][1].get("stream"))
        usage = self.cancel.attempt.result()
        self.assertEqual({k: usage[k] for k in RECEIPT}, RECEIPT)

    def test_cancel_before_and_during_call_and_hide_failures(self):
        self.cancel.set()
        with self.assertRaisesRegex(RuntimeError, "取消"):
            self.invoke()
        self.assertFalse(self.requests)

        def interrupt(body):
            self.cancel.set()
            return response(encode(ANSWER))

        self.cancel.clear()
        self.reply = interrupt
        with self.assertRaisesRegex(RuntimeError, "取消"):
            self.invoke()
        self.assertEqual(len(self.requests), 1)

        self.cancel.clear()
        with patch("openai_model.OpenAIModel.structured", side_effect=OSError("private-device-location")):
            with self.assertRaises(RuntimeError) as error:
                self.invoke()
        self.assertNotIn("private-device", str(error.exception))

    def test_cancel_during_model_lookup_never_starts_or_counts_a_call(self):
        self.cancel.begin_call = MagicMock()
        provider = MagicMock()

        def delayed_lookup(board):
            self.cancel.set()
            return provider

        with patch("trpg_model.model_for", side_effect=delayed_lookup):
            self.assertRaisesRegex(RuntimeError, "取消", self.invoke, {"task": "act"})
        provider.structured.assert_not_called()
        self.cancel.begin_call.assert_not_called()

    def test_judge_receives_the_action_only_once_without_altering_the_history(self):
        text = "我将抵达站台的钟点和站牌核对。"
        history = [{"kind": "opening", "text": "开场"}, {"kind": "act", "seat": 1, "text": text}]
        payload = dict(task="judge", text=text, seat=1, history=history)
        self.reply = response(encode(ANSWER))
        self.assertEqual(self.invoke(payload), ANSWER)
        actual = json.loads(self.requests[0][1]["messages"][-1]["content"])
        self.assertEqual(actual["history"], history[:-1])
        self.assertEqual(actual["text"], text)
        self.assertEqual(len(payload["history"]), 2)
        self.assertEqual(encode(actual).count(text), 1)
