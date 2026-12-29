"""AP1 post-game actions. Local workspace only. No worker, model or independent database.

S5 owns ws.lock, c and BEGIN IMMEDIATE around writes. Read in a snapshot. Roll back on
error. Call initialize(c) at workspace setup and validate(c) on the read-only backup
before initialization. Legacy backups may have neither table. IDs and revisions are
positive JSON-safe integers, now and expires_at are integer UTC seconds. Use a new
request_id for each mutation and expected_rev plus payload.id for each transition.
A successful replay locates the original receipt. Visibility and blockers are
rechecked live. A superseded request returns its id/rev/status with a stale
blocker and no content or buttons. ref.rev and the action revision are distinct.

All host ports use the same synchronous snapshot without model calls.
  ctx.is_host must be True. ctx.actor = "我" for owner-only management, or
    {"kind":"member","id": member_id} for the private S2 adapter. ctx.audience
    defaults to () and may contain only that member for an individual projection.
    ctx.method defaults to POST. No guest or campaign routes.
  ctx.directory() -> [{id,enabled,...}] with workbench IDs, never model names.
  ctx.resolve(ref, audience_tuple) -> {ref,room,round,game_type,body,witnesses} from
    a confirmed public game event. () means host-only lookup, never group permission.
    Missing/revised -> None or ValueError, denied -> PermissionError.
  ctx.can_interview(ref, host, members, question) -> bool. Check host permission
    and that the owner's optional first question is safe to share with this group.
  ctx.latest_topic(c) -> Discussion.latest(c) or None. Return id and status,
    plus roster, members and mode on a freshly inserted topic.
  ctx.open_topic(c, command) -> {"topic": id}. Re-read command.ref and use
    Discussion.change on this c. Only schedule after the outer commit.
  ctx.muted(member_id) -> bool from S2. Member proposals are limited to one per
    original room, including other rounds and different authors. A decline cools
    that member down for 24 hours (owner proposals only for that source room).
    TTL defaults to 24 hours, maximum 7 days. These are S3 policy defaults.
  ctx.original_table(ref) -> {host:bool, guests:count, options:{...}}. Supply
    public settings and empty human slots. A member suggesting another game
    keeps the same people and placeholders but none of the old game rules.
  ctx.game_rules(game_type) -> {sizes:[int], players:[member_id], options:{key:
    [allowed values]}} from the registry and current table admission policy.
  ctx.lobby() -> {current:int (0 if none), active:bool, online_guests:int} for
    the previous lobby under the host lock, before publishing the new room.
See handle, preflight and consume for wire fields and transaction examples.
"""
from contextlib import contextmanager
import hashlib
import json
import re
import sqlite3

from board import valid_member_id as _member
from db_writes import require_one


_MAX = 2**53 - 1
_DAY = 86400
_GAMES = ("wolf", "millions", "beacon")
_MODES = ("handoff", "free")
READS = frozenset(("invite.list", "invite.prefill", "interview.list"))
_NEW = ("interview.prepare", "invite.propose")
_STATUS = {
    "interview.prepare": "draft", "interview.defer": "deferred", "interview.start": "started",
    "invite.propose": "pending", "invite.defer": "deferred", "invite.decline": "declined",
    "invite.accept": "accepted", "invite.revoke": "revoked", "invite.consume": "consumed",
}
WRITES = frozenset(_STATUS) - {"invite.consume"}
_NEXT = {
    "interview.prepare": ("interview.start", "interview.defer"),
    "interview.defer": ("interview.start",),
    "invite.propose": ("invite.accept", "invite.defer", "invite.decline", "invite.revoke"),
    "invite.defer": ("invite.accept", "invite.decline", "invite.revoke"),
    "invite.accept": ("invite.prefill", "invite.revoke", "invite.consume"),
}
_MESSAGES = {
    "invalid": "请检查操作、成员名单和参数。",
    "forbidden": "当前身份或受众未获授权。",
    "invalid_source": "共同经历已变化、遗忘或无法核实，请重新选择。",
    "missing": "找不到这份草稿或邀约。",
    "stale": "版本或大厅已变化，请刷新后重试。",
    "duplicate": "请求编号已用于其他内容，或该操作已完成。",
    "limit": "这场对局已有一次成员邀约。",
    "too_few": "至少需要两位已启用且获准的群聊成员。",
    "choose_subset": "群聊最多六人，请先选择其中两至六位。",
    "topic_busy": "已有进行中或暂停的话题。草稿已保留，请结束原话题后再开聊。",
    "room_busy": "当前桌尚未结束，请稍后在大厅确认。",
    "guest_offline": "请在大厅重新选择在线朋友。",
    "size_changed": "当前人数不符合游戏要求，请核对席位。",
    "member_disabled": "有成员暂时无法参与，请检查名单或角色设置。",
    "rules_changed": "游戏规则或可用设置已变化，请重新选择。",
    "duplicate_card": "同一张成员卡只能占一个席位。",
    "selection_changed": "游戏、规则或席位与邀约不符，请核对配置。",
    "not_accepted": "请先由房主接受邀约，再到大厅确认。",
    "muted": "相关成员已静音。",
    "cooldown": "邀约被拒绝后需要等待冷却结束。",
    "expired": "这份邀约已到期。",
    "revoked": "这份邀约已撤销。",
    "declined": "这份邀约已被拒绝。",
    "busy": "工作区正忙，请稍后重试。",
    "unavailable": "宿主服务暂不可用，请稍后重试。",
    "transaction": "此操作需要宿主写事务。",
    "storage": "暂时无法核验或保存操作记录。",
}
RETRYABLE = frozenset(("busy", "unavailable", "topic_busy", "room_busy", "guest_offline",
                       "size_changed", "rules_changed", "member_disabled", "muted", "cooldown"))


