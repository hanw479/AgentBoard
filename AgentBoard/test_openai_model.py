"""Exercise the Chat Completions wire contract on a disposable loopback server."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from board import Board, encode
from live import model_for
from runtime import run_turn
from streaming import ModelTimeout
import trpg_model


PROFILE = dict(provider="openai", model="test/chat-1", connection="local", timeout=4)
MESSAGES = [dict(role="system", content="指令"), dict(role="user", content="请求")]
SPEAK = dict(name="speak", description="仅本次使用的定义", parameters={
    "type": "object", "additionalProperties": False, "required": ["text", "done"],
    "properties": {"text": {"type": "string"}, "done": {"type": "boolean"},
                   "audience": {"type": "array", "items": {"type": "string"}},
                   "marker": {"type": "integer"}},
})
FINISH = dict(name="finish", parameters={"type": "object", "required": ["answer"],
              "properties": {"answer": {"type": "string"}, "progress": {"type": "string"}}})
USAGE = dict(prompt_tokens=7, completion_tokens=3, total_tokens=10, details="私密诊断")
RECEIPT = dict(input_tokens=7, output_tokens=3, total_tokens=10)


def function(name, arguments):
    raw = arguments if isinstance(arguments, str) else encode(arguments)
    return dict(id="call_0", type="function", function=dict(name=name, arguments=raw))


def response(content=None, *, calls=None, reason=None, **fields):
    message = dict(role="assistant", content=content, **fields)
    if calls is not None:
        message["tool_calls"] = calls
    reason = reason or ("tool_calls" if calls else "stop")
    return dict(model=PROFILE["model"], usage=USAGE,
                choices=[dict(index=0, message=message, finish_reason=reason)])


def event(delta, reason=None, **fields):
    chunk = dict(id="turn", choices=[dict(index=0, delta=delta, finish_reason=reason)])
    chunk.update(fields)
    return ("data: " + encode(chunk) + "\r\n\r\n").encode()


def tool_event(args, name=None, **extra):
    f = dict(arguments=args)
    if name is not None:
        f["name"] = name
    return event(dict(tool_calls=[dict(index=0, type="function", function=f)], **extra))


DONE = b"data: [DONE]\n\n"


class LoopbackCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.requests = []
        self.authorized = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.secret = secrets.token_urlsafe(24)
        self.code = 200
        self.extra_length = 0
        self.omit_length = False
        self.reply = response("中文回复")
        case = self

        class Chat(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.loads(raw)
                case.requests.append((self.path, body))
                case.authorized.append(self.headers.get("Authorization") == "Bearer " + case.secret)
                reply = case.reply(body) if callable(case.reply) else case.reply
                case.started.set()
                try:
                    if reply is None:
                        case.release.wait(5)
                        return
                    self.send_response(case.code)
                    if case.code == 302:
                        self.send_header("Location", case.url + "/elsewhere")
                    if isinstance(reply, list):
                        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                        self.end_headers()
                        for data in reply:
                            if isinstance(data, float):
                                time.sleep(data)
                            elif isinstance(data, threading.Event):
                                data.wait(5)
                            else:
                                self.wfile.write(data)
                    else:
                        data = reply if isinstance(reply, bytes) else encode(reply).encode()
                        self.send_header("Content-Type", "application/json")
                        if not case.omit_length:
                            self.send_header("Content-Length", str(len(data) + case.extra_length))
                        self.end_headers()
                        self.wfile.write(data)
                except OSError:
                    pass  # The client deliberately closes timed-out/cancelled requests.

        http = ThreadingHTTPServer(("127.0.0.1", 0), Chat)
        http.daemon_threads = False
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        self.addCleanup(self.release.set)
        threading.Thread(target=http.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{http.server_port}"
        self.path = self.root / "connections.json"
        self.connection = dict(base_url=self.url + "/gateway/v1/", api_key_env="AGENTBOARD_MOCK_KEY")
        self.configure()
        env = patch.dict(os.environ, AGENTBOARD_OPENAI_CONFIG=str(self.path), AGENTBOARD_MOCK_KEY=self.secret)
        env.start()
        self.addCleanup(env.stop)

    def configure(self, **changes):
        self.path.write_text(encode(dict(local=dict(self.connection, **changes))), encoding="utf8")

    def load(self, **changes):
        return model_for(SimpleNamespace(me="local-test", team={"local-test": dict(PROFILE, **changes)}))


class ChatCompletions(LoopbackCase):
    def test_text_auth_payload_and_numeric_receipts_only(self):
        model = self.load(name="不会转发", personality="私人卡片", effort="high")
        usage = []
        model.on_usage = usage.append
        self.assertEqual(model.generate(MESSAGES), "中文回复")
        self.assertEqual(self.authorized, [True])
        path, body = self.requests[0]
        self.assertEqual(path, "/gateway/v1/chat/completions")
        self.assertEqual(body["model"], PROFILE["model"])
        self.assertEqual(body["messages"], MESSAGES)
        self.assertFalse(set(body) - {"model", "messages", "stream"})
        self.assertNotIn(self.secret, repr(vars(model)))
        self.assertEqual((usage, model.calls), ([RECEIPT], 1))
        self.reply["usage"] = dict(prompt_tokens=True, completion_tokens=-1, total_tokens=2**53)
        self.assertEqual(model(MESSAGES, []), "中文回复")
        self.assertEqual(usage, [RECEIPT])

    def test_native_functions_preserve_order_schema_and_optional_arguments(self):
        model = self.load()
        tools = deepcopy([SPEAK, FINISH])
        for args in (dict(text="少字段", done=False),
                     dict(text="多字段", done=True, audience=["甲", "乙", "丙"], marker=0)):
            self.reply = response(calls=[function("speak", args)])
            self.assertEqual(model(MESSAGES, tools), dict(name="speak", arguments=args))
            body = self.requests[-1][1]
            self.assertEqual(body["tools"], [dict(type="function", function=t) for t in tools])
            self.assertFalse(body["parallel_tool_calls"])
            self.assertEqual(body["tool_choice"], "required")
        self.assertEqual(tools, [SPEAK, FINISH])

    def test_invalid_inputs_are_rejected_before_a_request(self):
        model = self.load()
        for tools in (None, ["speak"], [dict(name="speak")], [SPEAK, SPEAK], [dict(SPEAK, name="")]):
            with self.assertRaises(ValueError):
                model(MESSAGES, tools)
        for messages in ([], [dict(role="other", content="test")], [dict(content=["test"])]):
            with self.assertRaises(ValueError):
                model.generate(messages)
        self.assertFalse(self.requests)

    def test_native_does_not_guess_from_content_or_repeat_an_invalid_write(self):
        model = self.load()
        args = dict(text="发言", done=False)
        call = function("speak", args)
        self.reply = response(encode(dict(name="speak", arguments=args)))
        with self.assertRaisesRegex(RuntimeError, "工具"):
            model(MESSAGES, [SPEAK])
        self.assertEqual(len(self.requests), 1)
        for calls in ([call, call], [function("post", args)], [function("speak", "[]")],
                      [function("speak", dict(args, done=1))], [function("speak", dict(args, extra=1))],
                      [function("speak", dict(args, audience=[1]))], [function("speak", dict(text="漏字段"))],
                      [function("speak", '{"text":"甲","done":true,"text":"乙"}')]):
            self.reply = response(calls=calls)
            self.assertIsNone(model(MESSAGES, [SPEAK]))
        self.assertEqual(model.calls, len(self.requests))

    def test_json_conversion_rejects_ambiguous_actions_and_values(self):
        self.configure(tool_mode="json")
        model = self.load()
        args = dict(text="可以", done=False, marker=1)
        call = dict(name="speak", arguments=args)
        self.reply = response(encode(call))
        self.assertEqual(model(MESSAGES, [SPEAK]), call)
        body = self.requests[-1][1]
        self.assertNotIn("tools", body)
        self.assertNotIn("tool_choice", body)
        self.assertIn(encode([SPEAK]), body["messages"][0]["content"])
        self.assertEqual(MESSAGES[0]["content"], "指令")
        self.reply = response(encode(args))
        self.assertEqual(model(MESSAGES, [SPEAK]), call)
        for raw in ('{"name":"speak","name":"post","arguments":{}}',
                    '{"text":"甲","text":"乙","done":true}', '{"text":"\\udc00","done":true}',
                    '{"text":"乙","done":true,"marker":NaN}', '{"text":"乙","done":true,"marker":1e400}',
                    encode(dict(call, diagnostic=True)), encode(dict(call, name="post")),
                    "not JSON", "[]", "null"):
            self.reply = response(raw)
            self.assertIsNone(model(MESSAGES, [SPEAK]))

    def test_structured_is_raw_json_isolated_and_never_previewed(self):
        schema = dict(type="object", properties={"move": {"type": "string", "enum": ["进", "退"]}},
                      required=["move"], additionalProperties=False)
        payload = dict(task="act", seat=1)
        self.reply = response(encode(dict(move="进")))
        self.assertEqual(trpg_model.invoke({"tester": PROFILE}, "tester", "规则", payload, schema,
                                           threading.Event()), {"move": "进"})
        usage = []
        for mode in ("json_schema", "json_object", "prompt"):
            self.configure(structured_mode=mode)
            model = self.load()
            model.on_text = lambda _: self.fail("structured preview")
            model.on_usage = usage.append
            self.assertEqual(json.loads(model.structured("数据", schema, "规则")), dict(move="进"))
            body = self.requests[-1][1]
            self.assertFalse(body.get("stream"))
            self.assertNotIn("tools", body)
            if mode == "json_schema":
                self.assertEqual(body["response_format"]["json_schema"]["schema"], schema)
                self.assertTrue(body["response_format"]["json_schema"]["strict"])
            else:
                self.assertIn(encode(schema), body["messages"][0]["content"])
                if mode == "prompt":
                    self.assertNotIn("response_format", body)
                else:
                    self.assertEqual(body["response_format"], dict(type="json_object"))
        self.assertEqual(usage, [RECEIPT] * 3)
        for raw in ('{"move":"进","move":"退"}', '{"move":"无"}', '{"move":true}', '{}'):
            self.reply = response(raw)
            with self.assertRaisesRegex(ValueError, "结构"):
                model.structured("数据", schema, "规则")

    def test_structured_nested_optionals_return_to_the_original_schema(self):
        item = dict(type="object", additionalProperties=False, required=["id"], properties={
            "id": {"type": "integer"}, "flag": {"type": "boolean"}, "label": {"type": "string"}})
        schema = dict(type="object", properties={"notes": {"type": "array", "items": item}},
                      required=["notes"], additionalProperties=False)
        original = deepcopy(schema)
        self.reply = response(encode(dict(notes=[dict(id=0, flag=False, label=None)])))
        raw = self.load().structured("数据", schema, "规则")
        self.assertEqual(json.loads(raw), dict(notes=[dict(id=0, flag=False)]))
        self.assertEqual(schema, original)
        wire = self.requests[0][1]["response_format"]["json_schema"]["schema"]
        self.assertEqual(wire["properties"]["notes"]["items"]["required"], ["id", "flag", "label"])

    def test_explicit_nullable_fields_and_caller_limits(self):
        tool = deepcopy(SPEAK)
        fields = tool["parameters"]["properties"]
        fields["audience"]["maxItems"] = 1
        fields["marker"]["type"] = ["integer", "null"]
        model = self.load()
        args = dict(text="发言", done=False, audience=["A"], marker=None)
        self.reply = response(calls=[function("speak", args)])
        self.assertEqual(model(MESSAGES, [tool])["arguments"], args)
        self.reply = response(calls=[function("speak", dict(args, audience=["A", "B"]))])
        self.assertIsNone(model(MESSAGES, [tool]))
        self.reply = response(encode(args))
        self.assertEqual(json.loads(model.structured("测试", tool["parameters"], "规则")), args)

    def test_real_runtime_uses_one_allowed_action_per_step(self):
        profiles = self.root / "offline.json"
        profiles.write_text(encode(dict(test=dict(PROFILE, name="模拟", task_tools=["create"]))), "utf8")
        board = Board(self.root / "isolated.db", "test", profiles)
        attempts = iter([function("resolve", {"task": 1, "result": "不得执行"}),
                         function("create", {"goal": "离线测试"}),
                         function("finish", dict(answer="已建单", progress="完成", next_step="检查"))])
        self.reply = lambda body: response(calls=[next(attempts)])
        self.assertEqual(run_turn(board, "测试", model_for(board), max_steps=3), "已建单")
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(len(board.tasks()), 1)
        self.assertNotIn("resolve", [t["function"]["name"] for t in self.requests[0][1]["tools"]])


class Streaming(LoopbackCase):
    def setUp(self):
        super().setUp()
        self.model = self.load()
        self.previews, self.usage = [], []
        self.model.on_text = self.previews.append
        self.model.on_usage = self.usage.append

    def test_split_speak_arguments_usage_and_early_visible_snapshot(self):
        def publish(value):
            self.previews.append(value)
            self.release.set()

        self.model.on_text = publish
        chunk = tool_event('{"text":"早', "speak", reasoning_content="不得显示", content="诊断")
        first = chunk.index("早".encode()) + 1
        self.reply = [b": ping\r\n\r\n", event(dict(role="assistant")),
                      chunk[:first], chunk[first:], self.release,
                      tool_event(r'\ud83d'), tool_event(r'\udc0b","done":false,"audience":["私有"]}'),
                      event({}, "tool_calls"), event({}, choices=[], usage=USAGE), DONE]
        result = self.model(MESSAGES, [SPEAK])
        self.assertEqual(result, dict(name="speak", arguments=dict(text="早🐋", done=False, audience=["私有"])))
        self.assertEqual(self.previews, ["早", "早🐋"])
        self.assertEqual(self.usage, [RECEIPT])
        self.assertTrue(self.requests[-1][1]["stream"])
        self.assertEqual(self.requests[-1][1]["stream_options"], {"include_usage": True})

    def test_private_preview_excludes_other_actions_and_fields(self):
        self.reply = [tool_event('{"answer":"中文', "finish"), tool_event('","progress":"不要显示"}'),
                      event({}, "tool_calls"), DONE]
        self.assertEqual(self.model(MESSAGES, [FINISH])["arguments"]["progress"], "不要显示")
        self.assertEqual(self.previews, ["中文"])
        self.previews.clear()
        self.reply = [tool_event('{"answer":"不能外泄"}', "write"), event({}, "tool_calls"), DONE]
        self.assertIsNone(self.model(MESSAGES, [FINISH]))
        self.assertFalse(self.previews)
        self.assertFalse(self.usage)

    def test_fragmented_name_and_null_metadata_in_later_chunks(self):
        start = tool_event("", "spe")
        middle = tool_event('{"text":"说话', "ak")
        end = event({"tool_calls": [{"index": 0, "id": None, "type": None,
                                     "function": {"name": None, "arguments": '","done":true}'}}]})
        self.reply = [start, middle, end, event({}, "tool_calls"), DONE]
        self.assertEqual(self.model(MESSAGES, [SPEAK])["arguments"], dict(text="说话", done=True))
        self.assertEqual(self.previews, ["说话"])

    def test_prompt_json_preview_and_raw_text_content_are_distinct(self):
        self.configure(tool_mode="json", stream_usage=False)
        model = self.load()
        model.on_text = self.previews.append
        model.on_usage = self.usage.append
        self.reply = [event(dict(content='{"name":"finish","arguments":{"answer":"开')),
                      event(dict(content='头","progress":"私密"}}')), event({}, "stop"), DONE]
        self.assertEqual(model(MESSAGES, [FINISH])["arguments"]["answer"], "开头")
        self.assertEqual(self.previews, ["开", "开头"])
        self.assertNotIn("stream_options", self.requests[-1][1])
        self.previews.clear()
        self.reply = [event(dict(reasoning_content="不要显示")), event(dict(content="甲")),
                      event(dict(content="乙"), "stop"), DONE]
        self.assertEqual(model.generate(MESSAGES), "甲乙")
        self.assertEqual(self.previews, ["甲", "甲乙"])
        self.assertFalse(self.usage)

    def test_no_stream_for_unrelated_tools_or_when_disabled(self):
        self.reply = response(calls=[function("play", {"answer": "私有"})])
        self.assertEqual(self.model(MESSAGES, [dict(FINISH, name="play")])["name"], "play")
        self.assertFalse(self.requests[-1][1].get("stream"))
        self.configure(stream=False)
        model = self.load()
        model.on_text = self.previews.append
        self.reply = response(calls=[function("finish", {"answer": "整条"})])
        self.assertEqual(model(MESSAGES, [FINISH])["arguments"]["answer"], "整条")
        self.assertFalse(self.requests[-1][1].get("stream"))
        self.assertFalse(self.previews)

    def test_stream_failure_is_never_a_decision_or_a_non_stream_retry(self):
        whole = tool_event('{"text":"早","done":false}', "speak")
        for i, bad in enumerate([
            response("忽略 stream"), [whole, event({}, "tool_calls")], [whole, DONE],
            [whole, event({}, "length"), DONE], [whole, event({}, "content_filter"), DONE],
            [whole, event({}, "tool_calls", id="unrelated"), DONE],
            [whole, event({}, "tool_calls", error={"message": self.secret}), DONE],
            [whole, event({}, "tool_calls"), event(dict(content="迟到")), DONE],
            [event(dict(refusal="拒绝")), DONE], [b"data: invalid\n\n", DONE],
        ], 1):
            self.reply = bad
            with self.assertRaises(RuntimeError) as caught:
                self.model(MESSAGES, [SPEAK])
            self.assertNotIn(self.secret, str(caught.exception))
            self.assertEqual(len(self.requests), i)

    def test_cancellation_before_connect_waiting_for_headers_and_during_sse(self):
        self.model.cancel = cancel = threading.Event()
        cancel.set()
        with self.assertRaisesRegex(RuntimeError, "取消"):
            self.model.generate(MESSAGES)
        self.assertFalse(self.requests)
        for reply in (None, [b": wait\n\n", self.release]):
            self.started.clear()
            cancel.clear()
            self.reply = reply

            def interrupt():
                self.started.wait(2)
                cancel.set()

            helper = threading.Thread(target=interrupt)
            started = time.monotonic()
            helper.start()
            with self.assertRaisesRegex(RuntimeError, "取消"):
                self.model.generate(MESSAGES)
            helper.join(3)
            self.assertFalse(helper.is_alive())
            self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(len(self.requests), 2)
        self.assertFalse(self.previews)

    def test_silent_and_streaming_deadlines_use_model_timeout(self):
        self.model.timeout = .25
        for reply in (None, [b": wait\n\n", self.release]):
            self.reply = reply
            started = time.monotonic()
            with self.assertRaises(ModelTimeout):
                self.model.generate(MESSAGES)
            self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(len(self.requests), 2)

    def test_timeout_is_total_even_when_bytes_keep_arriving(self):
        self.model.timeout = .25
        self.reply = [b": ping\n\n", .08] * 8 + [event(dict(content="late"), "stop"), DONE]
        with self.assertRaises(ModelTimeout):
            self.model.generate(MESSAGES)
        self.assertFalse(self.previews)

    def test_cancel_from_callback_discards_buffered_events(self):
        self.model.cancel = threading.Event()

        def cancel(value):
            self.previews.append(value)
            self.model.cancel.set()

        self.model.on_text = cancel
        self.reply = [event(dict(content="first")) + event(dict(content="late"), "stop")
                      + event({}, choices=[], usage=USAGE) + DONE]
        with self.assertRaisesRegex(RuntimeError, "取消"):
            self.model.generate(MESSAGES)
        self.assertEqual(self.previews, ["first"])
        self.assertFalse(self.usage)

    def test_concurrent_members_have_independent_previews_usage_and_cancellation(self):
        waiting = threading.Event()
        first = self.model
        first.cancel = threading.Event()
        second = self.load()
        other_text, other_usage = [], []
        second.on_text, second.on_usage = other_text.append, other_usage.append

        def preview(value):
            self.previews.append(value)
            waiting.set()

        def answer(body):
            if body["messages"][-1]["content"] == "A":
                return [event(dict(content="甲")), self.release, event({}, "stop"), DONE]
            return [event(dict(content="乙"), "stop"), event({}, choices=[], usage=USAGE), DONE]

        first.on_text = preview
        self.reply = answer
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(first.generate, [dict(role="user", content="A")])
            try:
                self.assertTrue(waiting.wait(2))
                self.assertEqual(second.generate([dict(role="user", content="B")]), "乙")
                first.cancel.set()
                with self.assertRaisesRegex(RuntimeError, "取消"):
                    pending.result(timeout=2)
            finally:
                self.release.set()
        self.assertEqual((self.previews, self.usage, first.calls), (["甲"], [], 1))
        self.assertEqual((other_text, other_usage, second.calls), (["乙"], [RECEIPT], 1))

    def test_two_call_ids_cannot_be_spliced_into_one_action(self):
        def part(key, args, name=""):
            f = dict(arguments=args, name=name)
            return event(dict(tool_calls=[dict(index=0, id=key, function=f)]))
        self.reply = [part("A", '{"text":"', "speak"), part("B", '另一条","done":true}'),
                      event({}, "tool_calls"), DONE]
        self.assertIsNone(self.model(MESSAGES, [SPEAK]))
        self.assertFalse(self.previews)


class Boundaries(LoopbackCase):
    def test_unframed_invalid_json_cannot_distinguish_eof_from_a_broken_response(self):
        from openai_model import ChatError, ResponseInterrupted
        model = self.load()
        self.reply = b'{"choices":['
        self.omit_length = True
        with self.assertRaises(ResponseInterrupted):
            model.generate(MESSAGES)
        self.reply = response("正常的关闭定界响应")
        self.assertEqual(model.generate(MESSAGES), "正常的关闭定界响应")
        self.omit_length = False
        self.reply = b'{"choices":['
        with self.assertRaises(ChatError) as caught:
            model.generate(MESSAGES)
        self.assertNotIsInstance(caught.exception, ResponseInterrupted)
        self.assertEqual(len(self.requests), 3)

    def test_verify_after_connect_precedes_count_and_post_and_does_not_leak(self):
        from openai_model import checked_call
        import http.client
        model = self.load()
        ready, resume = threading.Event(), threading.Event()
        connect = http.client.HTTPConnection.connect
        checks = []

        def hold(conn):
            connect(conn)
            ready.set()
            if not resume.wait(4):
                raise TimeoutError

        def verify():
            checks.append(threading.get_ident())
            if resume.is_set():
                raise RuntimeError("已撤回")

        with ThreadPoolExecutor(max_workers=1) as client:
            with patch.object(http.client.HTTPConnection, "connect", hold):
                pending = client.submit(checked_call, model, MESSAGES, [], verify)
                try:
                    self.assertTrue(ready.wait(3))
                    self.assertEqual(len(checks), 1)
                    self.assertEqual(model.calls, 0)
                finally:
                    resume.set()
                with self.assertRaisesRegex(RuntimeError, "已撤回"):
                    pending.result(5)
            self.assertEqual((len(checks),len(set(checks)),model.calls,len(self.requests)), (2,1,0,0))
            self.assertEqual(client.submit(model.generate, MESSAGES).result(5), "中文回复")
        self.assertEqual((len(checks),model.calls,len(self.requests)), (2,1,1))

    def test_only_lost_responses_are_marked_uncertain(self):
        import openai_model
        model = self.load()
        self.reply = None  # This loopback server has read the entire POST.
        self.release.set()
        with self.assertRaises(openai_model.ResponseInterrupted):
            model.generate(MESSAGES)
        self.assertEqual(len(self.requests), 1)
        self.reply = response("拒绝")
        self.code = 429
        with self.assertRaises(openai_model.ChatError) as error:
            model.generate(MESSAGES)
        self.assertNotIsInstance(error.exception, openai_model.ResponseInterrupted)
        with patch("http.client.HTTPConnection.connect", side_effect=ConnectionRefusedError):
            with self.assertRaises(openai_model.ChatError) as error:
                model.generate(MESSAGES)
        self.assertNotIsInstance(error.exception, openai_model.ResponseInterrupted)
        self.assertEqual(len(self.requests), 2)

    def test_incomplete_http_body_is_not_a_completed_action(self):
        from openai_model import ResponseInterrupted
        self.extra_length = 64
        self.reply = response(calls=[function("speak", dict(text="截断", done=False))])
        with self.assertRaises(ResponseInterrupted):
            self.load()(MESSAGES, [SPEAK])

    def test_sse_dropped_before_completion_preserves_uncertainty(self):
        from openai_model import ResponseInterrupted
        model = self.load()
        model.on_text = lambda _: None
        for reply in ([tool_event('{"text":"早"}', "speak")], [tool_event('{"text":"早"}', "speak"), DONE]):
            self.reply = reply
            with self.assertRaises(ResponseInterrupted):
                model(MESSAGES, [SPEAK])
        self.assertEqual(len(self.requests), 2)

    def test_no_credential_or_redirect_leak_and_no_retries(self):
        model = self.load()
        for attempts, code in enumerate((302, 400, 401, 403, 404, 422, 429, 500), 1):
            self.reply = dict(error={"message": self.secret + " 请求 私密诊断"})
            self.code = code
            with self.assertRaisesRegex(RuntimeError, str(code)) as caught:
                model.generate(MESSAGES)
            self.assertEqual(len(self.requests), attempts)
            for private in (self.secret, "私密诊断", self.url, "AGENTBOARD_MOCK_KEY"):
                self.assertNotIn(private, str(caught.exception))
        self.assertTrue(all(self.authorized))

    def test_http_debug_logging_cannot_record_credentials_or_body(self):
        out = StringIO()
        with patch("http.client.HTTPConnection.debuglevel", 1), redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(self.load().generate(MESSAGES), "中文回复")
        self.assertEqual(out.getvalue(), "")

    def test_untrusted_output_never_echoes_or_switches_the_model(self):
        model = self.load()
        for bad in (dict(response("私有"), model="fallback"), response("私有", reason="length"),
                    dict(error={"message": self.secret}), dict(choices=[{}, {}]), [b"unexpected"],
                    dict(choices=[dict(message=dict(content=[{"text": "私有"}]))]),
                    response(refusal="私有"), b'{"choices":[],"choices":[{}]}',
                    b'{"choices":' + b"["*3000, b"x" * 4_000_001):
            self.reply = bad
            with self.assertRaises(RuntimeError) as caught:
                model.generate(MESSAGES)
            self.assertNotIn("私有", str(caught.exception))
            self.assertNotIn(self.secret, str(caught.exception))
        self.assertTrue(all(body["model"] == PROFILE["model"] for _, body in self.requests))
        self.assertEqual(len(self.requests), 10)

    def test_secret_configuration_fails_closed_before_any_connection(self):
        for changes in (dict(enabled=False), dict(provider="unknown"), dict(model="bad id"),
                        dict(timeout=True), dict(timeout=0), dict(model=None), dict(connection="missing"),
                        dict(api_key=self.secret), dict(base_url=self.url), dict(headers={})):
            with self.assertRaises(ValueError) as caught:
                self.load(**changes)
            self.assertNotIn(self.secret, str(caught.exception))
        for changes in (dict(stream=1), dict(stream_usage=None), dict(structured_mode="maybe"),
                        dict(tool_mode="automatic"), dict(api_key=self.secret),
                        dict(api_key_env="bad-name"), dict(headers={}), dict(provider="unavailable")):
            self.configure(**changes)
            with self.assertRaises(ValueError) as caught:
                self.load()
            self.assertNotIn(self.secret, str(caught.exception))
        self.configure()
        model = self.load()
        for value in ("", "line\r\nInjection", " ", "非法"):
            with patch.dict(os.environ, AGENTBOARD_MOCK_KEY=value):
                with self.assertRaisesRegex(ValueError, "环境变量"):
                    model.generate(MESSAGES)
        self.path.write_text('{"local":{},"local":' + encode(self.connection) + "}", encoding="utf8")
        with self.assertRaises(ValueError):
            self.load()
        self.path.unlink()
        with self.assertRaises(ValueError) as caught:
            self.load()
        self.assertNotIn(str(self.path), str(caught.exception))
        self.assertFalse(self.requests)

    def test_endpoint_restrictions_and_anonymous_loopback(self):
        for url in ("", "file:///local", "http://example.test/v1", "http://127.0.0.1.example.test",
                    "http://127.0.0.1:65536", "https://host:0", "https://user:pass@example.test",
                    self.url + "?" + self.secret, self.url + "#token", self.url + "/..",
                    self.url + "/v1/chat/completions", self.url + "/v1\\evil", self.url + "\r\n"):
            self.configure(base_url=url)
            with self.assertRaises(ValueError) as caught:
                self.load()
            self.assertNotIn(self.secret, str(caught.exception))
        self.configure(base_url="https://example.test/v1", api_key_env=None)
        with self.assertRaisesRegex(ValueError, "环境变量"):
            self.load()
        self.configure(api_key_env=None)
        self.assertEqual(self.load().generate(MESSAGES), "中文回复")
        self.assertEqual(self.authorized, [False])

    def test_declared_missing_capabilities_do_not_trigger_a_request(self):
        self.configure(tool_mode="off", structured_mode="off")
        model = self.load()
        with self.assertRaisesRegex(RuntimeError, "工具"):
            model(MESSAGES, [SPEAK])
        with self.assertRaisesRegex(RuntimeError, "结构化"):
            model.structured("请求", SPEAK["parameters"], "规则")
        self.assertFalse(self.requests)
        self.assertEqual(model.calls, 0)

    def test_cancellation_during_connect_cannot_send_a_late_request(self):
        model = self.load()
        model.cancel = threading.Event()
        stopped = threading.Event()

        def slow_connect(conn):
            model.cancel.set()
            self.release.wait(5)
            stopped.set()

        with patch("http.client.HTTPConnection.connect", slow_connect), \
                patch("http.client.HTTPConnection.request") as request:
            started = time.monotonic()
            with self.assertRaisesRegex(RuntimeError, "取消"):
                model.generate(MESSAGES)
            self.assertLess(time.monotonic() - started, 1.5)
            self.release.set()
            self.assertTrue(stopped.wait(1))
            request.assert_not_called()
        self.assertEqual(model.calls, 0)
