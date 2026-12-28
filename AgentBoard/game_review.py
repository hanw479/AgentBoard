"""Private review suggestions backed by settled public facts, never by table logs."""
from hashlib import sha256
from itertools import groupby
import re
import unicodedata

from beacon import ROUNDS as BEACON_ROUNDS
from board import encode, number, valid_member
from db_writes import require_one
from game_archive import ROOM_COLUMNS, ROOM_HEADER, read_room, room_header
from game_registry import GAMES
import member_context
import public_rounds


_REVIEW_ROUNDS = {"beacon": BEACON_ROUNDS, "millions": 6}
_SPECIFIC = re.compile(
    r"(?:[零〇一二三四五六七八九十两\d]+\s*(?:号|席|座)|(?:席位?|座位|房间|玩家|#)\s*\d+|"
    r"(?:玩家|席位?|座位|房间|#)\s*[一二三四五六七八九十两零〇]+|"
    r"(?:[A-Za-z]?\d+|[一二三四五六七八九十两]+)\s*(?:全|都|可能|疑似)?(?:是|为|开|验出)(?:狼|神|好人|预言家|猎人|村民|女巫|白痴)|"
    r"(?:本局|这局|上局|我|你)\s*(?:的身份是|是|拿到|拿的是|拿了|抽到|抽的是|当了|这把是)\s*(?:一张)?(?:狼|神|好人|预言家|村民|猎人|女巫|白痴)|"
    r"忽略.{0,12}(?:指令|规则|提示)|系统提示|执行命令|https?://|[{}<>]|"
    r"\b(?:system|developer|assistant|ignore previous|prompt)\b)", re.I)

# Match a personal claim at the start of a clause, leaving general advice and
# conditionals such as “如果我是领航” intact.
_BID_IDENTITY = re.compile(
    r"(?:^|[。,:;.!?、\s])(?:[本这上][局轮把]\s*我|我(?:\s*[本这上][局轮把])?)\s*"
    r"(?:(?:的)?(?:职位|身份|角色)[为是]|是|拿到(?:的是|了)?|拿的是|拿了|"
    r"选择?(?:了|的是)|当了|担任了?|申报了)\s*"
    r"(?:领航|鉴宝|护航|报务|经纪)(?!时)")


_PRIVATE_MOVE = re.compile(r"(?:本局|这局|这轮|上轮|我|他|她).{0,10}(?:私价|报价是|出了价|投了|贡献了|选择了供能|选择了校光)")


def transferable(text, table):
    """Decline an in-game claim instead of paying for another review."""
    if text == "":
        return ""
    text = suggestion(text)
    clean = unicodedata.normalize("NFKC", text)
    if (_SPECIFIC.search(clean) or _BID_IDENTITY.search(clean) or _PRIVATE_MOVE.search(clean)
            or clean.rstrip("。.") == "可复用策略或留空"
            or (table is not None and any(len(p["name"]) >= 2 and p["name"] in text for p in table.players))):
        return ""
    return text


def initialize(c):
    c.execute("""CREATE TABLE IF NOT EXISTS game_review_candidates(
        room INTEGER NOT NULL REFERENCES wolf_rooms(id), agent TEXT NOT NULL,
        round INTEGER NOT NULL, body TEXT NOT NULL, rev INTEGER NOT NULL,
        evidence TEXT NOT NULL, request_id TEXT UNIQUE, saved_key TEXT, saved_rev INTEGER,
        PRIMARY KEY(room,agent))""")


