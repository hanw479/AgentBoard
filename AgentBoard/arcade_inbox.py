"""Read the owner's inbox in the caller's SQLite snapshot.

Search covers the full visible title and all visible bodies, using literal
Unicode casefolded substrings. No wildcard, nickname or model lookup. With no
timestamp index even a preview must compare (ts, id) across a thread. Ordinary
lists fetch the leading candidates in batches. A body search streams eligible
history and retains only summaries. Group roster validation also checks history.
"""
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import datetime
import hmac
from itertools import islice
import json
import re
import secrets
import sqlite3

from ab6_contract import Fault, fail, ok, positive
from board import encode, valid_member_id
from discussion import AUTO_TOPIC
import room_turns


# Only this process issues cursors. No persistent secret, cached body or grant.
_CURSOR_KEY = secrets.token_bytes(32)


def _cursor(scope, boundary):
    raw = boundary.to_bytes(8, "big")
    tag = hmac.digest(_CURSOR_KEY, raw + encode(scope).encode(), "sha256")
    return urlsafe_b64encode(raw + tag).decode("ascii")


def _boundary(payload):
    if "cursor" not in payload:
        return None
    token = payload["cursor"]
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{54}==", token):
        raise Fault()
    n = int.from_bytes(urlsafe_b64decode(token)[:8], "big")
    if not positive(n):
        raise Fault()
    return n


def _limit(payload, default, maximum):
    n = payload.get("limit", default)
    if type(n) is not int:
        raise Fault()
    if not 1 <= n <= maximum:
        raise Fault("limit")
    return n


def _participants(members, enabled):
    if not isinstance(members, list):
        raise Fault()
    if len(members) > 16:
        raise Fault("limit")
    if not all(map(valid_member_id, members)):
        raise Fault()
    participants = set(members)
    if len(participants) != len(members):
        raise Fault()
    if not participants <= enabled:
        raise Fault("forbidden")
    return participants


def _authorized(c, source, enabled, participants, key=None):
    """Resolve exact keys without asking Workspace.state or Discussion.latest."""
    if not enabled or source == "dm" or (source == "mine" and len(participants) > 1):
        return
    params = []
    if source == "mine":
        sql = "SELECT id,agent,title FROM conversations WHERE 1"
        if participants:
            sql += " AND agent=?"
            params.extend(participants)
    else:
        sql = """SELECT d.* FROM discussions d WHERE d.interview=0 AND NOT EXISTS
                 (SELECT 1 FROM discussion_interviews i WHERE i.topic=d.id)"""
    if key:
        sql += " AND id=?"
        params.append(key["id"])
    for row in c.execute(sql, params):
        n = row["id"]
        if not positive(n) or not isinstance(row["title"], str):
            continue
        identity = dict(source=source, id=n)
        if source == "mine":
            identity["member"] = row["agent"]
            members = [row["agent"]]
        else:
            try:
                members, mode = room_turns.checked_roster(c, n)
                if mode == "blind":
                    # Sealed answers normally never reach SQLite. Reject a
                    # damaged partial reveal, preserving complete prior runs.
                    room_turns.check_progress(c, row, members, mode)
            except ValueError:
                continue
        if (key is None or identity == key) and enabled.issuperset(members) and participants.issubset(members):
            yield dict(key=identity, members=members, title=row["title"], preview="", ts=None, last_id=None)


# Old private history need not have turn records or reply links. When a link
# exists, neither it nor the turn may point outside the authorized conversation.
_MINE = """
    SELECT m.chat AS thread,m.id,m.body,m.ts,m.reply_to,t.attempt,t.status,
           CASE WHEN m.role='user' THEN '我' ELSE a.agent END AS author
      FROM messages m JOIN conversations a ON a.id=m.chat
      LEFT JOIN messages q ON q.id=m.reply_to
      LEFT JOIN private_turns t ON t.message=coalesce(m.reply_to,m.id)
     WHERE m.role IN ('user','assistant')
       AND (m.reply_to IS NULL OR (m.role='assistant' AND q.chat=m.chat
            AND q.role='user' AND q.reply_to IS NULL AND q.id BETWEEN 1 AND m.id-1))
       AND (t.message IS NULL OR (t.agent=a.agent AND t.chat=m.chat
            AND (m.role='user' OR (m.reply_to IS NOT NULL AND t.status='completed'))))"""

