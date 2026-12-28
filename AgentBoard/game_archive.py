"""One versioned, offline reader for the referee and backup verifier."""
import json

from board import valid_member
import legacy_tables
from game_registry import GAMES
from game_checks import ArchiveError, RECOVERY, INVALID, _fields, _require, _seat


VERSION = 2
_RETIRED = frozenset(("instance", "instances", "persona", "lessons", "lesson", "lesson_status"))
# SQLite can contain undecodable TEXT. Fetch these fields as raw bytes so that
# one bad row cannot abort the entire room index before Python gets to inspect it.
ROOM_HEADER = """id,CASE WHEN typeof(size)='integer' THEN size END AS size,
    CAST(created AS BLOB) AS created,CAST(status AS BLOB) AS status,
    CAST(result AS BLOB) AS result,CAST(game_type AS BLOB) AS game_type"""
ROOM_COLUMNS = ROOM_HEADER + ",CAST(data AS BLOB) AS data"
LEGACY_COLUMNS = ROOM_COLUMNS.replace("CAST(game_type AS BLOB)", "'wolf'")


class MissingTableExtension(ArchiveError):
    """A structurally valid room still lacks a trusted instance mapping."""


_OLD_CARD_FIELDS = _RETIRED | {"_identity", "personas", "personality", "style", "voice_examples", "instructions"}


def retired_field(key):
    return isinstance(key, str) and key.casefold() in _OLD_CARD_FIELDS


def _game_data(value):
    """Historical cards can occur inside a ledger, an offer or an individual ranking."""
    if isinstance(value, dict):
        return {k: _game_data(v) for k, v in value.items() if not retired_field(k)}
    if isinstance(value, list):
        return [_game_data(row) for row in value]
    return value


def projected_table(data):
    """Drop historical extension fields from host, guest and model views, never from the save."""
    # Long logs have a separate field allowlist. Their text is opaque, including
    # words such as "style" or "lesson" that happen to occur in conversation.
    result = {k: v if k in ("logs", "history") else _game_data(v)
              for k, v in data.items() if not retired_field(k)}
    if "logs" in data:
        fields = {"ch", "channel", "author", "to", "text", "day", "period", "ts"}
        result["logs"] = [{k: v for k, v in line.items() if k in fields} for line in data["logs"]]
    if result.get("game_type") == "millions":
        from millions import ROLES

        def contract(row):
            return {k: row[k] for k in ("name", "pool", "bonus") if k in row}

        if "roles" in result:
            result["roles"] = {key: ROLES[key] for key in result["roles"] if key in ROLES}
        if "contract" in result:
            result["contract"] = contract(result["contract"])
        if "ledger" in result:
            result["ledger"] = [dict(row, contract=contract(row["contract"])) for row in result["ledger"]]
    return result


def repeated_controller(table):
    """A historical deal can be viewed even when one ID held multiple seats."""
    members = [p["agent"] for p in table.players if p.get("agent") is not None]
    return len(members) != len(set(members))


def unresolved_seats(table, profiles):
    """List unavailable controllers by seat only, without exposing names or archive fields."""
    missing = (legacy_tables.unverified_seats(table.players)
               if getattr(table, "snapshot_version", None) != VERSION else ())
    return tuple(p["id"] for p in table.players if p["agent"] is not None and (
        p["id"] in missing or not isinstance(profiles.get(p["agent"]), dict)
        or profiles[p["agent"]].get("enabled", True) is not True))