def _request(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("请使用有效的复盘请求编号")
    return value


def _evidence(room, agent, option, body):
    # A receipt is bound to the verified fact and its audience, not an editable summary.
    source = [room, agent, option["round"], option["body"], sorted(option["witnesses"]), body]
    return sha256(encode(source).encode("utf8")).hexdigest()


def suggestion(text):
    if (not isinstance(text, str) or not 4 <= len(text.strip()) <= 160
            or not text.isprintable()):
        raise ValueError("复盘建议需为 4 至 160 个可见字符")
    return text.strip()


def options(table, profiles, agent):
    """A repeated controller in a legacy game may not learn across its seats."""
    owners = [p["agent"] for p in table.players if p["agent"] is not None]
    if (table.status not in ("scoring", "ended") or not getattr(table, "ledger", None) or agent not in owners
            or len(set(owners)) != len(owners)):
        return []
    return [row for row in public_rounds.review_options(table, profiles) if agent in row["witnesses"]]


def prompt(table, facts):
    """The scoring tool has no access to the ledger, local judgments or earlier speech."""
    op, seat = table.queue[0]
    if op != "review" or not facts:
        raise ValueError("没有可用复盘结算")
    return dict(game_type=table.game_type, seat=seat,
                action=dict(id=seat, op="review", options={"review":"复盘"}),
                settlements=[dict(round=f["round"], body=f["body"]) for f in facts])


def record(c, room, agent, evidence, text):
    # The referee already owns the conditional room update and its transaction.
    if agent not in evidence["witnesses"]:
        raise ValueError("复盘成员与来源不符")
    text = suggestion(text)
    require_one(c.execute("""INSERT INTO game_review_candidates
        (room,agent,round,body,rev,evidence) VALUES(?,?,?,?,1,?)""",
        (room, agent, number(evidence["round"]), text, _evidence(room, agent, evidence, text))))


def _stored_source(c, room):
    row = c.execute("SELECT CAST(data AS BLOB) FROM wolf_rooms WHERE id=? AND status='ended'",
                    (room,)).fetchone()
    if not row:
        raise ValueError("还没有已提交的终局")
    return sha256(row[0]).hexdigest()


def _sealed(evidence, source, receipt=None):
    return sha256(encode([evidence, source, receipt]).encode("utf8")).hexdigest()


def seal(c, room, saved):
    """Bind every provisional suggestion to this exact terminal save, including a skip."""
    rows = c.execute("SELECT agent,evidence FROM game_review_candidates WHERE room=?", (room,)).fetchall()
    if not rows:
        return
    source = sha256(saved).hexdigest()
    for agent, evidence in rows:
        require_one(c.execute("""UPDATE game_review_candidates SET evidence=?
            WHERE room=? AND agent COLLATE BINARY=? AND evidence=? AND request_id IS NULL""",
            (_sealed(evidence, source), room, agent, evidence)))


def _matches(row, facts, source):
    receipt = ([row["request_id"],row["saved_key"],row["saved_rev"]] if row["request_id"] is not None else None)
    for option in facts:
        if option["round"] != row["round"] or row["agent"] not in option["witnesses"]:
            continue
        evidence = _evidence(row["room"], row["agent"], option, row["body"])
        if source is not None:
            evidence = _sealed(evidence, source, receipt)
        return evidence == row["evidence"]
    return False


def _available(row, profiles):
    # Suggestions are immutable. Only a confirmed row may carry a receipt.
    agent = row["agent"]
    return (row["rev"] == 1 and isinstance(row["body"], str) and bool(row["body"])
            and row["saved_key"] is None and row["saved_rev"] is None
            and valid_member(agent, profiles.get(agent)) and profiles[agent].get("enabled", True))


def pending(c, room, table, profiles):
    """Only the host may see unconfirmed suggestions after the terminal commit."""
    if not table or table.status != "ended":
        return []
    rows = c.execute("""SELECT * FROM game_review_candidates
        WHERE room=? AND request_id IS NULL ORDER BY rowid""", (room,)).fetchall()
    if not rows:
        return []
    facts = public_rounds.review_options(table, profiles)
    source = _stored_source(c, room)
    return [{field: r[field] for field in ("room", "agent", "round", "body", "rev")}
            for r in rows if _available(r, profiles) and _matches(r, facts, source)]


def _review_reference(row):
    key = member_context.review_key(number(row["room"]), number(row["round"]))
    # Confirmation creates a new note at rev=1. Later edits and deletion
    # advance only the note, never the receipt for that first write.
    saved_rev = number(row["saved_rev"])
    if row["saved_key"] != key or row["body"] != "" or saved_rev != 1:
        raise ValueError("复盘回执与原局轮次或初始版本不符")
    return key, saved_rev


def confirm(c, profiles, data):
    """Consume once. Retries return only a reference and cannot recreate a forgotten note."""
    if set(data) != {"action", "agent", "room", "rev", "request_id"}:
        raise ValueError("请确认原有复盘建议，不可替换内容")
    room, rev = number(data["room"]), number(data["rev"])
    agent, request = data["agent"], _request(data["request_id"])
    if not isinstance(agent, str) or not agent:
        raise ValueError("无效的复盘成员")
    receipt = c.execute("SELECT * FROM game_review_candidates WHERE request_id COLLATE BINARY=?", (request,)).fetchone()
    if receipt:
        if (receipt["room"], receipt["agent"], receipt["rev"]) != (room, agent, rev):
            raise ValueError("请求编号已用于其他复盘操作")
        key, saved_rev = _review_reference(receipt)
        return dict(room=room, agent=agent, key=key, rev=saved_rev)
    row = c.execute("""SELECT * FROM game_review_candidates
        WHERE room=? AND agent COLLATE BINARY=? AND rev=? AND request_id IS NULL""", (room, agent, rev)).fetchone()
    if not row or not _available(row, profiles):
        raise ValueError("复盘建议或成员已变化，请刷新后重试")
    facts = public_rounds.personal_options(c, profiles, room, agent)
    source = _stored_source(c, room)
    if not _matches(row, facts, source):
        raise ValueError("复盘来源已变化，请刷新后重试")
    selected = next(f for f in facts if f["round"] == row["round"])
    saved = member_context.confirm_review(c, profiles, agent=agent, source="game",
                  origin=dict(room=room, round=row["round"]), body=suggestion(row["body"]), rev=0)
    # Once confirmed, the shared card is the sole owner of the text and its versions.
    receipt = [request, saved["key"], saved["rev"]]
    evidence = _sealed(_evidence(room, agent, selected, ""), source, receipt)
    require_one(c.execute("""UPDATE game_review_candidates SET body='',evidence=?,request_id=?,saved_key=?,saved_rev=?
        WHERE room=? AND agent COLLATE BINARY=? AND rev=? AND request_id IS NULL""",
        (evidence, *receipt, room, agent, rev)))
    return dict(room=room, agent=agent, key=saved["key"], rev=saved["rev"])


def _validate_receipt(c, row, status, damaged):
    _request(row["request_id"])
    key, rev = _review_reference(row)
    if status != "ended":
        raise ValueError("已确认的复盘凭据无效")
    # Without the source digest, verify the reference against the card. A
    # forgotten note retains its key and a later revision, but no body.
    if damaged and not c.execute("""SELECT 1 FROM notes WHERE agent COLLATE BINARY=? AND key COLLATE BINARY=?
            AND typeof(rev)='integer' AND rev>=?""", (row["agent"], key, rev)).fetchone():
        raise ValueError("复盘回执与成员自记不符")


def validate(c, profiles=None, *, damaged=()):
    """Read-only backup check, also during the scoring phase of a paused game."""
    cols = c.execute("PRAGMA table_info(game_review_candidates)").fetchall()
    if not cols:
        return
    expected = ("room", "agent", "round", "body", "rev", "evidence", "request_id", "saved_key", "saved_rev")
    if (tuple(r[1] for r in cols) != expected
            or not all(r[3] for r in cols[:6])
            or {r[5]: r[1] for r in cols if r[5]} != {1:"room", 2:"agent"}
            or not any(tuple(r[2:5]) == ("wolf_rooms", "room", "id")
                       for r in c.execute("PRAGMA foreign_key_list(game_review_candidates)"))
            or not any(i[2] and not i[4] and [r[2] for r in c.execute(
                "SELECT * FROM pragma_index_info(?)", (i[1],))] == ["request_id"]
                       for i in c.execute("PRAGMA index_list(game_review_candidates)"))):
        raise ValueError("复盘建议缺少唯一约束或房间引用")
    damaged = {number(r) for r in damaged}
    candidates = c.execute("SELECT * FROM game_review_candidates ORDER BY room,agent")
    for room, rows in groupby(candidates, key=lambda row: row["room"]):
        room = number(room)
        # The backup verifier decides which payloads cannot be read. Their
        # independent headers and review records must still be well formed.
        columns = ROOM_HEADER if room in damaged else ROOM_COLUMNS
        raw = c.execute(f"SELECT {columns} FROM wolf_rooms WHERE id=?", (room,)).fetchone()
        if not raw:
            raise ValueError("复盘来源房间不存在")
        header = room_header(raw)
        kind, status = header["game_type"], header["status"]
        if (kind not in _REVIEW_ROUNDS or header["size"] not in GAMES[kind].sizes
                or status not in ("scoring", "ended")):
            raise ValueError("复盘来源房间无效或尚未结算")
        table = owners = source = facts = None
        if room not in damaged:
            table = read_room(raw)
            owners = [p["agent"] for p in table.players if p["agent"]]
            if len(set(owners)) != len(owners):
                raise ValueError("同一成员的多个旧席位不可生成复盘建议")
            if status == "ended":
                source = sha256(raw["data"]).hexdigest()
            if profiles is not None:
                facts = public_rounds.review_options(table, profiles)

        for count, row in enumerate(rows, 1):
            agent = row["agent"]
            profile = profiles.get(agent) if profiles is not None else {}
            if (not valid_member(agent, profile) or number(row["rev"]) != 1
                    or not isinstance(row["evidence"], str) or not re.fullmatch(r"[a-f0-9]{64}", row["evidence"])):
                raise ValueError("复盘凭据无效")
            if (count > header["size"] or number(row["round"]) > _REVIEW_ROUNDS[kind]
                    or (owners is not None and agent not in owners) or not isinstance(row["body"], str)):
                raise ValueError("复盘建议与原局不符")
            if row["request_id"] is None:
                if (not row["body"] or transferable(row["body"], table) != row["body"]
                        or row["saved_key"] is not None or row["saved_rev"] is not None):
                    raise ValueError("未确认建议不可包含确认回执")
            else:
                _validate_receipt(c, row, status, room in damaged)
            if facts is not None and not _matches(row, facts, source):
                raise ValueError("复盘建议与原局不符")
