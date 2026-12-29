"""Owner-only, one-round prediction game. The workspace owns transactions and I/O."""
from copy import deepcopy
from hashlib import sha256
from itertools import combinations
import json
import re

from ab6_contract import Fault, WRITES, fail, ok, validated


# Append new questions without reordering options in a published version.
_BANK = (
    ("q1", "雨刚停，离下一班车还有二十分钟。你会去做什么？",
     ("沿街找找倒映在水里的招牌", "买一份刚出炉的点心", "在站台听完一期短播客")),
    ("q2", "冰箱里只剩一碗米饭，大家提议一起加个夜宵。你想把它变成什么？",
     ("焦脆的小锅巴", "热乎的蔬菜粥", "一盘迷你饭团", "加蛋炒成的金黄炒饭")),
    ("q3", "周末市集开张前，摊位上多了一块空白小黑板。你会用它做什么？",
     ("画出今天的招牌作品", "请路人接力画一条街", "写下邻近摊位的寻宝路线")),
    ("q4", "团队要把一条复杂的操作流程教给第一次来的伙伴。你想先准备哪样东西？",
     ("一张带箭头的图", "可以随手试错的小样", "三分钟现场演示", "一份常见问题清单")),
    ("q5", "一场合作解谜只剩最后五分钟，桌上还留着三条没用过的线索。你想怎么试？",
     ("把线索按发现顺序排开", "回到入口看看遗漏的细节", "请大家各说一个最离谱的猜想")),
    ("q6", "你在建造游戏里发现一座空岛，第一项工程会是什么？",
     ("连接两岸的吊桥", "山顶的观星台", "会自动浇水的菜园", "藏在瀑布后的屋子")),
    ("q7", "社区图书馆准备办一次盲选借书活动。你希望书袋上印哪条提示？",
     ("书里出现过的一种气味", "故事发生的季节", "适合读它的地点")),
    ("q8", "拿到一台只能拍十二张照片的相机，你想拍一组什么主题？",
     ("每天同一扇窗外的天空", "街角不同字体的店名", "朋友们正在忙碌的手", "藏在城市里的小动物")),
    ("q9", "公园里空出一段步道给大家办一日活动，你最想参加哪一场？",
     ("交换一株小植物", "用落叶拼出地图", "跟着向导辨认鸟鸣")),
    ("q10", "朋友们打算自制一款桌面小游戏，今晚只试一个新规则。你会投哪一票？",
     ("每回合交换一件道具", "最后一名可以改变路线", "所有人共用一张藏宝图")),
)
_TERMINAL = ("revealed", "cancelled")
_RETRYABLE = ("timeout", "invalid", "unavailable")
_FIELDS = {
    "catalog": set(), "start": {"members", "question_id", "version"},
    "poll": {"round_id"}, "lock": {"round_id", "predictions"},
    "retry": {"round_id", "member"}, "cancel": {"round_id"},
    "next": {"round_id", "question_id", "version"},
}


def _questions():
    return {key: dict(id=key, version="v1", text=text,
                      options=[dict(id=k, text=v) for k, v in zip("xyzw", choices)])
            for key, text, choices in _BANK}


def _require(condition, code="invalid"):
    if not condition:
        raise Fault(code)


def _text(value, low=1, high=None):
    return (isinstance(value, str) and len(value) >= low and (high is None or len(value) <= high)
            and "\0" not in value and not re.search(r"[\ud800-\udfff]", value))


def _member(value):
    return _text(value) and value.strip() == value and value != "我"


def _round_id(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value)


def _port(method, *args):
    """Translate adapter diagnostics at the boundary, not errors in the game logic."""
    try:
        return method(*args)
    except Fault:
        raise
    except Exception:
        raise Fault("unavailable") from None


