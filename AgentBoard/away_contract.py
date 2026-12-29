"""AB6-R2 wire values. Only the workspace can attest a source or grant."""
import json
import re

VERSION = 1
MAX_ID = 2**53 - 1
MAX_TIME = 253402214399
DAY = 86400
TICK = 60
MAX_DEFERS = 3
MAX_BATCH = 32
MAX_CHAIN = 3
GAMES = ("beacon", "millions", "wolf")
SIZES = {"beacon": (2, 3, 4, 5, 6), "millions": (3, 4, 5, 6, 7, 8), "wolf": (9, 10, 12)}
EMOJIS = ("neutral", "happy", "thinking", "proud", "surprised", "awkward", "speechless", "sad")
BASELINE = dict(energy=70, social_need=55, curiosity=60, boredom=30, competitive_drive=50, mood=0)
KINDS = ("confirmed", "parent", "organize", "invitee", "expire", "open")
FEEDBACK = ("confirmed", "post", "reply", "invited", "declined", "accepted", "silent",
            "failed", "uncertain", "opened", "won", "missed", "fulfilled", "cancelled")
PHASES = ("organizing", "inviting", "ready", "opened", "declined", "expired", "cancelled", "exhausted")
READS = ("away.status", "gathering.status")
CHANGES = ("away.configure", "away.enable", "away.pause", "away.resume", "away.disable",
           "away.cancel", "away.mute", "gathering.cancel", "gathering.confirm",
           "gathering.revoke", "gathering.resume")
CREATES = ("gathering.submit",)
MESSAGES = {
    "invalid": "请核对请求内容。",
    "forbidden": "当前授权不允许这项操作。",
    "stale": "来源或授权已失效，请重新核对。",
    "conflict": "内容已更新，请刷新后再试。",
    "duplicate": "请求编号已用于其他操作。",
    "busy": "当前房间或工作台正在使用中，请稍后再试。",
    "limit": "已达到本次上限。",
    "unavailable": "暂时无法执行，请稍后再试。",
    "cancelled": "本次操作已取消。",
    "timeout": "已超过本次期限。",
    "storage": "保存未完成，请先核对结果。",
    "not_ready": "还没有凑齐同意参加的成员。",
    "cooldown": "请给同伴一些时间，稍后再邀请。",
}


class Fault(ValueError):
    def __init__(self, code="invalid"):
        self.code = code if isinstance(code, str) and code in MESSAGES else "unavailable"
        super().__init__(MESSAGES[self.code])


def check(condition, code="invalid"):
    if not condition:
        raise Fault(code)


def ok(data):
    return {"ok": True, "data": data}


def fail(code):
    reason = Fault(code)
    return {"ok": False, "error": dict(code=reason.code, message=str(reason))}


def integer(value, low=1, high=MAX_ID):
    return type(value) is int and low <= value <= high


def text(value, limit):
    if type(value) is not str or not 1 <= len(value) <= limit or not value.strip() or "\0" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def member(value):
    return text(value, MAX_ID) and value == value.strip() and value != "我"


def unique(values, predicate, low=0, high=12):
    return (type(values) is list and low <= len(values) <= high and all(predicate(v) for v in values)
            and len(set(values)) == len(values))


def fields(value, required, optional=()):
    return type(value) is dict and set(required) <= value.keys() <= set(required) | set(optional)


def reference(value):
    return fields(value, ("memory_id", "rev")) and all(integer(v) for v in value.values())


def request_id(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9._-]{8,96}", value) is not None


def loads(raw):
    """Reject duplicate names at every level, including escaped aliases."""
    def obj(pairs):
        result = dict(pairs)
        check(len(result) == len(pairs))
        return result

    def invalid(_):
        raise Fault()

    check(type(raw) in (bytes, str))
    try:
        return json.loads(raw, object_pairs_hook=obj, parse_constant=invalid, parse_float=invalid)
    except (ValueError, RecursionError):
        raise Fault() from None


def settings():
    return dict(interval=TICK, day_limit=20, member_limit=8, post_limit=2, invite_limit=2,
                goal_limit=3, quiet_start=None, quiet_end=None, allow_goals=False)


def valid_settings(value):
    if not fields(value, settings()) or type(value["allow_goals"]) is not bool:
        return False
    a, b = value["quiet_start"], value["quiet_end"]
    return ((a is None and b is None or integer(a, 0, 1439) and integer(b, 0, 1439) and a != b)
            and integer(value["interval"], 60, 3600) and integer(value["day_limit"], 1, 20)
            and integer(value["member_limit"], 1, 8) and integer(value["post_limit"], 0, 2)
            and integer(value["invite_limit"], 0, 2) and integer(value["goal_limit"], 0, 3))


