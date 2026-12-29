"""Source-backed experiences and one-way impressions. The host verifies the source.

The caller owns the transaction. In particular a model's impression must be
committed together with its public speech, never with a discarded attempt.
"""
import json
import sqlite3
from datetime import datetime
from functools import lru_cache

from db_writes import require_one


_FIELDS = "id source origin_id origin_item kind owner peer writer body rev created updated".split()
TAG_NAMES = ("trust", "cooperation", "competition")
_OMITTED = object()


def initialize(c):
    # executescript would commit any transaction that the caller already opened.
    c.execute("""CREATE TABLE IF NOT EXISTS bond_memories(
        id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
        origin_id INTEGER NOT NULL, origin_item INTEGER NOT NULL,
        kind TEXT NOT NULL, owner TEXT NOT NULL, peer TEXT NOT NULL,
        writer TEXT NOT NULL, body TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
        created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        tags TEXT NOT NULL DEFAULT '{}',
        UNIQUE(source,origin_id,origin_item,kind,owner,peer))""")
    if not c.execute("SELECT 1 FROM pragma_table_info('bond_memories') WHERE name='tags'").fetchone():
        c.execute("ALTER TABLE bond_memories ADD COLUMN tags TEXT NOT NULL DEFAULT '{}'")
    c.execute("""CREATE TABLE IF NOT EXISTS bond_witnesses(
        memory INTEGER NOT NULL REFERENCES bond_memories(id) ON DELETE CASCADE,
        agent TEXT NOT NULL, position INTEGER NOT NULL,
        PRIMARY KEY(memory,agent), UNIQUE(memory,position))""")
    c.execute("CREATE INDEX IF NOT EXISTS bonds_by_agent ON bond_witnesses(agent,memory)")
    c.execute("""CREATE INDEX IF NOT EXISTS bonds_by_owner ON bond_memories(owner,id)
                 WHERE kind COLLATE BINARY='impression'""")