def _common(data, kind, version):
    current = version == VERSION
    if current:
        _require(type(data.get("social", False)) is bool and _RETIRED.isdisjoint(data))
    _fields(data, players=list, log=list, queue=list, status=str, rev=int, paused=bool,
            error=str, result=str, period=str)
    _require(data["rev"] > 0 and data["status"] in ("playing", "scoring", "ended"))
    _require(bool(data["queue"]) == (data["status"] != "ended"))
    _require(bool(data["result"]) == (data["status"] != "playing"))
    _require("summary" in data and (data["summary"] is None or isinstance(data["summary"], dict)))
    if version or kind != "wolf" or "turn_key" in data:
        _fields(data, turn_key=str)
        _require(data["turn_key"])
    size = len(data["players"])
    peers, instances = set(), set()
    unbound, unavailable, members = {}, [], set()
    for i, p in enumerate(data["players"], 1):
        _fields(p, id=int, name=str, alive=bool)
        _require(p["id"] == i and p["name"] and "agent" in p)
        agent, peer, key = p["agent"], p.get("peer"), p.get("instance", "")
        if agent is None:
            _require(peer is None or isinstance(peer, str) and peer)
            _require(peer not in peers)
            peers.add(peer)
        else:
            _require(isinstance(agent, str) and agent and peer is None)
        if current:
            _require(_RETIRED.isdisjoint(p) and p["name"].strip() and p["name"].isprintable())
            _require(peer is None or peer.strip())
            if agent is not None:
                _require(valid_member(agent, {}) and agent not in members)
                members.add(agent)
            continue
        _require(isinstance(key, str))
        if key:
            if not legacy_tables.owns_instance(kind, key, agent):
                family = legacy_tables.unbound_family(kind, key, agent)
                _require(family and unbound.setdefault(family, agent) == agent)
                unavailable.append(i)
            _require(key not in instances)
            instances.add(key)
    if version or kind != "wolf" or "minds" in data:
        _fields(data, minds=dict)
        _require(set(data["minds"]) == {str(i) for i in range(1, size + 1)})
        for seat, mind in data["minds"].items():
            _fields(mind, reads=list, note=str, day=int, period=str)
            if current:
                _require(set(mind) == {"reads", "note", "day", "period"})
            else:
                _fields(mind, lesson=str, persona=dict, lessons=list)
            targets = set()
            for read in mind["reads"]:
                _fields(read, target=int, suspicion=int, judgment=str)
                _seat(read["target"], size)
                _require(0 <= read["suspicion"] <= 100)
                if current:
                    _require(set(read) == {"target", "suspicion", "judgment"})
                    _require(read["target"] != int(seat) and read["target"] not in targets)
                    targets.add(read["target"])
    for item in data["log"]:
        _fields(item, ch=str, author=int, to=int, text=str, day=int, period=str)
        _seat(item["author"], size, zero=True)
        _seat(item["to"], size, zero=True)
        _require(item["ch"] in ("dm", "public", "audit", "wolves"))
        _require((item["ch"] == "dm") == bool(item["to"]))
    _require(len(set(unbound.values())) == len(unbound))
    return unavailable


def _require_extension(unavailable):
    if unavailable:
        seats = "、".join(map(str, unavailable))
        raise MissingTableExtension(f"第 {seats} 席缺少原有的本机扩展，请恢复扩展并重启服务。存档已保留。")


def load_table(data, *, expected_type=None):
    """Strictly distinguish unversioned, v1 and AP1 rooms without mutating the supplied archive."""
    try:
        _require(isinstance(data, dict))
        version = data.get("snapshot_version")
        if "snapshot_version" in data:
            _require(type(version) is int and version in (1, VERSION), "无法识别房间存档版本。")
        kind = data.get("game_type", "wolf" if version is None else None)
        _require(isinstance(kind, str) and kind in GAMES, "无法识别存档中的游戏类型。")
        _require(expected_type is None or expected_type == kind, "房间类型和存档不一致。")
        spec = GAMES[kind]
        # The engines use __dict__.update. Reject accidental method shadowing.
        _require(all(isinstance(k, str) and not k.startswith("__") and not hasattr(spec.engine, k) for k in data))
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf8")
        _require(isinstance(data.get("players"), list) and len(data["players"]) in spec.sizes)
        unavailable = _common(data, kind, version)
        table = spec.restore(data)
        if version == VERSION:
            table.social = data.get("social", False)
        else:
            vars(table).pop("social", None)
        table.view()
        if table.queue:
            table.prompt()
        # A broken room must not block another deal under the guise of a missing dependency.
        _require_extension(unavailable)
        return table
    except ArchiveError:
        raise
    except (KeyError, AttributeError, IndexError, TypeError, ValueError, ArithmeticError, RecursionError):
        raise ArchiveError(INVALID + RECOVERY) from None


def room_header(row):
    return {key: row[key].decode("utf8", errors="replace") if isinstance(row[key], bytes) else row[key]
            for key in ("id", "created", "size", "status", "result", "game_type")}


def _unique_keys(items):
    obj = dict(items)
    _require(len(obj) == len(items), "房间存档存在同名字段。")
    return obj


def read_room(row):
    try:
        data = json.loads(row["data"], object_pairs_hook=_unique_keys)
        row = room_header(row)
    except (ValueError, TypeError, RecursionError):
        raise ArchiveError("房间存档无法解析。" + RECOVERY) from None
    _require(isinstance(row["game_type"], str))
    _require(isinstance(data, dict) and isinstance(data.get("players"), list)
             and row["size"] == len(data["players"]) and row["status"] == data.get("status")
             and (row["result"] or "") == data.get("result"), "房间信息和存档不一致。")
    return load_table(data, expected_type=row["game_type"])


def dump_table(table):
    """Stamp only an actual save. Opening an old table is a read-only operation."""
    version = getattr(table, "snapshot_version", 1)
    _require(type(version) is int and version in (1, VERSION), "无法识别房间存档版本。")
    kind = getattr(table, "game_type", "wolf" if version == 1 else None)
    _require(isinstance(kind, str) and kind in GAMES and len(table.players) in GAMES[kind].sizes)
    _require_extension(_common(vars(table), kind, version))
    if version == 1:
        table.snapshot_version = 1
        table.game_type = kind
        vars(table).pop("social", None)
    return json.dumps(vars(table), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