class ActionError(ValueError):
    """Safe transaction failure. Let this escape the caller's write transaction."""

    def __init__(self, code):
        self.code = code
        super().__init__(_MESSAGES[code])


def _require(ok, code="invalid"):
    if not ok:
        raise ActionError(code)


def _error(code):
    return {"code": code, "message": _MESSAGES[code]}


@contextmanager
def _boundary():
    try:
        yield
    except ActionError:
        raise
    except sqlite3.Error as exc:
        busy = "locked" in str(exc).lower() or "busy" in str(exc).lower()
        raise ActionError("busy" if busy else "storage") from None
    except PermissionError:
        raise ActionError("forbidden") from None
    except Exception:
        # A host adapter may raise an exception containing private data.
        raise ActionError("unavailable") from None


def _integer(value, minimum=1):
    return type(value) is int and minimum <= value <= _MAX


def _text(value, limit=128):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value
            and value.isprintable())


def _members(values):
    return (isinstance(values, list) and 1 <= len(values) <= 64 and all(map(_member, values))
            and len(values) == len(set(values)))


def _ref(value):
    return (isinstance(value, dict) and value.keys() == {"memory_id", "rev"}
            and _integer(value["memory_id"]) and _integer(value["rev"]))


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_encode(value).encode("utf-8")).hexdigest()


def _signature(parts):
    try:
        return _hash(parts)
    except (ValueError, TypeError, RecursionError):
        raise ActionError("invalid") from None


def _identity(ctx):
    _require(getattr(ctx, "is_host", None) is True, "forbidden")
    actor = getattr(ctx, "actor", None)
    viewers = getattr(ctx, "audience", ())
    _require(isinstance(viewers, (tuple, list)), "forbidden")
    if actor == "我":
        _require(not viewers, "forbidden")
        return ""
    _require(isinstance(actor, dict) and actor.keys() == {"kind", "id"}
             and actor["kind"] == "member" and _member(actor["id"])
             and (not viewers or tuple(viewers) == (actor["id"],)), "forbidden")
    return actor["id"]


def _directory(ctx):
    rows = ctx.directory()
    _require(isinstance(rows, (list, tuple)), "unavailable")
    enabled, seen = set(), set()
    for row in rows:
        _require(isinstance(row, dict) and _member(row.get("id")) and row["id"] not in seen
                 and type(row.get("enabled")) is bool, "unavailable")
        seen.add(row["id"])
        if row["enabled"]:
            enabled.add(row["id"])
    return enabled


def _source(ctx, ref, audience, record=None):
    try:
        raw = ctx.resolve(ref.copy(), tuple(audience))
        event = {k: raw[k] for k in ("ref", "room", "round", "game_type", "body", "witnesses")}
    except (ValueError, LookupError, TypeError):
        raise ActionError("invalid_source") from None
    _require(isinstance(raw, dict) and raw.get("kind", "event") == "event"
             and raw.get("source", "game") == "game" and raw.get("writer", "user") == "user"
             and not raw.get("owner") and not raw.get("peer")
             and raw.get("confirmed", True) is True and raw.get("settled", True) is True, "invalid_source")
    if isinstance(event["witnesses"], tuple):
        event["witnesses"] = list(event["witnesses"])
    _require(_ref(event["ref"]) and event["ref"] == ref and _integer(event["room"])
             and _integer(event["round"]) and event["game_type"] in _GAMES
             and (event["game_type"] != "wolf" or event["round"] == 1)
             and _text(event["body"], 240) and _members(event["witnesses"])
             and len(event["witnesses"]) >= 2, "invalid_source")
    _require(set(audience) <= set(event["witnesses"]), "forbidden")
    if record:
        _require(record["source_room"] == event["room"] and record["source_tag"] == _hash(event),
                 "invalid_source")
    return event


# Immutable proposals and one receipt per revision. A separate head detects
# a missing final receipt before a backup can reopen a consumed invitation.
_SCHEMA = {
    "ap_action_drafts": """CREATE TABLE ap_action_drafts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
        memory_id INTEGER NOT NULL, source_rev INTEGER NOT NULL,
        source_room INTEGER NOT NULL, source_tag TEXT NOT NULL,
        initiator TEXT NOT NULL, draft TEXT NOT NULL,
        created INTEGER NOT NULL, expires INTEGER NOT NULL,
        head INTEGER NOT NULL DEFAULT 0, checksum TEXT NOT NULL DEFAULT '')""",
    "ap_action_once": """CREATE UNIQUE INDEX ap_action_once ON ap_action_drafts(source_room)
        WHERE initiator<>''""",
    "ap_action_requests": """CREATE TABLE ap_action_requests(
        request_key TEXT NOT NULL PRIMARY KEY, signature TEXT NOT NULL,
        item_id INTEGER NOT NULL REFERENCES ap_action_drafts(id),
        rev INTEGER NOT NULL, action TEXT NOT NULL, at INTEGER NOT NULL,
        topic_id INTEGER UNIQUE, room_id INTEGER UNIQUE, mode TEXT,
        UNIQUE(item_id,rev))""",
    "ap_action_declines": """CREATE INDEX ap_action_declines ON ap_action_requests(at,item_id)
        WHERE action='invite.decline'""",
}
ALL_TABLES = ("ap_action_drafts", "ap_action_requests")