def _directory(ctx):
    rows = _port(ctx.directory)
    _require(isinstance(rows, list), "unavailable")
    directory = {}
    seen = set()
    for row in rows:
        _require(isinstance(row, dict) and row.keys() == {"id", "name", "avatar", "enabled", "eligible"}
                 and _member(row["id"]) and row["id"] not in seen and _text(row["name"], 1, 300)
                 and _text(row["avatar"], 0, 128) and type(row["eligible"]) is bool
                 and row["enabled"] is True, "unavailable")
        seen.add(row["id"])
        if row["eligible"]:
            directory[row["id"]] = row.copy()
    return directory


def _current(state, directory, questions):
    return (bool(state) and state["question"] == questions.get(state["question"]["id"])
            and state["roster"] == [directory.get(m) for m in state["members"]])


def _usage(ctx, rid):
    usage = _port(ctx.usage, rid)
    _require(isinstance(usage, dict) and usage.keys() == {"calls", "total_tokens"}, "unavailable")
    for key, n in usage.items():
        if key == "total_tokens" and n is None:
            continue
        _require(type(n) is int and 0 <= n < 2**53, "unavailable")
    return usage.copy()


def _view(ctx, state):
    # Positive projection only. Never hand the host's private round to the serializer.
    data = {key: deepcopy(state[key]) for key in ("round_id", "rev", "question", "members",
                                                  "status", "progress")}
    data["result"] = deepcopy(state["result"]) if state["status"] == "revealed" else None
    data["usage"] = _usage(ctx, state["round_id"])
    return ok(data)


def _start(ctx, state, members, question, directory):
    _require(all(m in directory for m in members), "forbidden")
    rid = _port(ctx.new_id)
    _require(_round_id(rid) and rid != state.get("round_id"), "unavailable")
    if state and state["status"] not in _TERMINAL:
        _port(ctx.cancel, state["round_id"])  # An obsolete round is being replaced.
    state.clear()
    state.update(round_id=rid, rev=1, question=question, members=members.copy(),
                 roster=[directory[m] for m in members], status="predicting",
                 progress=[dict(member=m, status="waiting", attempt=0, error=None) for m in members],
                 requests={})


def _choices(question):
    return [option["id"] for option in question["options"]]


def _predictions(rows, state):
    _require(isinstance(rows, list) and len(rows) == len(state["members"]))
    choices = _choices(state["question"])
    predicted = {}
    for row in rows:
        _require(isinstance(row, dict) and row.keys() == {"member", "option_id"}
                 and row["member"] in state["members"] and row["member"] not in predicted
                 and row["option_id"] in choices)
        predicted[row["member"]] = row["option_id"]
    return predicted


def _dispatch(ctx, state, seats):
    state["status"] = "running"
    state["rev"] += 1
    for seat in seats:
        seat.update(status="running", attempt=seat["attempt"] + 1, error=None)
        _port(ctx.dispatch, state["round_id"], seat["member"], seat["attempt"],
              deepcopy(state["question"]), state["members"].copy())


def _cancel(ctx, state):
    _port(ctx.cancel, state["round_id"])
    state.pop("predicted", None)
    state.pop("chosen", None)
    state["status"] = "cancelled"
    state["rev"] += 1
    for seat in state["progress"]:
        seat.update(status="cancelled", error="cancelled")


def _change(ctx, state, verb, payload, directory, questions):
    if verb == "next":
        _require(state["status"] in _TERMINAL, "not_ready")
        _require(payload["question_id"] != state["question"]["id"])
        _start(ctx, state, state["members"], questions[payload["question_id"]], directory)
        return
    _require(state["status"] not in _TERMINAL, "not_ready")
    if verb == "cancel":
        _cancel(ctx, state)
    elif verb == "lock":
        _require(state["status"] == "predicting", "not_ready")
        state["predicted"] = _predictions(payload["predictions"], state)
        state["chosen"] = {}
        _dispatch(ctx, state, state["progress"])
    elif verb == "retry":
        member = payload["member"]
        _require(_member(member) and member in state["members"])
        seat = state["progress"][state["members"].index(member)]
        _require(seat["status"] == "failed", "not_ready")
        _require(seat["attempt"] == 1 and seat["error"] in _RETRYABLE, "limit")
        _dispatch(ctx, state, [seat])


