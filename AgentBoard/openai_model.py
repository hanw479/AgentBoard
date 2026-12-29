"""One stateless Chat Completions request per decision. No SDK, retries or redirects."""
from contextlib import contextmanager
from contextvars import ContextVar
import http.client
import io
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

from board import encode
from model_protocol import matches, parse_json, restore_optional, strict_schema
from streaming import ModelTimeout, _usage, visible

_CONFIG = "AGENTBOARD_OPENAI_CONFIG"
_LIMIT = 4_000_000
_CANCEL = "本次生成已取消"
_HINTS = {400: "请检查模型和所选工具、结构化输出或流式选项",
          401: "请检查密钥环境变量", 403: "请检查接口权限", 404: "请检查 API 根地址和模型 ID",
          422: "请检查模型是否支持本次请求格式", 429: "请检查配额或稍后重试"}


_before_send = ContextVar("agentboard_before_send", default=None)


@contextmanager
def checked_dispatch(verify):
    """Check authority before either adapter protocol and again at HTTP handoff."""
    if verify is not None:
        verify()
    # Shared by synchronous adapters that use _connection. Keep the callback
    # local to this invocation, including when a worker handles another topic.
    token = _before_send.set(verify)
    try:
        yield
    finally:
        _before_send.reset(token)


def checked_call(model, messages, tools, verify):
    with checked_dispatch(verify):
        return model(messages, tools)


class ChatError(RuntimeError):
    """Safe, locally authored diagnostic. Do not include server text or request data."""


class ResponseInterrupted(ChatError):
    """The request may have been sent, but no complete reply arrived."""


class ConnectionConfigError(ValueError):
    """Safe configuration hint without any actual setting values."""


def _endpoint(base):
    try:
        if not isinstance(base, str) or not re.fullmatch(r"[!-~]{1,2048}", base) or any(
                c in base for c in "\\?#@"):
            raise ValueError
        url = urlsplit(base)
        path = url.path.rstrip("/")
        if (url.scheme not in ("http", "https") or not url.hostname or url.port == 0
                or url.netloc.endswith(":") or path.endswith("/chat/completions")
                or not re.fullmatch(r"[/A-Za-z0-9._~-]*", path)
                or any(p in (".", "..") for p in path.split("/"))):
            raise ValueError
    except ValueError:
        raise ConnectionConfigError("请配置有效的 API 根地址，不含凭据、查询参数或 /chat/completions。") from None
    local = url.hostname in ("127.0.0.1", "::1")
    if url.scheme == "http" and not local:
        raise ConnectionConfigError("仅回环 IP 可用 HTTP，远程接口必须使用 HTTPS。")
    return url, path + "/chat/completions", local


def _authorization(env):
    if env is None:
        return {}
    if not isinstance(env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,127}", env):
        raise ConnectionConfigError("密钥配置只接受环境变量名。")
    key = os.environ.get(env, "")
    if not re.fullmatch(r"[!-~]{1,8192}", key):
        raise ConnectionConfigError("密钥环境变量缺失或格式无效。")
    return {"Authorization": "Bearer " + key}


class _Channel(io.RawIOBase):
    """Keep HTTP buffers alive across short socket timeouts, including on Windows."""
    def __init__(self, sock, check):
        self.sock, self.check = sock, check
        sock.settimeout(.05)

    def readable(self):
        return True

    def makefile(self, mode):
        # HTTPResponse normally uses socket.makefile(), which can't resume a timed-out read.
        return io.BufferedReader(self)

    def readinto(self, buffer):
        while True:
            self.check()
            try:
                return self.sock.recv_into(buffer)
            except TimeoutError:
                continue

    def sendall(self, data):
        remaining = memoryview(data)
        while remaining:
            self.check()
            try:
                sent = self.sock.send(remaining)
            except TimeoutError:
                continue
            if not sent:
                raise ConnectionError
            remaining = remaining[sent:]

    def close(self):
        self.sock.close()
        super().close()