def _has_schema(c):
    rows = c.execute("""SELECT name,sql FROM sqlite_master WHERE lower(name) GLOB 'ap_action_*'
                      OR (type='trigger' AND lower(tbl_name) GLOB 'ap_action_*')""")
    actual = dict(rows)
    if not actual:
        return False
    # These tables have only one format. Reject missing receipts, altered affinity,
    # non-binary keys, views and triggers rather than guessing at a migration.
    if actual != _SCHEMA:
        raise ValueError("采访或邀约资料表不完整或格式不符。")
    return True


def initialize(c):
    """No executescript, implicit commit, or attempt to rebuild partial history."""
    if not _has_schema(c):
        for statement in _SCHEMA.values():
            c.execute(statement)


def _rows(cursor):
    keys = [d[0] for d in cursor.description]
    for row in cursor:
        yield dict(zip(keys, row, strict=True))


def _history(c, item_id):
    # At most propose -> defer -> accept -> consume/revoke. One extra detects damage.
    cursor = c.execute("SELECT * FROM ap_action_requests WHERE item_id=? ORDER BY rev LIMIT 5", (item_id,))
    return list(_rows(cursor))


def _checksum(row, history):
    # Detect accidental substitution of a structurally valid roster, target or
    # receipt. Authorization still comes exclusively from live host callbacks.
    fields = ("id", "kind", "memory_id", "source_rev", "source_room", "source_tag",
              "initiator", "draft", "created", "expires")
    return _hash([[row[k] for k in fields], history])


def _checked_history(c, row):
    history = _history(c, row["id"])
    _require(1 <= len(history) == row["head"] <= 4 and row["checksum"] == _checksum(row, history), "storage")
    return history


_SELECT = """SELECT d.*,r.rev,r.action,r.at,r.topic_id,r.room_id,r.mode,r.signature
             FROM ap_action_drafts d JOIN ap_action_requests r ON d.id=r.item_id """


def _get(c, item_id):
    row = next(_rows(c.execute(_SELECT + "WHERE d.id=? AND r.rev=d.head", (item_id,))), None)
    _require(row, "missing")
    _checked_history(c, row)
    return row


def _reference(row):
    return {"memory_id": row["memory_id"], "rev": row["source_rev"]}


def _save(c, kind, event, actor, draft, now, expires=0):
    ref = event["ref"]
    inserted = require_one(c.execute("""INSERT INTO ap_action_drafts
        (kind,memory_id,source_rev,source_room,source_tag,initiator,draft,created,expires)
        VALUES(?,?,?,?,?,?,?,?,?)""", (kind, ref["memory_id"], ref["rev"], event["room"],
                                      _hash(event), actor, _encode(draft), now, expires)))
    _require(_integer(inserted.lastrowid), "storage")
    return inserted.lastrowid