def _handle(ctx, request):
    _require(ctx.actor == "我", "forbidden")
    command = validated(request)
    action, payload = command["action"], command["payload"]
    verb = action.removeprefix("chemistry.")
    _require(verb in _FIELDS and payload.keys() == _FIELDS[verb])
    state, questions = ctx.chemistry, _questions()
    if "round_id" in payload:
        _require(_round_id(payload["round_id"]))
    if "question_id" in payload:
        key = payload["question_id"]
        _require(isinstance(key, str) and key in questions and payload["version"] == "v1")
    if verb == "start":
        members = payload["members"]
        _require(isinstance(members, list) and 2 <= len(members) <= 6
                 and all(map(_member, members)) and len(set(members)) == len(members))

    directory = _directory(ctx)
    current = _current(state, directory, questions)
    if verb == "catalog":
        return ok(dict(members=list(directory.values()), questions=list(questions.values()),
                       active=state["round_id"] if current else None))
    if action in WRITES:
        # F additionally owns cross-domain receipts, including after next or a restart.
        request_id = command["request_id"]
        try:
            encoded = json.dumps(command, sort_keys=True, allow_nan=False).encode()
        except (ValueError, TypeError, RecursionError):
            raise Fault("invalid") from None
        digest = sha256(encoded).hexdigest()
        previous = state.get("requests", {}).get(request_id)
        if previous is not None:
            _require(current, "stale")
            _require(previous == digest, "conflict")
            return _view(ctx, state)

    if verb == "start":
        _require(not current or state["status"] in _TERMINAL, "busy")
        _start(ctx, state, members, questions[key], directory)
    else:
        _require(current and state["round_id"] == payload["round_id"], "stale")
        if verb == "poll":
            return _view(ctx, state)
        _require(command["expected_rev"] == state["rev"], "conflict")
        _change(ctx, state, verb, payload, directory, questions)
    state["requests"][request_id] = digest
    return _view(ctx, state)


def handle(ctx, request):
    """The host discards its transaction copy and pending jobs on any failure."""
    try:
        return _handle(ctx, request)
    except Fault as exc:
        return fail(exc.code)


def _reveal(state):
    members = state["members"]
    predicted, chosen = state.pop("predicted"), state.pop("chosen")
    state["result"] = dict(
        answers=[dict(member=m, option_id=chosen[m]) for m in members],
        predictions=[dict(member=m, option_id=predicted[m]) for m in members],
        hits=sum(chosen[m] == predicted[m] for m in members), total=len(members),
        pairs=[dict(first=a, second=b, same=chosen[a] == chosen[b])
               for a, b in combinations(members, 2)])
    state["status"] = "revealed"


def complete(ctx, round_id, member, attempt, option_id, error):
    """Called only by the host within a fresh transaction, never by the browser."""
    state = ctx.chemistry
    if (ctx.actor != "我" or not state or state["round_id"] != round_id
            or state["status"] != "running" or member not in state["members"]
            or type(attempt) is not int or attempt not in (1, 2)):
        return
    seat = state["progress"][state["members"].index(member)]
    if seat["status"] != "running" or seat["attempt"] != attempt:
        return
    if error == "stale" or not _current(state, _directory(ctx), _questions()):
        _port(ctx.cancel, round_id)
        state.clear()
        return
    if error == "cancelled":
        _cancel(ctx, state)
        return
    if error is None and option_id in _choices(state["question"]):
        state["chosen"][member] = option_id
        seat.update(status="done", error=None)
    else:
        if option_id is not None or error not in (*_RETRYABLE, "limit"):
            error = "invalid"
        seat.update(status="failed", error=error)
    state["rev"] += 1
    if all(s["status"] == "done" for s in state["progress"]):
        _reveal(state)
    elif not any(s["status"] == "running" for s in state["progress"]):
        state["status"] = "failed"