@contextmanager
def _connection(url, timeout, cancel, *, service="Chat Completions"):
    """Wait interruptibly even for DNS/TLS. Only the calling thread can send a request."""
    deadline = time.monotonic() + timeout

    def check():
        if cancel is not None and cancel.is_set():
            raise ChatError(_CANCEL) from None
        if time.monotonic() >= deadline:
            raise ModelTimeout(f"{service} 调用超过 {timeout} 秒") from None

    check()
    client = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = client(url.hostname, url.port, timeout=timeout)
    conn.set_debuglevel(0)
    ready, done = threading.Event(), threading.Event()
    timed_out = False

    def connect():
        nonlocal timed_out
        try:
            conn.connect()
        except TimeoutError:
            timed_out = True
            conn.close()
        except (OSError, http.client.HTTPException, ValueError):
            conn.close()
        finally:
            ready.set()
            if done.is_set():
                conn.close()  # DNS or TLS completed after cancellation.

    monitor = threading.Thread(target=connect, daemon=True)
    monitor.start()
    dispatched = False
    try:
        while not ready.wait(.05):
            check()
        check()
        if timed_out:
            raise TimeoutError
        if conn.sock is None:
            raise OSError
        verify = _before_send.get()
        if verify is not None:
            verify()
            check()
        conn.sock = _Channel(conn.sock, check)
        dispatched = True
        yield conn, check
    except TimeoutError:
        raise ModelTimeout(f"{service} 调用超过 {timeout} 秒") from None
    except (OSError, http.client.HTTPException):
        error = ResponseInterrupted if dispatched else ChatError
        raise error(f"{service} 连接失败或中断，请检查地址、证书和网络。") from None
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ChatError(f"{service} 响应格式异常。") from None
    finally:
        done.set()
        if ready.is_set():
            monitor.join()
            conn.close()
        check()


def _events(response):
    """Require complete SSE events and the terminal marker, even for parseable partial JSON."""
    remaining = _LIMIT
    lines = []
    while True:
        line = response.readline(remaining + 1)
        if not line:
            raise ResponseInterrupted("Chat Completions 流式响应提前中断。")
        remaining -= len(line)
        if remaining < 0:
            raise ChatError("Chat Completions 响应过大。")
        line = line.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            lines.append(line[5:].lstrip(b" "))
        elif not line and lines:
            data = b"\n".join(lines)
            lines.clear()
            if data.strip() == b"[DONE]":
                return
            yield parse_json(data)


def _messages(messages, instruction=""):
    if not isinstance(messages, (tuple, list)) or not messages:
        raise ValueError("需要文本消息。")
    result = []
    for index, item in enumerate(messages):
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            raise ValueError("需要文本消息。")
        role = item.get("role", "system" if index == 0 and len(messages) > 1 else "user")
        if role not in ("system", "developer", "user", "assistant"):
            raise ValueError("消息角色无效。")
        result.append({"role": role, "content": item["content"]})
    if instruction:
        if result[0]["role"] == "system":
            result[0]["content"] += "\n" + instruction
        else:
            result.insert(0, dict(role="system", content=instruction))
    return result


class _Reply:
    """Collect a single choice. Only the public response field can reach a preview."""
    def __init__(self, model, mode, tools):
        self.model, self.mode, self.tools = model, mode, tools
        self.group = len(tools) == 1 and "speak" in tools
        self.stream = (model.stream and callable(model.on_text)
                       and (mode == "text" or self.group or "finish" in tools))
        self.id = self.call_id = self.finish = self.last = None
        self.content = self.name = self.arguments = ""
        self.invalid = False

    def accept(self, packet):
        if not isinstance(packet, dict) or packet.get("error") is not None:
            raise ChatError("Chat Completions 接口返回错误。")
        if packet.get("model", self.model.model) != self.model.model:
            raise ChatError("返回模型与指定模型不一致，请核对模型 ID 和服务端路由。")
        if self.id is None:
            self.id = packet.get("id")
        elif self.id != packet.get("id", self.id):
            raise ChatError("流式响应编号不一致。")
        choices = packet["choices"]
        if not isinstance(choices, list):
            raise ValueError
        _usage(self.model, packet.get("usage"))
        if self.stream and not choices and isinstance(packet.get("usage"), dict):
            return
        if len(choices) != 1 or self.finish is not None:
            raise ValueError
        choice = choices[0]
        if not isinstance(choice, dict) or choice.get("index", 0) != 0:
            raise ValueError
        part = choice["delta" if self.stream else "message"]
        if not isinstance(part, dict) or part.get("role") not in (None, "assistant"):
            raise ValueError
        self.finish = choice.get("finish_reason")
        if part.get("refusal") or self.finish not in (None, "stop", "tool_calls"):
            raise ChatError("模型拒绝回答或输出未完成，请检查生成限制。")
        if part.get("function_call"):
            raise ChatError("接口返回旧式 function_call，请使用 tools 或 JSON 转换。")
        calls = part.get("tool_calls")
        if self.mode == "native":
            if calls:
                self._append_call(calls)
        elif calls or self.finish == "tool_calls":
            raise ChatError("本次要求文本，但接口返回了工具调用。")
        elif part.get("content") is not None:
            self.content += part["content"]
        if self.stream and not self.invalid:
            self._preview()

    def _append_call(self, calls):
        if not isinstance(calls, list) or len(calls) != 1:
            self.invalid = True
            return
        call = calls[0]
        if (not isinstance(call, dict) or call.get("index", 0) != 0
                or call.get("type") not in (None, "function") or not isinstance(call.get("function"), dict)):
            self.invalid = True
            return
        if call.get("id"):
            if self.call_id is not None and self.call_id != call["id"]:
                self.invalid = True
                return
            self.call_id = call["id"]
        function = call["function"]
        for key in ("name", "arguments"):
            if function.get(key) is not None and not isinstance(function[key], str):
                self.invalid = True
                return
        self.name += function.get("name") or ""
        self.arguments += function.get("arguments") or ""

    def _preview(self):
        if self.mode == "text":
            value = self.content
        else:
            raw = self.content
            if self.mode == "native":
                if self.name != ("speak" if self.group else "finish"):
                    return
                raw = '{"name":"' + self.name + '","arguments":' + self.arguments
            value = visible(raw, self.group)
        if value and value != self.last:
            self.last = value
            self.model.on_text(value)

    def result(self):
        if self.stream and not self.finish:
            raise ResponseInterrupted("Chat Completions 流式响应缺少完成标记。")
        if self.mode == "native":
            if self.invalid:
                return None
            if not self.name:
                raise ChatError("接口未返回原生工具调用，请检查工具支持或显式选择 JSON 转换。")
            return self._call(self.name, self.arguments)
        if not self.content.strip():
            raise ChatError("接口未返回可用文本。")
        if self.mode == "text":
            return self.content
        raw = re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", self.content.strip(), flags=re.I)
        if self.mode == "structured":
            return raw
        return self._call(None, raw)

    def _call(self, name, raw):
        try:
            args = parse_json(raw)
            if name is None and isinstance(args, dict):
                if set(args) == {"name", "arguments"}:
                    name, args = args["name"], args["arguments"]
                elif len(self.tools) == 1:
                    name = next(iter(self.tools))
            if (isinstance(name, str) and name in self.tools and isinstance(args, dict)
                    and matches(args, self.tools[name]["parameters"])):
                return dict(name=name, arguments=args)
        except (ValueError, RecursionError):
            pass
        return None  # Only the host may decide whether there is budget for another attempt.


