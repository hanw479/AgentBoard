"""Per-scene adapter checks. Static unless explicitly probed. No Board or real session data."""
import argparse
from pathlib import Path
import threading
from types import SimpleNamespace

from board import encode, read_profiles
from extensions import local
from game_rules import play_tool
from live import model_for
from model_protocol import matches, parse_json
from openai_model import ChatError, ConnectionConfigError
from runtime import tool_schemas
from streaming import ModelTimeout

SCENES = ("text", "private", "group", "game", "structured", "stream", "usage", "cancel", "timeout")
_RULES = "这是接口自检。只按输入返回指定的测试值，不要额外说明。"
_TEXT = [dict(role="system", content=_RULES), dict(role="user", content="仅返回 OK")]
_STRING = {"type": "string"}
_MISSING = {
    "text": "适配器没有独立的 generate 文本入口，可分别检查工具和结构化场景。",
    "structured": "此连接关闭了 structured_mode，不能用于结构化请求。",
    "stream": "此连接未开启流式预览，请核对 stream。",
    "usage": "此接口没有可核对的数值回执。",
}
_NOT_OBSERVED = {
    "stream": "未收到符合要求的公开正文预览。",
    "usage": "未收到有效的数值用量回执，不能据此推定用量为零。",
    "cancel": "未能在发出请求前确认取消。",
}


def _capabilities(model, provider):
    if provider == "openai":
        modes = dict(text=True, tools=model.tool_mode, structured=model.structured_mode,
                     game=True, stream=model.stream, usage=True)
    elif local:
        modes = local.capabilities(model, provider)
    else:
        raise ValueError("未安装适配器")
    call = {"native": "原生函数调用", "json": "JSON 转换", "off": None}[modes["tools"]]
    return {
        "text": "独立文本接口" if modes["text"] else None,
        "private": call, "group": call, "game": call if modes["game"] else None,
        "structured": {"json_schema": "严格 JSON Schema", "json_object": "JSON 对象及本地校验",
                       "prompt": "提示约束 JSON，由调用方校验", "off": None}[modes["structured"]],
        "stream": "公开正文预览" if modes["stream"] else None,
        "usage": "接收服务端报告的数值，是否实际提供需探测" if modes["usage"] else None,
        "cancel": "支持请求前取消", "timeout": f"单次上限 {model.timeout} 秒，未主动制造超时",
    }


def _schema(fields, optional=()):
    return dict(type="object", properties=fields, required=[k for k in fields if k not in optional],
                additionalProperties=False)


def _example(scene):
    """These are synthetic callers. No tool is executed and no game/room is created."""
    if scene == "private":
        tools = [t for t in tool_schemas(SimpleNamespace(task_tools=()))
                 if t["name"] in ("recall", "finish")]
        return tools, dict(name="finish", arguments=dict(answer="OK", progress="OK", next_step="OK"))
    if scene == "game":
        tool = play_tool(dict(op="talk", options={"test": "测试"}))
        args = dict(text="OK", choice="test", second="", reads=[], note="")
    else:
        fields = dict(text=_STRING, done=dict(type="boolean"), tag=_STRING)
        tool = dict(name="speak", parameters=_schema(fields, optional=("tag",)))
        args = dict(text="OK", done=False, tag="test")
    return [tool], dict(name=tool["name"], arguments=args)