def valid_source(value):
    if not fields(value, ("kind", "channel", "thread", "message", "rev", "ref", "room", "goal")):
        return False
    if not integer(value["rev"]):
        return False
    kind, channel = value["kind"], value["channel"]
    if kind == "host_chat" and channel in ("private", "group"):
        return (integer(value["thread"]) and integer(value["message"])
                and all(value[k] is None for k in ("ref", "room", "goal")))
    if any(value[k] is not None for k in ("channel", "thread", "message")):
        return False
    if kind == "host_lobby":
        return value["rev"] == 1 and all(value[k] is None for k in ("ref", "room", "goal"))
    linked = reference(value["ref"]) and integer(value["room"])
    if kind == "agent_goal":
        return integer(value["goal"]) and (linked or value["ref"] is None and value["room"] is None)
    return kind == "ap1" and linked and value["goal"] is None


def valid_scope(data):
    """Shared invitation constraints. No implicit agreement or automatic privilege."""
    required = ("organizer", "pool", "games", "size", "host", "call_limit", "game_limit", "policy")
    if type(data) is not dict or not set(required) <= data.keys():
        return False
    pool, size, games = data["pool"], data["size"], data["games"]
    return (unique(pool, member, 1, 16) and member(data["organizer"]) and data["organizer"] in pool
            and unique(games, lambda g: g in GAMES, 1, 3)
            and type(data["host"]) is bool and integer(size, 2, 12)
            and size <= len(pool) + int(data["host"]) and all(size in SIZES[g] for g in games)
            and integer(data["call_limit"], 1, 20) and integer(data["game_limit"], 1, 500)
            and data["policy"] in ("confirm", "auto") and not (data["host"] and data["policy"] == "auto"))


def validate_intent(data):
    check(fields(data, ("id", "source", "request_id", "initiator", "organizer", "summary", "pool",
                        "games", "size", "host", "created", "expires", "call_limit", "game_limit",
                        "policy", "current")))
    check(integer(data["id"]) and valid_source(data["source"]) and request_id(data["request_id"]))
    check(valid_scope(data) and text(data["summary"], 120) and integer(data["current"], 0))
    check(integer(data["created"], 0, MAX_TIME) and integer(
        data["expires"], data["created"] + 60, min(MAX_TIME, data["created"] + DAY)))
    if data["source"]["kind"] in ("agent_goal", "ap1"):
        check(data["initiator"] == data["organizer"] and data["policy"] == "confirm"
              and data["host"] is False, "forbidden")
    else:
        check(data["initiator"] == "我", "forbidden")
    return data


def validated(request):
    check(type(request) is dict)
    action = request.get("action")
    check(action in READS + CHANGES + CREATES)
    keys = {"action", "payload"}
    if action not in READS:
        keys.add("request_id")
        check(request_id(request.get("request_id")))
    if action in CHANGES:
        keys.add("expected_rev")
        check(integer(request.get("expected_rev")))
    check(fields(request, keys) and type(request["payload"]) is dict)
    return request


def source(kind="host_lobby", **changes):
    value = dict(kind=kind, channel=None, thread=None, message=None, rev=1, ref=None, room=None, goal=None)
    value.update(changes)
    check(valid_source(value))
    return value


def sample_intent(now=1700000000):
    return dict(id=9, source=source("host_chat", channel="private", thread=7, message=19, rev=2),
                request_id="fixture-chat-019", initiator="我", organizer="A", summary="一起选个游戏吧",
                pool=["A", "B", "C"], games=["beacon"], size=2, host=False, created=now,
                expires=now+3600, call_limit=6, game_limit=40, policy="confirm", current=0)


def golden(now=1700000000):
    """Synthetic authorized evidence only. 'C' is deliberately absent from every AP1 input."""
    ref = dict(memory_id=41, rev=2)
    audience = ["A", "B"]
    fact = dict(room=17, round=3, game_type="beacon", body="第 3 轮灯塔点亮，整局共亮两座。")
    wake = dict(key="ap:5", root="ap:41:2", kind="confirmed", job=5, ref=ref, room=17,
                parent=None, intent=None, rev=1, actor=None, due=now, expires=now+DAY,
                defers=0, chain=0, valid=True)
    event = dict(key="confirm:41:2", kind="confirmed", at=now, expires=now+DAY,
                 ref=ref, room=17, intent=None, audience=audience, actor="B")
    context = dict(actor="B", slot="post", audience=audience, fact=fact, parent=None,
                   emojis=["happy"], games=["beacon"], offer=None, allowed=True)
    permit = dict(actions=["post", "invite"], games=["beacon"], emojis=["happy"], offer=None)
    candidate = dict(actor="B", values=dict(BASELINE, energy=80, social_need=80), goal="all_lit",
                     permit=permit, recent=0, stage="post", fact=fact, parent=None)
    origin = dict(ref=ref, room=17, members=audience, host=True, lit=2)
    receipt = dict(event, key="ap:5", kind="post", at=now+TICK, invited=True, state="done")
    return dict(wake=wake, event=event, context=context, candidate=candidate, origin=origin,
                arguments=dict(body="再试一次，把三座都点亮吧。", emoji="happy", invite=True,
                               invite_game="beacon"), receipt=receipt)