def request_key(request_id):
    """Return the stable lookup key shared by action and host receipts."""
    _require(isinstance(request_id, str) and re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", request_id))
    return _hash(request_id)


def _replay(c, key, signature):
    old = next(_rows(c.execute(_SELECT + "WHERE r.request_key=?", (key,))), None)
    if old:
        _checked_history(c, old)
        _require(old["signature"] == signature, "duplicate")
    return old


def _append(c, key, signature, item_id, rev, action, now, *, topic=None, room=None, mode=None):
    row = next(_rows(c.execute("SELECT * FROM ap_action_drafts WHERE id=?", (item_id,))))
    _require(now >= row["created"] and row["head"] == rev - 1, "stale")
    require_one(c.execute("""INSERT INTO ap_action_requests
        (request_key,signature,item_id,rev,action,at,topic_id,room_id,mode)
        VALUES(?,?,?,?,?,?,?,?,?)""", (key, signature, item_id, rev, action, now, topic, room, mode)))
    checksum = _checksum(row, _history(c, item_id))
    require_one(c.execute("""UPDATE ap_action_drafts SET head=?,checksum=?
        WHERE id=? AND head=?""", (rev, checksum, item_id, rev - 1)))


def _summary(row):
    return dict(id=row["id"], rev=row["rev"], status=_STATUS[row["action"]], actions=[], blockers=[])


def _topic(c, ctx):
    current = ctx.latest_topic(c)
    if current is not None:
        _require(isinstance(current, dict) and _integer(current.get("id"))
                 and current.get("status") in ("ended", "active", "paused"), "unavailable")
    return current


def _check_interview(ctx, draft, ref, record=None):
    members = draft["members"]
    _require(set(members) <= _directory(ctx), "forbidden")
    event = _source(ctx, ref, members, record)
    _require(ctx.can_interview(ref.copy(), draft["host"], members.copy(), draft["question"]) is True, "forbidden")
    return event


def _interview_ready(ctx, members):
    # Older AP1 ports check the whole operation via can_interview.
    ready = getattr(ctx, "interview_ready", None)
    return ready is None or ready(members.copy()) is True


def _prepare(c, ctx, ref, payload):
    _require(payload.keys() <= {"host", "guest", "members", "interviewees", "question", "mode"})
    event = _source(ctx, ref, [])
    available = _directory(ctx)
    choices = [m for m in event["witnesses"] if m in available]
    if payload.get("host") is not None:
        _require(payload["host"] in choices, "forbidden")
    if "interviewees" in payload:
        guests = payload["interviewees"]
        _require(_members(guests) and "members" not in payload)
        host = payload.get("host", next((m for m in choices if m not in guests), None))
        _require(host is not None or "host" in payload, "too_few")
        ordered = [host, *guests] if host is not None else guests
    else:
        ordered = payload.get("members", choices)
        _require(isinstance(ordered, list))
        _require(len(ordered) >= 2, "too_few")
        _require(_members(ordered))
        host = payload.get("host", ordered[0])
        if host is not None:
            _require(host in ordered)
            ordered = [host] + [m for m in ordered if m != host]
    _require(_members(ordered))
    _require(len(ordered) >= 2, "too_few")
    _require(len(ordered) <= 6, "choose_subset")
    _require(set(ordered) <= set(choices), "forbidden")
    guest = payload.get("guest")
    _require(guest is None or guest in ordered and guest != host, "forbidden")
    question = payload.get("question", "" if host is None else "这一局最值得一起回顾的是什么？")
    mode = payload.get("mode", "handoff")
    _require((question == "" or _text(question, 240)) and mode in _MODES)
    draft = dict(members=ordered, host=host, guest=guest, question=question, mode=mode)
    _require(_check_interview(ctx, draft, ref) == event, "invalid_source")
    _require(_interview_ready(ctx, ordered), "member_disabled")
    return _save(c, "interview", event, "", draft, ctx.now)


def _interview(c, ctx, row):
    result = _summary(row)
    if row["topic_id"] is not None:
        return dict(result, topic_id=row["topic_id"], mode=row["mode"])
    draft, ref = _draft(row), _reference(row)
    event = _check_interview(ctx, draft, ref, row)
    current = _topic(c, ctx)
    actions = list(_NEXT[row["action"]])
    if current and current["status"] != "ended":
        result["blockers"].append(_error("topic_busy"))
    if not _interview_ready(ctx, draft["members"]):
        result["blockers"].append(_error("member_disabled"))
    if result["blockers"]:
        actions.remove("interview.start")
    return dict(result, **draft, interviewees=[m for m in draft["members"] if m != draft["host"]],
                ref=ref, reason=event["body"], actions=actions, current_topic_id=current["id"] if current else 0)


def _start(c, ctx, row, payload):
    data = _interview(c, ctx, row)
    if data["blockers"]:
        raise ActionError(data["blockers"][0]["code"])
    mode = payload.get("mode", data["mode"])
    _require(mode in _MODES)
    # Never put the invitation, a generated question or a settlement in a user message.
    opened = ctx.open_topic(c, dict(action="send", topic=0, ref=data["ref"].copy(),
                                    host=data["host"], guest=data["guest"], question=data["question"],
                                    members=data["members"].copy(), mode=mode))
    latest = _topic(c, ctx)
    _require(isinstance(opened, dict) and _integer(opened.get("topic")) and latest
             and opened["topic"] > data["current_topic_id"]
             and latest["id"] == opened["topic"] and latest["status"] != "ended"
             and latest.get("roster") == latest.get("members") == data["members"]
             and latest.get("mode") == mode, "unavailable")
    return {"topic": opened["topic"], "mode": mode}


def _valid_config(d):
    if not (isinstance(d, dict) and d.keys() == {"game_type", "members", "host", "guests", "options"}
            and d["game_type"] in _GAMES and _members(d["members"]) and type(d["host"]) is bool
            and _integer(d["guests"], 0) and d["guests"] <= 64 and isinstance(d["options"], dict)):
        return False
    # Only public switches may cross the lobby boundary, never a seat, role or bid.
    fields = {"wolf": {"sheriff", "win"}, "millions": {"no_repeat", "random_leader"}, "beacon": set()}
    return (d["options"].keys() <= fields[d["game_type"]]
            and all(_text(v, 16) if k == "win" else type(v) is bool for k, v in d["options"].items()))


def _draft(row):
    try:
        d = json.loads(row["draft"])
        _require(_encode(d) == row["draft"], "storage")
    except (ValueError, TypeError, RecursionError):
        raise ActionError("storage") from None
    if row["kind"] == "interview":
        if isinstance(d, dict) and d.keys() == {"members", "question", "mode"} and _members(d["members"]):
            d.update(host=d["members"][0], guest=None)
        _require(isinstance(d, dict) and d.keys() == {"members", "question", "mode", "host", "guest"}
                 and _members(d["members"]) and 2 <= len(d["members"]) <= 6
                 and d["host"] in (None, d["members"][0])
                 and (d["guest"] is None or d["guest"] in d["members"] and d["guest"] != d["host"])
                 and (d["question"] == "" or _text(d["question"], 240)) and d["mode"] in _MODES, "storage")
    else:
        _require(_valid_config(d) and (not row["initiator"] or row["initiator"] in d["members"]), "storage")
    return d


def _muted(ctx, members):
    for member in members:
        muted = ctx.muted(member)
        _require(type(muted) is bool, "unavailable")
        if muted:
            return True
    return False


def _cooling(c, ctx, initiator, room, *, except_intent=0):
    if initiator and getattr(ctx, "away", None) and c.execute("""SELECT 1 FROM away_attempts a
            JOIN away_intents i ON i.id=a.intent WHERE a.declined AND i.organizer=?
            AND i.id<>? AND a.started>? LIMIT 1""", (initiator, except_intent, ctx.now-_DAY)).fetchone():
        return True
    # A model cannot evade a refusal by switching games or choosing another round.
    # A manual, owner-created rematch only cools down for its own source room.
    return c.execute("""SELECT 1 FROM ap_action_drafts d JOIN ap_action_requests r ON d.id=r.item_id
        WHERE r.action='invite.decline' AND d.initiator=? AND (d.initiator<>'' OR d.source_room=?)
        AND r.at>? LIMIT 1""", (initiator, room, ctx.now - _DAY)).fetchone() is not None


def _proposal_block(c, ctx, actor, room):
    if actor and c.execute("SELECT 1 FROM ap_action_drafts WHERE source_room=? AND initiator<>''",
                           (room,)).fetchone():
        return "limit"
    if _cooling(c, ctx, actor, room):
        return "cooldown"
    return None


def may_propose(c, ctx, member, room):
    """Read-only S2 hint. The host separately checks audience, mute and game admission."""
    if not (_member(member) and _integer(room) and _integer(getattr(ctx, "now", None), 0)):
        return False
    return _proposal_block(c, ctx, member, room) is None


def _rule_blocks(ctx, config, enabled):
    members = config["members"]
    try:
        rule = ctx.game_rules(config["game_type"])
    except (LookupError, ValueError):
        rule = None
    if rule is None:
        return ["rules_changed"]
    sizes, players, options = rule["sizes"], rule["players"], rule["options"]
    _require(isinstance(sizes, (list, tuple)) and all(_integer(n) for n in sizes)
             and isinstance(players, (list, tuple, set)) and all(map(_member, players))
             and isinstance(options, dict), "unavailable")
    blocked = []
    if not set(members) <= enabled.intersection(players):
        blocked.append("member_disabled")
    if len(members) + int(config["host"]) + config["guests"] not in sizes:
        blocked.append("size_changed")
    for key, value in config["options"].items():
        if not any(type(v) is type(value) and value == v for v in options.get(key, ())):
            blocked.append("rules_changed")
            break
    return blocked


def _check_owner_duplicate(c, ref, config, now):
    # The caller holds BEGIN IMMEDIATE. Match the same participants regardless
    # of seat order or a different expiry; keep the actual seating order intact.
    cursor = c.execute(_SELECT + """WHERE d.kind='invite' AND d.initiator='' AND r.rev=d.head
        AND d.memory_id=? AND d.source_rev=? AND d.expires>?
        AND r.action IN ('invite.propose','invite.defer','invite.accept')""",
        (ref["memory_id"], ref["rev"], now))
    desired = dict(config, members=set(config["members"]))
    for row in _rows(cursor):
        prior = _draft(row)
        prior["members"] = set(prior["members"])
        if prior == desired:
            _checked_history(c, row)
            raise ActionError("duplicate")


def _propose(c, ctx, actor, ref, payload):
    if actor:
        # A trusted job may suggest a game, never choose its own audience.
        # An older adapter calls the same port with an empty payload.
        _require(not payload or (payload.get("member") == actor and payload.keys() <= {"member", "game_type"}),
                 "forbidden")
        _require("game_type" not in payload or payload["game_type"] in _GAMES)
    else:
        _require("member" not in payload, "forbidden")
        _require(payload.keys() <= {"game_type", "members", "host", "guests", "options", "expires_at"})
    event = _source(ctx, ref, [actor] if actor else [])
    reason = _proposal_block(c, ctx, actor, event["room"])
    if reason:
        raise ActionError(reason)
    expires = payload.get("expires_at", ctx.now + _DAY)
    _require(_integer(expires) and ctx.now < expires <= ctx.now + 7 * _DAY)
    config = dict(game_type=event["game_type"], members=event["witnesses"], host=False, guests=0, options={})
    if actor or not payload.keys() - {"expires_at"}:
        original = ctx.original_table(ref.copy())
        _require(isinstance(original, dict) and original.keys() == {"host", "guests", "options"}, "unavailable")
        config.update(original)
        if "game_type" in payload and payload["game_type"] != config["game_type"]:
            config.update(game_type=payload["game_type"], options={})
    else:
        config.update({k: payload[k] for k in config if k in payload})
    _require(_valid_config(config))
    _require((not actor or actor in config["members"]) and set(config["members"]) & set(event["witnesses"]),
             "forbidden")
    _require(not _muted(ctx, config["members"]), "muted")
    blocked = _rule_blocks(ctx, config, _directory(ctx))
    if blocked:
        raise ActionError(blocked[0])
    if not actor:
        _check_owner_duplicate(c, ref, config, ctx.now)
    return _save(c, "invite", event, actor, config, ctx.now, expires)


def _lobby(ctx):
    state = ctx.lobby()
    _require(isinstance(state, dict) and _integer(state.get("current"), 0)
             and type(state.get("active")) is bool and _integer(state.get("online_guests"), 0), "unavailable")
    return state


def _invite_event(ctx, row, config, *, owner_enabled=None):
    """A host may replace disabled seats. Member views and actual play stay strict."""
    author = row["initiator"]
    ref = _reference(row)
    event = _source(ctx, ref, [author] if author else [], row)
    witnessed = [m for m in config["members"] if m in event["witnesses"]]
    _require(witnessed, "forbidden")
    if owner_enabled is not None:
        _require(not author or author in owner_enabled, "invalid_source")
        witnessed = [m for m in witnessed if m in owner_enabled]
    permitted = _source(ctx, ref, witnessed, row)
    return permitted if witnessed == config["members"] else None


def _blocks(c, ctx, row, config, lobby, enabled):
    blocked = []
    if _muted(ctx, config["members"]):
        blocked.append("muted")
    if _cooling(c, ctx, row["initiator"], row["source_room"]):
        blocked.append("cooldown")
    blocked.extend(_rule_blocks(ctx, config, enabled))
    if lobby["active"]:
        blocked.append("room_busy")
    if lobby["online_guests"] < config["guests"]:
        blocked.append("guest_offline")
    return blocked


def _invitation(c, ctx, row, actor):
    result = _summary(row)
    result.update(expires_at=row["expires"], can_confirm=False)
    if row["action"] == "invite.consume":
        return dict(result, room_id=row["room_id"])
    if row["action"] == "invite.decline":
        return dict(result, cooldown_until=row["at"] + _DAY)
    if row["action"] == "invite.revoke":
        return result
    if row["expires"] <= ctx.now:
        return dict(result, status="expired")
    config = _draft(row)
    _require(not actor or actor in config["members"], "forbidden")
    enabled = None if actor else _directory(ctx)
    event = _invite_event(ctx, row, config, owner_enabled=enabled)
    author = row["initiator"]
    result.update(config=config, initiator={"kind": "member", "id": author} if author else {"kind": "owner"})
    if event:
        result.update(ref=event["ref"], room=event["room"], round=event["round"], reason=event["body"])
    if actor:
        _require(not _muted(ctx, config["members"]), "muted")
        _require(not _cooling(c, ctx, author, row["source_room"]), "cooldown")
        return result
    lobby = _lobby(ctx)
    blocked = _blocks(c, ctx, row, config, lobby, enabled)
    actions = [a for a in _NEXT[row["action"]] if a != "invite.consume"]
    if "muted" in blocked or "cooldown" in blocked:
        actions = [a for a in actions if a in ("invite.revoke", "invite.decline")]
    return dict(result, blockers=[_error(b) for b in blocked], actions=actions, current=lobby["current"],
                can_confirm=result["status"] == "accepted" and not blocked)


def pending_offer(c, ctx, ref):
    """Return a minimal decision for a witness, without the old quote or other invitees."""
    actor = _identity(ctx)
    _require(actor and _ref(ref), "forbidden")
    cursor = c.execute(_SELECT + """WHERE d.kind='invite' AND r.rev=d.head
        AND d.memory_id=? AND d.source_rev=? AND d.expires>? AND d.initiator<>?
        AND r.action IN ('invite.propose','invite.defer') ORDER BY d.id DESC LIMIT 10""",
        (ref["memory_id"], ref["rev"], ctx.now, actor))
    for row in _rows(cursor):
        _checked_history(c, row)
        if actor not in _draft(row)["members"]:
            continue
        _source(ctx, ref, [actor], row)
        item = _invitation(c, ctx, row, actor)
        return dict(id=row["id"], rev=row["rev"], game_type=item["config"]["game_type"])
    return None


def _view(c, ctx, row, actor):
    if row["kind"] == "interview":
        _require(not actor, "forbidden")
        return _interview(c, ctx, row)
    return _invitation(c, ctx, row, actor)


def _list(c, ctx, kind, actor, payload):
    _require(payload.keys() <= {"before", "limit"})
    before, limit = payload.get("before", _MAX + 1), payload.get("limit", 20)
    _require(("before" not in payload or _integer(before)) and _integer(limit) and limit <= 50)
    cursor = c.execute(_SELECT + "WHERE d.kind=? AND d.id<? AND r.rev=d.head ORDER BY d.id DESC",
                       (kind, before))
    items = []
    for row in _rows(cursor):
        if actor and (row["action"] not in _NEXT or ctx.now >= row["expires"]):
            continue
        _checked_history(c, row)
        try:
            item = _view(c, ctx, row, actor)
        except (ActionError, PermissionError) as exc:
            code = exc.code if isinstance(exc, ActionError) else "forbidden"
            if code not in ("invalid_source", "forbidden", "muted", "cooldown"):
                raise
            if actor:
                continue
            item = dict(_summary(row), status="invalid", blockers=[_error(code)])
        if len(items) == limit:
            return {"items": items, "more": True}
        items.append(item)
    return {"items": items, "more": False}


def _current(c, ctx, kind, item_id, expected_rev, ref=None):
    _require(_integer(item_id))
    row = _get(c, item_id)
    _require(row["kind"] == kind, "missing")
    if ref is not None:
        _require(_reference(row) == ref, "invalid_source")
    if row["action"] not in _NEXT:
        state = _STATUS[row["action"]]
        raise ActionError(state if state in ("declined", "revoked") else "duplicate")
    if kind == "invite":
        _require(ctx.now < row["expires"], "expired")
    _require(expected_rev is None or row["rev"] == expected_rev, "stale")
    return row


def _change(c, ctx, actor, action, payload, ref, expected, key, signature):
    prior = _replay(c, key, signature)
    if prior:
        if prior["rev"] != prior["head"]:
            # Keep the exact id, revision and outcome. Never return a later
            # owner's room receipt to S2 or enable an obsolete confirmation.
            return dict(_summary(prior), blockers=[_error("stale")])
        return _view(c, ctx, prior, actor)
    target = {}
    rev = 1
    if action == "interview.prepare":
        item_id = _prepare(c, ctx, ref, payload)
    elif action == "invite.propose":
        item_id = _propose(c, ctx, actor, ref, payload)
    else:
        allowed = {"id", "mode"} if action == "interview.start" else {"id"}
        _require(payload.keys() <= allowed)
        item_id = payload.get("id")
        row = _current(c, ctx, action.split(".")[0], item_id, expected, ref)
        _require(action in _NEXT[row["action"]], "duplicate")
        rev = expected + 1
        if action == "interview.start":
            target = _start(c, ctx, row, payload)
        elif action == "interview.defer":
            _interview(c, ctx, row)
        elif action in ("invite.decline", "invite.revoke"):
            # No source details leave a refusal. A disconnected lobby or an
            # unavailable game must not trap the owner in an accepted draft.
            draft = _draft(row)
            if actor:
                _require(actor in draft["members"] and actor != row["initiator"], "forbidden")
                _source(ctx, _reference(row), [actor], row)
            _invite_event(ctx, row, draft, owner_enabled=None if actor else _directory(ctx))
        else:
            data = _invitation(c, ctx, row, actor)
            if action not in data["actions"]:
                raise ActionError(data["blockers"][0]["code"])
    _append(c, key, signature, item_id, rev, action, ctx.now, **target)
    return _view(c, ctx, _get(c, item_id), actor)


def _handle(c, ctx, request):
    _require(isinstance(request, dict) and request.keys() <= {
        "action", "request_id", "expected_rev", "ref", "payload"})
    action, payload = request.get("action"), request.get("payload", {})
    _require(isinstance(action, str) and action in READS | WRITES and isinstance(payload, dict))
    _require(action in READS or getattr(ctx, "method", "POST") == "POST", "forbidden")
    actor = _identity(ctx)
    _require(not actor or action in ("invite.propose", "invite.list", "invite.decline"), "forbidden")
    if actor:
        _require(actor in _directory(ctx), "forbidden")
    _require(_integer(ctx.now, 0), "unavailable")
    ref, expected = request.get("ref"), request.get("expected_rev")
    if "ref" in request or action in _NEW:
        _require(_ref(ref))
    if "expected_rev" in request or (action in WRITES and action not in _NEW):
        _require(_integer(expected) and action not in _NEW)
    if action in READS:
        if action == "invite.prefill":
            _require(payload.keys() == {"id"})
            row = _current(c, ctx, "invite", payload["id"], expected, ref)
            _require(row["action"] == "invite.accept", "not_accepted")
            result = _invitation(c, ctx, row, actor)
            if "invite.prefill" not in result["actions"]:
                raise ActionError(result["blockers"][0]["code"])
            return result
        _require(ref is None and expected is None)
        return _list(c, ctx, action.split(".")[0], actor, payload)

    key = request_key(request.get("request_id"))
    signature = _signature([actor, action, ref, expected, payload])
    _require(c.in_transaction, "transaction")
    # handle returns a value on failure. Do not let a surrounding "with c" commit
    # a half-written topic or a draft whose receipt was ignored by SQLite.
    c.execute("SAVEPOINT ap_action_request")
    try:
        result = _change(c, ctx, actor, action, payload, ref, expected, key, signature)
    except BaseException:
        if c.in_transaction:
            c.execute("ROLLBACK TO ap_action_request")
            c.execute("RELEASE ap_action_request")
        raise
    c.execute("RELEASE ap_action_request")
    return result


def handle(c, ctx, request):
    """AP1 success {ok: True, data: ...} or rejection {ok: False, error: {code,message}}.

    S4 uses ports.request with these payloads. Brackets denote optional fields.
      interview.prepare + ref -> {[host], [guest], [members OR interviewees], [question], [mode]}
        An explicit null host means the owner. Only AI hosts count toward the 2–6.
      interview.start/defer -> {id}, start may also set mode. Only start opens a topic.
      invite.propose + ref -> {[game_type], [members], [host:bool], [guests:int],
                                [options], [expires_at]}. Empty means original table.
      invite.accept/defer/decline/revoke -> {id}. invite.prefill -> {id} (read).
      interview.list / invite.list -> {[before], [limit]} newest first, {items, more}.
    Each item has id, rev, status, actions (enabled buttons) and blockers
    (code/message pairs). Interviews go from draft through optional deferred to
    started + topic_id. Invitations go from pending through optional deferred to
    declined, revoked or accepted. Only accepted enables prefill. Pass only config
    to the lobby. A blocked owner prefill can still be edited. Never show a source
    when a seat was replaced or disabled. Only the host's final table selection
    is eligible for confirmation. can_confirm enables Games.change(new) with invite={id,rev} and
    current. Human host and guests are placeholders until that confirmation.
    Consumed has room_id. Expired or invalid items cannot be used. Retry RETRYABLE
    after correction, refresh on stale, never reuse a request_id with new inputs.

    S5 calls handle with the transaction-bound discussion ports. Queue native
    scheduling only if open_topic actually ran and the outer transaction committed.
      handle(c, ctx, dict(action="interview.start", request_id=key, expected_rev=draft["rev"],
                          payload={"id": draft["id"], "mode": "free"}))

    S5 binds the private ap_jobs callback separately from the owner HTTP route.
      def propose(c, request):  # only ap_jobs, never called with browser data
          m = request["payload"]["member"]  # S2's checked job member
          ctx = make_context(c, actor={"kind": "member", "id": m}, audience=(m,))
          return handle(c, ctx, request)  # ap-s2:<job_id>, ref, {member: m, [game_type]}
      ctx.muted = lambda m: c.execute(
          "SELECT 1 FROM ap_feed_mutes WHERE member=?", (m,)).fetchone() is not None
    make_context is a host adapter. Internal S2 proposals cannot claim acceptance.
    """
    try:
        with _boundary():
            return {"ok": True, "data": _handle(c, ctx, request)}
    except ActionError as exc:
        return {"ok": False, "error": _error(exc.code)}


def _selection(ctx, game, config, lobby):
    _require(_integer(game["current"], 0) and game["current"] == lobby["current"], "stale")
    seats = game["seats"]
    _require(isinstance(seats, list) and 1 <= len(seats) <= 64)
    agents, guests, host = set(), set(), False
    for seat in seats:
        if seat is None:
            _require(not host)
            host = True
        elif isinstance(seat, str) and seat.startswith("guest:"):
            key = seat[6:]
            _require(_text(key) and key not in guests)
            guests.add(key)
        else:
            _require(isinstance(seat, dict) and seat.keys() == {"agent"} and _member(seat["agent"]))
            _require(seat["agent"] not in agents, "duplicate_card")
            agents.add(seat["agent"])
    _require(agents == set(config["members"]) and host == config["host"] and len(guests) == config["guests"]
             and game["game_type"] == config["game_type"] and _encode(game["options"]) == _encode(config["options"]),
             "selection_changed")
    for key in guests:
        _require(ctx.guest_ready(key) is True, "guest_offline")


def _confirm(c, ctx, item_id, rev, request_id, new_room_id):
    _require(not _identity(ctx) and getattr(ctx, "method", "POST") == "POST", "forbidden")
    _require(c.in_transaction, "transaction")
    _require(_integer(ctx.now, 0), "unavailable")
    _require(_integer(item_id) and _integer(rev))
    game = ctx.new_game
    _require(isinstance(game, dict) and game.keys() == {"current", "game_type", "seats", "options"})
    key = request_key(request_id)
    signature = _signature(["invite.consume", item_id, rev, game])
    prior = _replay(c, key, signature)
    if prior:
        # Calling consume on a newly inserted second room is a host protocol
        # error. Raise so that room cannot be committed, even on an exact retry.
        _require(prior["room_id"] and new_room_id in (None, prior["room_id"]), "duplicate")
        return {"room_id": prior["room_id"]}
    row = _current(c, ctx, "invite", item_id, rev)
    _require(row["action"] == "invite.accept", "not_accepted")
    config = _draft(row)
    # Only the owner's final, independently admitted roster may supersede a
    # proposed line-up. It conveys neither the old quote nor guest tokens.
    selection = getattr(ctx, "confirmed_config", None)
    if selection is not None:
        _require(_valid_config(selection))
        if row["initiator"]:
            _require(not ctx.muted(row["initiator"]), "muted")
        config = selection
    _invite_event(ctx, row, config)
    lobby = _lobby(ctx)
    blocked = _blocks(c, ctx, row, config, lobby, _directory(ctx))
    if blocked:
        raise ActionError(blocked[0])
    _selection(ctx, game, config, lobby)
    if new_room_id is None:
        return None
    _require(new_room_id > max(lobby["current"], row["source_room"])
             and ctx.room_matches(c, new_room_id) is True, "selection_changed")
    _append(c, key, signature, item_id, rev + 1, "invite.consume", ctx.now, room=new_room_id)
    return {"room_id": new_room_id}


def preflight(c, ctx, invite_id, expected_rev, request_id):
    """Host-only. Return the original {room_id} BEFORE checking today's active
    room, guests or source, or None when it is safe to continue Games.change(new).

    Bind ctx.new_game to the normalized owner selection {current, game_type, seats,
    options}. Use {agent:id}, None for host and fresh "guest:<key>" from the lobby.
    ctx.guest_ready(key) revalidates this selection with Online. ctx.room_matches(c,
    room_id) must verify this transaction's fresh INSERT against ctx.new_game.
    Neither guest keys nor player instances are saved in the action tables.
    """
    with _boundary():
        return _confirm(c, ctx, invite_id, expected_rev, request_id, None)


def consume(c, ctx, invite_id, expected_rev, request_id, new_room_id):
    """S5 adds both calls inside the original Games.change(new) transaction.

      with ws.conn() as c:                 # already inside ws.lock
          c.execute("BEGIN IMMEDIATE")
          args = (c, ctx, invite["id"], invite["rev"], request_id)
          prior = preflight(*args)
          if prior is not None:
              return {"room": prior["room_id"]}
          # original latest-room + seat checks and INSERT on c -> new_id
          consume(*args, new_id)
      # only now publish the table, call Online.dealt and start the original worker.

    Both transaction functions raise ActionError. Catch OUTSIDE the transaction,
    so any failure rolls back the new room as well as the receipt.
    """
    with _boundary():
        _require(_integer(new_room_id))
        return _confirm(c, ctx, invite_id, expected_rev, request_id, new_room_id)


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def _validate_history(c, row):
    kind, author = row["kind"], row["initiator"]
    _require(_integer(row["id"]) and kind in ("interview", "invite") and _ref(_reference(row))
             and _integer(row["source_room"]) and _digest(row["source_tag"])
             and _integer(row["created"], 0) and _integer(row["expires"], 0))
    if kind == "interview":
        _require(not row["expires"] and author == "")
    else:
        _require(row["created"] < row["expires"] <= row["created"] + 7 * _DAY
                 and (author == "" or _member(author)))
    _draft(row)
    allowed = ("interview.prepare",) if kind == "interview" else ("invite.propose",)
    for count, step in enumerate(_checked_history(c, row), 1):
        action = step["action"]
        _require(action in _STATUS and action in allowed and _integer(step["rev"]) and step["rev"] == count
                 and _digest(step["request_key"]) and _digest(step["signature"])
                 and _integer(step["at"], 0) and step["at"] >= row["created"]
                 and (count > 1 or step["at"] == row["created"])
                 and (not row["expires"] or step["at"] < row["expires"]))
        if action == "interview.start":
            _require(_integer(step["topic_id"]) and step["mode"] in _MODES)
        else:
            _require(step["topic_id"] is None and step["mode"] is None)
        if action == "invite.consume":
            _require(_integer(step["room_id"]) and step["room_id"] > row["source_room"])
        else:
            _require(step["room_id"] is None)
        allowed = _NEXT.get(action, ())


def validate(c):
    """Verify structure, typed drafts and complete transition chains without writes.

    No copy or FK to a forgettable memory. Recheck its current version, original
    room, exact authorized content and audience via ctx.resolve before every use.
    S5 remains responsible for restoring and validating native topics and games.
    """
    try:
        if not _has_schema(c):
            return
        _require(not c.execute("PRAGMA foreign_key_check(ap_action_requests)").fetchone())
        for row in _rows(c.execute("SELECT * FROM ap_action_drafts")):
            _validate_history(c, row)
    except (sqlite3.Error, ValueError, TypeError, KeyError, RecursionError):
        raise ValueError("采访或邀约记录、版本或回执损坏。") from None