def _positive(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("经历编号或版本无效")
    return value


def _origin(source, origin):
    if source == "campaign":
        fields = ("campaign", "rev")
    elif source in ("room", "game"):
        fields = ("topic", "line") if source == "room" else ("room", "round")
    else:
        raise ValueError("经历来源无效")
    if not isinstance(origin, dict) or set(origin) != set(fields):
        raise ValueError("经历来源字段错误")
    return source, _positive(origin[fields[0]]), _positive(origin[fields[1]])


def _member(agent):
    if (not isinstance(agent, str) or not agent or agent != agent.strip()
            or agent == "我" or "\x00" in agent):
        raise ValueError("无效的成员编号")
    agent.encode("utf8")
    return agent


def _audience(members):
    if (not isinstance(members, (list, tuple)) or not 2 <= len(members) <= 12
            or len({_member(a) for a in members}) != len(members)):
        raise ValueError("需要 2 至 12 位不同的在场成员")


def _body(body):
    if not isinstance(body, str) or not 1 <= len(body.strip()) <= 240 or "\x00" in body:
        raise ValueError("经历或看法需要 1 至 240 个字符")
    body.encode("utf8")
    return body.strip()


def _check(kind, owner, peer, writer, witnesses):
    _audience(witnesses)
    if kind == "event" and owner == peer == "" and writer == "user":
        return
    if (kind == "impression" and owner in witnesses and peer in witnesses
            and owner != peer and writer in ("user", "agent")):
        return
    raise ValueError("共同经历或个人看法的成员与来源不符")


def _encode_tags(tags, kind, writer):
    if tags is _OMITTED:
        return "{}"
    if (kind != "impression" or writer != "user" or not isinstance(tags, dict)
            or any(k not in TAG_NAMES or type(v) is not int or v not in (-1, 1)
                   for k, v in tags.items())):
        raise ValueError("仅能为本人记录的看法选择有效方向")
    return json.dumps(tags, sort_keys=True, separators=(",", ":"))


def decode_tags(raw, kind, writer):
    """Accept only the stored canonical encoding, including unique, signed axes."""
    if raw == "{}":
        return {}
    if not isinstance(raw, str) or len(raw) > 64:
        raise ValueError("看法标签损坏")
    try:
        tags = json.loads(raw)
    except ValueError:
        raise ValueError("看法标签损坏") from None
    if _encode_tags(tags, kind, writer) != raw:
        raise ValueError("看法标签损坏")
    return tags


def _records(c, rows):
    """Read a bounded page of authorized records and its witnesses in one batch."""
    if not rows:
        return []
    participants = {r["id"]: [] for r in rows}
    marks = ",".join("?" for _ in participants)
    for memory, agent, position in c.execute(
            f"""SELECT memory,agent,position FROM bond_witnesses
                WHERE memory IN ({marks}) ORDER BY position""", tuple(participants)):
        if type(position) is not int or position != len(participants[memory]):
            raise ValueError("经历的在场成员顺序损坏")
        participants[memory].append(agent)
    entries = []
    for row in rows:
        # Only protocol fields belong in a response, even after a schema extension.
        r = {name: row[name] for name in _FIELDS}
        _positive(r["id"])
        _positive(r["rev"])
        room, item = r.pop("origin_id"), r.pop("origin_item")
        if r["source"] == "campaign":
            r["origin"] = dict(campaign=room, rev=item)
            if r["kind"] != "event" or r["rev"] != 1:
                raise ValueError("战役纪念只允许保留一次确认的共同经历")
        else:
            r["origin"] = (dict(topic=room, line=item) if r["source"] == "room"
                           else dict(room=room, round=item))
        _origin(r["source"], r["origin"])
        r["witnesses"] = participants[r["id"]]
        _check(r["kind"], r["owner"], r["peer"], r["writer"], r["witnesses"])
        # Old backups have no tags column.
        raw = row["tags"] if "tags" in row.keys() else "{}"
        if tags := decode_tags(raw, r["kind"], r["writer"]):
            r["tags"] = tags
        if _body(r["body"]) != r["body"] or not all(
                isinstance(r[k], str) and r[k] for k in ("created", "updated")):
            raise ValueError("经历记录损坏")
        if r["source"] == "game" and (r["writer"] != "user" or r["kind"] == "event" and r["rev"] != 1):
            raise ValueError("对局结算只能由房主按原文确认")
        entries.append(r)
    opinions = [r for r in entries if r["source"] == "game" and r["kind"] == "impression"]
    if opinions:
        _link_events(c, opinions)
    return entries


def _link_events(c, opinions):
    """A game opinion must still have its original, earlier, immutable event."""
    marks = ",".join("?" for _ in opinions)
    rows = c.execute(f"""SELECT DISTINCT e.* FROM bond_memories m JOIN bond_memories e
        ON e.source COLLATE BINARY='game' AND e.kind COLLATE BINARY='event'
        AND e.origin_id=m.origin_id AND e.origin_item=m.origin_item
        WHERE m.id IN ({marks})""", tuple(o["id"] for o in opinions)).fetchall()
    events = {(e["origin"]["room"], e["origin"]["round"]): e for e in _records(c, rows)}
    for opinion in opinions:
        o = opinion["origin"]
        event = events.get((o["room"], o["round"]))
        if not event or event["id"] >= opinion["id"] or event["witnesses"] != opinion["witnesses"]:
            raise ValueError("对局看法缺少当时确认的共同经历")
        opinion["ref"] = {"memory_id": event["id"], "rev": event["rev"]}


def get(c, id):
    """Fetch one record for a host-side scope check in the caller's transaction."""
    rows = c.execute("SELECT * FROM bond_memories WHERE id=?", (_positive(id),)).fetchall()
    if not rows:
        raise ValueError("这条经历或看法已不存在")
    return _records(c, rows)[0]


def for_source(c, source, origin):
    """Host only. Model inputs must use context() instead."""
    rows = c.execute("""SELECT * FROM bond_memories
                        WHERE source COLLATE BINARY=? AND origin_id=? AND origin_item=? ORDER BY id DESC""",
                     _origin(source, origin)).fetchall()
    return _records(c, rows)


def for_witness(c, agent, source, origin):
    """Host preview for a single selected witness, including only their own opinions."""
    _member(agent)
    rows = c.execute("""SELECT m.* FROM bond_memories m JOIN bond_witnesses w ON w.memory=m.id
                        WHERE m.source COLLATE BINARY=? AND m.origin_id=? AND m.origin_item=?
                        AND w.agent COLLATE BINARY=? AND (m.kind COLLATE BINARY='event'
                        OR (m.kind COLLATE BINARY='impression' AND m.owner COLLATE BINARY=?))
                        ORDER BY m.id DESC""", (*_origin(source, origin), agent, agent)).fetchall()
    return _records(c, rows)


def game_event(c, origin):
    """Read only the confirmed fact, regardless of how many opinions share this round."""
    rows = c.execute("""SELECT * FROM bond_memories WHERE source COLLATE BINARY=?
                        AND origin_id=? AND origin_item=? AND kind COLLATE BINARY='event'""",
                     _origin("game", origin)).fetchall()
    if len(rows) != 1:
        raise ValueError("这轮共同经历尚未确认或已变化，请刷新")
    return _records(c, rows)[0]


def save(c, *, kind, source, origin, witnesses, body, owner="", peer="", writer="user", tags=_OMITTED):
    _check(kind, owner, peer, writer, witnesses)
    key = (*_origin(source, origin), kind, owner, peer)
    body = _body(body)
    encoded = _encode_tags(tags, kind, writer)
    if source == "campaign":
        from ab6_campaign import evidence
        evidence(c, dict(origin=origin, kind=kind, writer=writer, rev=1, body=body, witnesses=list(witnesses)))
    if source == "game" and kind == "impression":
        if writer != "user" or game_event(c, origin)["witnesses"] != list(witnesses):
            raise ValueError("看法与已确认结算的在场成员不符")
    cursor = c.execute("""INSERT INTO bond_memories
                          (source,origin_id,origin_item,kind,owner,peer,writer,body,tags)
                          VALUES(?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(source,origin_id,origin_item,kind,owner,peer) DO NOTHING""",
                       (*key, writer, body, encoded))
    if cursor.rowcount == 0:
        # The conflict target may use a collation inherited from a restored DB.
        # A retry is only successful when the exact key already exists.
        existing = c.execute("""SELECT id FROM bond_memories WHERE source COLLATE BINARY=?
            AND origin_id=? AND origin_item=? AND kind COLLATE BINARY=?
            AND owner COLLATE BINARY=? AND peer COLLATE BINARY=?""", key).fetchone()
        if existing is None:
            raise sqlite3.IntegrityError("经历未写入")
        row = get(c, existing[0])
        if ((row["body"], row["writer"], set(row["witnesses"])) != (body, writer, set(witnesses))
                or row.get("tags", {}) != ({} if tags is _OMITTED else tags)):
            raise ValueError("该来源已有不同记录，请刷新后修订")
        return row
    for position, agent in enumerate(witnesses):
        require_one(c.execute("INSERT INTO bond_witnesses(memory,agent,position) VALUES(?,?,?)",
                              (cursor.lastrowid, agent, position)))
    return get(c, cursor.lastrowid)


def _changed(c, cursor, id, rev):
    if not cursor.rowcount and get(c, id)["rev"] != rev:
        raise ValueError("记录已更新，请刷新后重试")
    require_one(cursor)


def revise(c, id, rev, body, *, tags=_OMITTED):
    """A manual edit takes ownership, including edits of a model's observations."""
    row = get(c, id)
    if row["source"] in ("game", "campaign") and row["kind"] == "event":
        raise ValueError("公开结算由原局提供，可以遗忘，不能修改")
    encoded = _encode_tags(tags, row["kind"], "user")
    cursor = c.execute("""UPDATE bond_memories SET body=?,tags=?,writer='user',rev=rev+1,
                          updated=CURRENT_TIMESTAMP WHERE id=? AND rev=?""",
                       (_body(body), encoded, _positive(id), _positive(rev)))
    _changed(c, cursor, id, rev)
    return get(c, id)


def forget(c, id, rev):
    row = get(c, id)
    ids = [id]
    if row["source"] == "game" and row["kind"] == "event":
        ids.extend(r[0] for r in c.execute("""SELECT id FROM bond_memories
            WHERE source COLLATE BINARY=? AND origin_id=? AND origin_item=?
            AND kind COLLATE BINARY='impression'""", _origin("game", row["origin"])))
    cursor = c.execute("DELETE FROM bond_memories WHERE id=? AND rev=?", (_positive(id), _positive(rev)))
    _changed(c, cursor, id, rev)
    if row["source"] == "campaign":
        require_one(c.execute("DELETE FROM ab6_campaigns WHERE id=? AND rev=?",
                              (row["origin"]["campaign"], row["origin"]["rev"])))
    if row["source"] == "game" and c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ab6_pledges'").fetchone():
        # Some legacy callers have foreign_keys off.
        c.execute("DELETE FROM ab6_pledges WHERE memory_id=?", (id,))
    marks = ",".join("?" for _ in ids)
    if len(ids) > 1:
        deleted = c.execute(f"DELETE FROM bond_memories WHERE id IN ({marks})", ids)
        if deleted.rowcount != len(ids) - 1:
            raise sqlite3.IntegrityError("对局看法未移除")
    # Workspace connections may not have foreign_keys enabled.
    c.execute(f"DELETE FROM bond_witnesses WHERE memory IN ({marks})", ids)
    if c.execute(f"SELECT 1 FROM bond_witnesses WHERE memory IN ({marks})", ids).fetchone():
        raise sqlite3.IntegrityError("在场成员记录未移除")
    return {"id": id, "rev": rev + 1, "deleted": True}


def history(c, agent, *, peer=None, before=None, limit=30, profiles=None):
    """Newest creation first. Editing a record does not disturb pagination."""
    _member(agent)
    if _positive(limit) > 100 or (peer is not None and _member(peer) == agent):
        raise ValueError("成员或页大小无效")
    query = """SELECT m.* FROM bond_witnesses w JOIN bond_memories m ON w.memory=m.id
               WHERE w.agent COLLATE BINARY=? AND (m.kind COLLATE BINARY='event'
               OR (m.kind COLLATE BINARY='impression' AND m.owner COLLATE BINARY=?))"""
    params = [agent, agent]
    if peer is not None:
        query += """ AND (m.kind COLLATE BINARY='event' OR m.peer COLLATE BINARY=?)
                     AND EXISTS (SELECT 1 FROM bond_witnesses p
                                 WHERE p.memory=m.id AND p.agent COLLATE BINARY=? LIMIT 1)"""
        params.extend((peer, peer))
    if before is not None:
        query += " AND w.memory<?"
        params.append(_positive(before))
    cursor = c.execute(query + " ORDER BY w.memory DESC", params)
    items = []
    while len(items) <= limit and (batch := cursor.fetchmany(limit + 1 - len(items))):
        for item in _records(c, batch):
            if item["source"] == "campaign":
                from ab6_campaign import visible
                if not visible(c, item, profiles, (agent,)):
                    continue
            items.append(item)
    return {"items": items[:limit], "more": len(items) > limit}


def _source_check(c, profiles=None, audience=()):
    """Reuse verified rounds only within this read. A later commit must check again."""
    @lru_cache(maxsize=16)
    def rounds(room):
        from public_rounds import recorded_options
        try:
            return {r["round"]: r for r in recorded_options(c, room)}
        except ValueError:
            # A missing, damaged or unavailable game is not evidence for a model.
            return {}

    def valid(record):
        if record["source"] == "campaign":
            from ab6_campaign import visible
            return visible(c, record, profiles, audience)
        if record["source"] != "game":
            return True
        origin = record["origin"]
        fact = rounds(origin["room"]).get(origin["round"])
        if not fact or fact["witnesses"] != record["witnesses"]:
            return False
        # _link_events checked the exact earlier event and its ordered witnesses.
        event = record if record["kind"] == "event" else get(c, record["ref"]["memory_id"])
        return event["body"] == fact["body"]

    return valid


def context(c, agent, members=None, *, profiles=None, campaigns=True):
    """Bound each kind separately, after requiring that everyone present witnessed it."""
    _member(agent)
    others = []
    if members is not None:
        _audience(members)
        if agent not in members:
            raise ValueError("发言成员不在本群")
        others = [member for member in members if member != agent]
    query = """SELECT m.* FROM bond_witnesses w JOIN bond_memories m ON w.memory=m.id
               WHERE w.agent COLLATE BINARY=?"""
    # LIMIT 1 keeps older SQLite versions from materializing every peer's history.
    query += """ AND EXISTS (SELECT 1 FROM bond_witnesses p
                             WHERE p.memory=w.memory AND p.agent COLLATE BINARY=? LIMIT 1)""" * len(others)
    args = [agent, *others]
    if not campaigns or not others:
        query += " AND m.source<>'campaign'"
    valid = _source_check(c, profiles, members or ())

    def recent(sql, params):
        cursor = c.execute(sql + " ORDER BY w.memory DESC", params)
        items = []
        while len(items) < 3 and (batch := cursor.fetchmany(3 - len(items))):
            items.extend(record for record in _records(c, batch) if valid(record))
        return items

    rows = recent(query + " AND m.kind COLLATE BINARY='event'", args)
    query += " AND m.kind COLLATE BINARY='impression' AND m.owner COLLATE BINARY=?"
    args.append(agent)
    if others:
        query += " AND m.peer COLLATE BINARY IN (" + ",".join("?" for _ in others) + ")"
        args.extend(others)
    rows.extend(recent(query, args))
    return [{k: v for k, v in r.items() if k not in ("created", "updated", "tags", "ref")}
            for r in sorted(rows, key=lambda r: -r["id"])]


def copies(text, records, *, extra=None):
    """Guard against pasting a whole private observation into a broader channel."""
    if not isinstance(text, str):
        return False
    values = [r["body"] for r in records]
    if isinstance(extra, str) and extra.strip():
        values.append(extra.strip())
    # Short commonplace words in a longer sentence need not refer to a record.
    return any(text.strip() == value or len(value) >= 4 and value in text for value in values)


def current(c, records, *, profiles=None):
    """Check only the exact records used by a pending response, inside its transaction."""
    valid = _source_check(c, profiles)
    for record in records:
        if not isinstance(record, dict):
            return False
        try:
            _positive(record.get("rev"))
            stored = get(c, record.get("id"))
            if not valid(stored):
                return False
        except ValueError:
            return False
        if any(k not in stored or stored[k] != v for k, v in record.items()):
            return False
    return True


def _unique_keys(c, table):
    keys = set()
    for index in c.execute("SELECT name FROM pragma_index_list(?) WHERE [unique]=1 AND partial=0", (table,)):
        fields = c.execute("SELECT name,coll FROM pragma_index_xinfo(?) WHERE [key]=1 ORDER BY seqno",
                           (index[0],)).fetchall()
        if any(coll.upper() != "BINARY" for name, coll in fields):
            raise ValueError("经历资料索引无法精确区分成员")
        keys.add(tuple(name for name, coll in fields))
    return keys


def _check_columns(c, table, fields, integers):
    columns = {r["name"]: r["type"].upper() for r in c.execute("SELECT * FROM pragma_table_info(?)", (table,))}
    # A numeric-affinity column could silently turn distinct IDs like '01' and '1' into the same value.
    if any(columns.get(k) != ("INTEGER" if k in integers else "TEXT") for k in fields):
        raise ValueError("经历资料缺少必要字段或字段类型不正确")


def validate(c, profiles, verifier):
    """Check a backup without initializing or altering a legacy workspace."""
    tables = dict(c.execute("""SELECT name,sql FROM sqlite_master WHERE type IN ('table','view')
                               AND lower(name) IN ('bond_memories','bond_witnesses')"""))
    if not tables:
        return
    if set(tables) != {"bond_memories", "bond_witnesses"}:
        raise ValueError("经历资料表不完整")
    try:
        _check_columns(c, "bond_memories", _FIELDS, {"id", "origin_id", "origin_item", "rev"})
        tags = c.execute("""SELECT name,type,[notnull],dflt_value,hidden FROM pragma_table_xinfo('bond_memories')
                            WHERE lower(name)='tags'""").fetchone()
        if tags and tuple(tags) != ("tags", "TEXT", 1, "'{}'", 0):
            raise ValueError("看法标签字段不正确")
        _check_columns(c, "bond_witnesses", ("memory", "agent", "position"), {"memory", "position"})
        if ("AUTOINCREMENT" not in tables["bond_memories"].upper()
                or ("source", "origin_id", "origin_item", "kind", "owner", "peer")
                not in _unique_keys(c, "bond_memories")
                or not {("memory", "agent"), ("memory", "position")} <= _unique_keys(c, "bond_witnesses")):
            raise ValueError("经历资料缺少必要字段或唯一约束")
        references = {(r["table"], r["from"], r["to"], r["on_delete"])
                      for r in c.execute("PRAGMA foreign_key_list(bond_witnesses)")}
        if (("bond_memories", "memory", "id", "CASCADE") not in references
                or c.execute("PRAGMA foreign_key_check(bond_witnesses)").fetchone()):
            raise ValueError("经历的在场成员关联异常")
        cursor = c.execute("SELECT * FROM bond_memories ORDER BY id")
        while page := cursor.fetchmany(100):
            for row in _records(c, page):
                for field in ("created", "updated"):
                    if datetime.fromisoformat(row[field]).isoformat(" ") != row[field]:
                        raise ValueError("经历时间无效")
                if not all(a in profiles for a in row["witnesses"]) or verifier(row) is False:
                    raise ValueError("经历的来源或成员不符")
    except (sqlite3.Error, KeyError) as exc:
        raise ValueError("经历数据不完整或已损坏") from exc