_GROUP = """
    SELECT m.topic AS thread,m.id,m.body,m.ts,m.author
      FROM discussion_lines m WHERE 1"""


def _tool_payload(body, *, group=False):
    """Reject standalone model envelopes, not conversation about their fields."""
    raw = body.strip()
    fence = raw[:3] if raw.startswith(("```", "~~~")) else ""
    if fence:
        raw = raw[3:].lstrip()
        if raw[:4].lower() == "json":
            raw = raw[4:].lstrip()
    if not raw.startswith("{"):
        return False
    if group:
        # Some old rows have already lost a separate "done" line. Only
        # normalize its orphaned comma for detection, never for display.
        raw = re.sub(r",[ \t\r]*\n\s*}", "}", raw)
    try:
        value, end = json.JSONDecoder().raw_decode(raw)
    except (ValueError, RecursionError):
        return False
    # An echoed envelope may be followed by a fence or a standalone
    # turn marker. Ordinary discussion around a JSON example stays visible.
    tail = raw[end:].strip().removeprefix(fence).strip()
    if tail and (not group or room_turns.public_text(tail, True, free=True)):
        return False
    fields = value.keys()
    return (bool(fields & {"tool_calls", "function_call", "card_note", "impression_of", "impression"})
            or {"name", "arguments"} <= fields
            or {"text", "done"} <= fields or {"answer", "progress", "next_step"} <= fields)


def _body(row, source):
    body, ts = row["body"], row["ts"]
    if not (positive(row["id"]) and isinstance(ts, str) and len(ts) == 19
            and isinstance(body, str) and body.strip()):
        return None
    try:
        if datetime.fromisoformat(ts).isoformat(" ") != ts:
            return None
        if row["author"] == "我":
            return None if source == "group" and body == AUTO_TOPIC else body
        if source == "group":
            # Check before line cleanup can break a multiline JSON object,
            # and again below in case cleanup exposed a wrapped envelope.
            if _tool_payload(body, group=True):
                return None
            body = room_turns.public_text(body, False, free=True)
    except ValueError:
        return None
    return None if _tool_payload(body, group=source == "group") else body


def _visible(c, source, clause, params):
    """Callers supply fixed SQL and bind only already authorized thread IDs."""
    sql = _MINE if source == "mine" else _GROUP
    for row in c.execute(sql + " AND " + clause, params):
        body = _body(row, source)
        if body:
            yield row, body


def _summaries(c, source, threads, query=""):
    """Keep at most a batch of authorized candidates and one preview each."""
    by_id = {t["key"]["id"]: t for t in threads}
    matched = {n for n, t in by_id.items() if query in t["title"].casefold()}

    def collect(rows):
        for row, body in rows:
            n = row["thread"]
            thread = by_id[n]
            if n not in matched and query in body.casefold():
                matched.add(n)
            if thread["ts"] is None or (row["ts"], row["id"]) > (thread["ts"], thread["last_id"]):
                thread.update(ts=row["ts"], last_id=row["id"], preview=body[:120])

    if source == "mine":
        table, parent, fk = "messages", "conversations", "chat"
    else:
        table, parent, fk = "discussion_lines", "discussions", "topic"
    if matched:
        # Titles already matched (including an empty query). Order only keys
        # in SQLite and transfer one candidate per thread, not every body.
        roles = "AND l.role IN ('user','assistant')" if source == "mine" else ""
        marks = ",".join("?" for _ in matched)
        latest = f"""m.id IN (SELECT (SELECT l.id FROM {table} l WHERE l.{fk}=p.id {roles}
                     ORDER BY l.ts DESC,l.id DESC LIMIT 1) FROM {parent} p WHERE p.id IN ({marks}))"""
        collect(_visible(c, source, latest, tuple(matched)))
    # Remaining threads need a body search or a fallback after the leading
    # candidate was rejected (for example an old control or a foreign reply).
    missing = [n for n, t in by_id.items() if t["ts"] is None]
    if missing:
        marks = ",".join("?" for _ in missing)
        collect(_visible(c, source, f"m.{fk} IN ({marks})", missing))
    for n in matched:
        yield by_id[n]