class DecisionModel:
    """Shared AgentBoard text, function and structured-output contracts."""
    def generate(self, messages):
        return self._request(_messages(messages), "text")

    def __call__(self, messages, tools):
        if not isinstance(tools, (list, tuple)) or not all(isinstance(t, dict) for t in tools):
            raise ValueError("需要工具定义列表。")
        if not tools:
            return self.generate(messages)
        if self.tool_mode == "off":
            raise ChatError("此连接未启用原生工具或 JSON 转换。")
        specs = [{k: tool[k] for k in ("name", "description", "parameters") if k in tool}
                 for tool in tools]
        if (any(not isinstance(t.get("name"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", t["name"])
                or not isinstance(t.get("parameters"), dict)
                for t in specs) or len({t["name"] for t in specs}) != len(specs)):
            raise ValueError("工具定义不完整或名称重复。")
        if self.tool_mode == "native":
            functions = [dict(type="function", function=t) for t in specs]
            return self._request(_messages(messages), "native", specs, tools=functions,
                                 tool_choice="required", parallel_tool_calls=False)
        instruction = ('只输出一个 JSON 对象 {"name":"函数名","arguments":{}}。'
                       '每步仅选一个函数，由宿主执行。按本次定义填写参数，先写正文。'
                       '不要输出推理、说明或 Markdown。已成功的操作勿重复。\n可选函数\n' + encode(specs))
        return self._request(_messages(messages, instruction), "json", specs)

    def structured(self, prompt, schema, rules):
        mode = self.structured_mode
        if mode == "off":
            raise ChatError("此连接未启用结构化输出。")
        options = {}
        if mode == "json_schema":
            options["response_format"] = dict(type=mode, json_schema=dict(
                name="agentboard", strict=True, schema=strict_schema(schema)))
        else:
            rules += "\n只返回符合以下 JSON Schema 的 JSON 对象。\n" + encode(schema)
            if mode == "json_object":
                options["response_format"] = {"type": mode}
        messages = [dict(role="system", content=rules), dict(role="user", content=prompt)]
        raw = self._request(_messages(messages), "structured", **options)
        try:
            value = parse_json(raw)
            if mode == "json_schema":
                value = restore_optional(value, schema)
            if not matches(value, schema):
                raise ValueError
            return encode(value)
        except (ValueError, RecursionError):
            raise ValueError("模型返回的内容不符合指定结构。") from None


_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")


def _valid_timeout(timeout):
    return type(timeout) in (int, float) and 0 < timeout <= 600


def eligible(profile, *, scene="tools"):
    """Validate a member reference offline. Never open the machine's connection file here."""
    if (not isinstance(profile, dict) or profile.get("enabled", True) is not True
            or profile.get("_model_scope", scene) != scene
            or profile.get("provider") != "openai" or not isinstance(profile.get("model"), str)
            or not _MODEL_ID.fullmatch(profile["model"]) or not _valid_timeout(profile.get("timeout", 120))):
        return False
    try:
        connection_alias(profile)
    except ConnectionConfigError:
        return False
    return True


def connection_alias(profile):
    if any(k in profile for k in ("api_key", "api_key_env", "base_url", "headers", "token")):
        raise ConnectionConfigError("成员档案只能引用连接别名，请从档案移除接口地址和凭据。")
    alias = profile.get("connection")
    if not isinstance(alias, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", alias):
        raise ConnectionConfigError("请指定有效的 connection 连接别名。")
    return alias


def _connections():
    path = Path(os.environ[_CONFIG])
    connections = parse_json(path.read_text(encoding="utf-8-sig"))
    if not isinstance(connections, dict):
        raise ValueError
    return connections


def management_connections():
    """One local read per command. Only the validated names may be projected to the owner."""
    try:
        return {name: spec for name, spec in _connections().items()
                if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name)}
    except (KeyError, OSError, ValueError):
        return {}


class OpenAIModel(DecisionModel):
    @classmethod
    def from_profile(cls, profile, *, connections=None):
        alias = connection_alias(profile)
        try:
            config = (_connections() if connections is None else connections)[alias]
            if (not isinstance(config, dict) or "base_url" not in config or
                    set(config) - {"base_url", "api_key_env", "tool_mode", "structured_mode",
                                   "stream", "stream_usage"}):
                raise ValueError
        except (KeyError, TypeError, OSError, ValueError):
            raise ConnectionConfigError(f"请检查 {_CONFIG} 指定的本机连接文件、别名和允许的字段。") from None
        return cls(profile.get("model"), timeout=profile.get("timeout", 120), **config)

    def __init__(self, model, *, base_url, api_key_env=None, timeout=120, tool_mode="native",
                 structured_mode="json_schema", stream=True, stream_usage=True):
        if not isinstance(model, str) or not _MODEL_ID.fullmatch(model):
            raise ConnectionConfigError("请指定有效的模型 ID。")
        if not _valid_timeout(timeout):
            raise ConnectionConfigError("模型超时必须大于 0 且不超过 600 秒。")
        if (tool_mode not in ("native", "json", "off")
                or structured_mode not in ("json_schema", "json_object", "prompt", "off")
                or type(stream) is not bool or type(stream_usage) is not bool):
            raise ConnectionConfigError("请检查工具、结构化输出与流式选项。")
        self.url, self.path, local = _endpoint(base_url)
        if not local and api_key_env is None:
            raise ConnectionConfigError("远程接口必须指定密钥环境变量。")
        _authorization(api_key_env)
        self.api_key_env = api_key_env
        self.model, self.timeout = model, timeout
        self.tool_mode, self.structured_mode = tool_mode, structured_mode
        self.stream, self.stream_usage = stream, stream_usage
        self.calls = 0
        self.cancel = self.on_text = self.on_usage = None

    def _request(self, messages, mode, specs=(), **options):
        reply = _Reply(self, mode, {t["name"]: t for t in specs})
        if reply.stream:
            options["stream"] = True
            if self.stream_usage and callable(self.on_usage):
                options["stream_options"] = {"include_usage": True}
        body = encode(dict(model=self.model, messages=messages, **options)).encode()
        headers = {"Content-Type": "application/json", **_authorization(self.api_key_env)}
        with _connection(self.url, self.timeout, self.cancel) as (conn, check):
            self.calls += 1
            conn.request("POST", self.path, body, headers)
            # One response per connection. Keep ownership until all reads are finished,
            # even when the server sends Connection: close.
            with http.client.HTTPResponse(conn.sock, method="POST") as response:
                response.begin()
                if response.status != 200:
                    hint = _HINTS.get(response.status, "请检查服务状态与地址")
                    raise ChatError(f"Chat Completions 请求失败（{response.status}），{hint}。")
                if reply.stream:
                    if response.headers.get_content_type() != "text/event-stream":
                        raise ChatError("接口没有返回 SSE 流，请检查流式支持或关闭 stream。")
                    for packet in _events(response):
                        check()  # The socket buffer may contain several events after cancellation.
                        reply.accept(packet)
                else:
                    close_delimited = response.length is None and not response.chunked
                    raw = response.read(_LIMIT + 1)
                    check()
                    if len(raw) > _LIMIT:
                        raise ChatError("Chat Completions 响应过大。")
                    if response.length or not raw:
                        raise ResponseInterrupted("Chat Completions 响应提前中断。")
                    try:
                        packet = parse_json(raw)
                    except ValueError:
                        if close_delimited:
                            raise ResponseInterrupted("连接关闭时未收到完整的 JSON 响应。") from None
                        raise
                    reply.accept(packet)
        return reply.result()