def _probe(model, scene):
    previews, receipts = [], []
    model.on_text = previews.append if scene == "stream" else None
    model.on_usage = receipts.append if scene == "usage" else None
    model.cancel = threading.Event()
    if scene == "cancel":
        model.cancel.set()
        try:
            if hasattr(model, "generate"):
                model.generate(_TEXT)
            else:
                model.structured("OK", _schema(dict(text=_STRING)), _RULES)
        except RuntimeError as exc:
            return "取消" in str(exc)
        return False
    if scene == "structured":
        result = model.structured('{"text":"OK"}', _schema(dict(text=_STRING)), _RULES)
        return parse_json(result) == {"text": "OK"}
    if (scene == "text" or (scene == "usage" and hasattr(model, "generate"))
            or (scene == "stream" and getattr(model, "tool_mode", None) == "off")):
        result = model.generate(_TEXT)
        ok = result.strip() == "OK"
    else:
        tools, expected = _example(scene)
        messages = [dict(role="system", content=_RULES + "只提交输入指定的一次函数调用。"),
                    dict(role="user", content=encode(expected))]
        result = model(messages, tools)
        schema = next(t["parameters"] for t in tools if t["name"] == expected["name"])
        ok = result == expected and matches(result["arguments"], schema)
    if scene == "stream":
        return ok and bool(previews) and previews[-1] == "OK" and all(p in ("O", "OK") for p in previews)
    if scene == "usage":
        return ok and any(type(r.get(k)) is int and 0 <= r[k] < 2**53 for r in receipts
                          if isinstance(r, dict) for k in ("input_tokens", "output_tokens", "total_tokens"))
    return ok


def check_profile(profile, scene="all", *, probe=False, agent="test"):
    """Report only fixed diagnostics, never profile text, addresses or provider responses."""
    if scene not in (*SCENES, "all") or type(probe) is not bool:
        raise ValueError("请指定有效场景和布尔探测开关。")
    selected = SCENES if scene == "all" else (scene,)
    try:
        if not isinstance(profile, dict) or not profile.get("model"):
            raise ValueError
        model = model_for(SimpleNamespace(team={agent: profile}, me=agent))
        if type(model.timeout) not in (float, int) or not 0 < model.timeout <= 600:
            raise ValueError
        provider = profile["provider"]
        modes = _capabilities(model, provider)
    except (KeyError, OSError, RuntimeError, ValueError, TypeError) as exc:
        detail = (str(exc) if isinstance(exc, ConnectionConfigError)
                  else "无法加载成员，请检查启用状态、接口、模型和超时设置。")
        return dict(ok=False, checks={s: dict(status="failed", detail=detail) for s in selected})

    checks = {}
    for item in selected:
        detail = modes[item]
        if detail is None:
            status = "unavailable"
            detail = ("此成员未开放桌游。" if provider != "openai" and item == "game"
                      else _MISSING.get(item, "此连接关闭了工具。请明确选择 native 或 json 决策模式。"))
        elif not probe or item == "timeout":
            status = "configured"
        else:
            try:
                if _probe(model, item):
                    status = "passed"
                    if item == "usage":
                        detail = "已收到服务端数值回执。"
                else:
                    status = "failed"
                    detail = _NOT_OBSERVED.get(item, "未收到符合该场景要求的响应。")
            except ModelTimeout:
                status, detail = "failed", "探测超时。"
            except (ChatError, ConnectionConfigError) as exc:
                status, detail = "failed", str(exc)
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
                status, detail = "failed", "探测失败，请核对连接、权限和所选能力。"
        checks[item] = dict(status=status, detail=detail)
    return dict(ok=all(c["status"] in ("configured", "passed") for c in checks.values()), checks=checks)


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查模型能力，默认只读配置，不发模型请求。", allow_abbrev=False)
    parser.add_argument("--profiles", required=True, type=Path, help="指定待检查的成员档案")
    parser.add_argument("--agent", required=True, help="成员 ID")
    parser.add_argument("--scene", choices=("all", *SCENES), default="all")
    parser.add_argument("--probe", action="store_true", help="向指定服务发送合成请求，可能消耗额度")
    args = parser.parse_args(argv)
    try:
        profile = read_profiles(args.profiles)[args.agent]
    except (OSError, ValueError, KeyError, TypeError):
        print(encode(dict(ok=False, error="无法读取指定成员档案。")))
        return 1
    report = check_profile(profile, args.scene, probe=args.probe, agent=args.agent)
    print(encode(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