def _list(c, payload, enabled):
    source = payload.get("source", "all")
    query = payload.get("q", "")
    if (payload.keys() - {"source", "participants", "q", "cursor", "limit"}
            or source not in ("all", "mine", "group", "dm") or not isinstance(query, str)):
        raise Fault()
    query = query.strip()
    if len(query) > 100:
        raise Fault("limit")
    try:
        query.encode()
    except UnicodeEncodeError:
        raise Fault() from None
    query = query.casefold()
    participants = _participants(payload.get("participants", []), enabled)
    limit = _limit(payload, 20, 50)
    boundary = _boundary(payload)
    threads = []
    for kind in (("mine", "group") if source == "all" else (source,)):
        allowed = _authorized(c, kind, enabled, participants)
        while batch := list(islice(allowed, 500)):
            threads.extend(_summaries(c, kind, batch, query))

    # Stable secondary order is preserved by the descending timestamp sort.
    threads.sort(key=lambda t: (t["key"]["source"], -t["key"]["id"]))
    threads.sort(key=lambda t: t["ts"] or "", reverse=True)
    scope = ["inbox.list", sorted(enabled), source, sorted(participants), query]

    def token(t):
        return _cursor([scope, t["key"], t["members"], t["ts"]], t["key"]["id"])

    start = 0
    if boundary is not None:
        for i, thread in enumerate(threads):
            if thread["key"]["id"] == boundary and hmac.compare_digest(token(thread), payload["cursor"]):
                start = i + 1
                break
        else:
            raise Fault("stale")
    items = threads[start:start+limit]
    more = start + limit < len(threads)
    return dict(items=items, next_cursor=token(items[-1]) if more else None, dm_available=False)


def _detail(c, payload, enabled):
    key = payload.get("key")
    if (payload.keys() - {"key", "cursor", "limit"} or not isinstance(key, dict)
            or not positive(key.get("id")) or key.get("source") not in ("mine", "group", "dm")):
        raise Fault()
    source = key["source"]
    mine = source == "mine"
    if key.keys() != ({"source", "id", "member"} if mine else {"source", "id"}):
        raise Fault()
    members = _participants([key["member"]] if mine else [], enabled)
    limit = _limit(payload, 40, 80)
    boundary = _boundary(payload)
    thread = next(_authorized(c, source, enabled, members, key), None)
    if thread is None:
        raise Fault("stale")
    scope = ["inbox.detail", sorted(enabled), thread["key"], thread["members"]]
    if boundary is not None and not hmac.compare_digest(_cursor(scope, boundary), payload["cursor"]):
        raise Fault("stale")

    fk = "chat" if mine else "topic"
    rows = _visible(c, source, f"m.{fk}=? AND m.id<=? ORDER BY m.id DESC", (key["id"], boundary or 2**53-1))
    if boundary is not None:
        edge = next(rows, None)
        if edge is None or edge[0]["id"] != boundary:
            raise Fault("stale")
    items, candidates = [], {}
    for row, body in islice(rows, limit):
        user = row["author"] == "我"
        line = dict(id=row["id"], author=row["author"], role="user" if user else "assistant",
                    body=body, ts=row["ts"], gather_rev=None)
        items.append(line)
        if user and not mine:
            line["gather_rev"] = 1
        elif user and row["status"] == "completed" and positive(row["attempt"]):
            candidates[row["id"]] = line
    cursor = _cursor(scope, items[-1]["id"]) if next(rows, None) is not None else None
    # One batched check for replies, including those on a newer page. A
    # revision is only a hint. away_intents.chat_source rechecks on submission.
    if candidates:
        marks = ",".join("?" for _ in candidates)
        replies = f"m.chat=? AND m.id>? AND m.reply_to IN ({marks})"
        for reply, _ in _visible(c, source, replies, (key["id"], min(candidates), *candidates)):
            candidates[reply["reply_to"]]["gather_rev"] = reply["attempt"]
    summary = next(_summaries(c, source, [thread]))
    return dict(thread=summary, items=items[::-1], next_cursor=cursor)


def handle(c, command, *, actor, enabled):
    """F owns the connection, transaction and permission recheck."""
    if actor != "我" or not isinstance(enabled, frozenset) or not all(map(valid_member_id, enabled)):
        return fail("forbidden")
    if (not isinstance(command, dict) or command.keys() != {"action", "payload"}
            or not isinstance(command["payload"], dict)):
        return fail("invalid")
    try:
        if command["action"] == "inbox.list":
            return ok(_list(c, command["payload"], enabled))
        if command["action"] == "inbox.detail":
            return ok(_detail(c, command["payload"], enabled))
        return fail("invalid")
    except Fault as exc:
        return fail(exc.code)
    except sqlite3.Error:
        return fail("storage")
