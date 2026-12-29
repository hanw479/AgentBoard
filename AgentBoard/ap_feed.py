"""AP1 local feed. Integration contract for the workspace host (S5).

* Startup, once under lock: initialize(c) creates ALL_TABLES and pauses existing
  automation. For backup/restore call validate(c[, ctx]) BEFORE initialize.
  Legacy workspaces without any S2 tables are valid. Give the validator a
  restore-bound ctx for live cross-checks. No commits, closes or executescript.
* Call on_ended(c, room_id) in the authoritative transition to ended. Call
  on_confirmed(c, ctx, ref) only on owner confirmation, on_revoked(c, old_ref)
  before forgetting/replacing a version and on_room_deleted(c, room_id) on
  removal of a room. Use the same outer write transaction as the source.
  No startup/history scan, GET or status request creates work.
* Bind ctx to the current transaction. actor is the trusted local human ID
  (normally 我), is_host must be True. method defaults to POST for internal
  calls. GET can only use READS. audience is an optional host-verified sequence
  of actual AI recipients, empty for owner inspection. An unlinked post then
  stays local. A linked post defaults to the authorized witnesses. An explicit
  smaller scope stays smaller. Every reply inherits its parent's exact scope.
* resolve(ref, audience_tuple) rechecks the confirmed game event and public
  settlement against the archive. Return {ref,room,round,game_type,body,
  witnesses} or deny (PermissionError, ValueError, LookupError or None).
  Only verified AI member IDs, whole-game wolf round 1, settled millions or
  beacon rounds. auto_eligible(room) must separately attest a normal ending
  with usable public results. Early endings may have valid saved rounds.
  card(member) returns None for unavailable members, else {rev,emojis} from
  the enabled workspace card. rev is an opaque positive int or short string.
  Optional propose(c, request) adapts invite.propose to S3 inside this
  transaction. See ap_jobs.step for model, clock, usage and lock ownership.
* handle(c, ctx, request): action, payload plus request_id for every mutation.
  Use BEGIN on reads and BEGIN IMMEDIATE on writes inside the workspace lock.
  Reject an unsuccessful on_confirmed receipt in the source transaction.
  Replays return only id/rev where applicable, plus replayed=True. A receipt
  never replays text or turns an old configuration back on.
  feed.list {before?,limit?}, feed.detail {id,before?,limit?}, newest first.
  feed.post {body} with optional top-level ref. feed.reply {parent_id,body}
  can repeat that ref. feed.like {id,liked}, feed.hide {id,hidden},
  feed.delete/read {id}, feed.mute {member,muted}. read marks just that item,
  not later comments. Root unread_count includes unseen visible AI replies.
  Supply expected_rev of the target for reply/like/hide/delete/read and of
  automation.status for configure/pause/resume. status takes optional room.
  configure accepts any of enabled,posts,comments,invites,room_limit,day_limit.
  pause and resume take {}. IDs/revs are positive safe integers, created is
  UTC seconds. Request IDs match the existing private turn alphabet. Uses
  the project's db_writes and SQLite (FILTER and json_each for scoped pages).
  today.known_tokens is the measured subtotal or null. today.unknown_tokens
  counts attempts with no total. Limits apply even when no usage is returned.
"""
import hashlib
import json
import re
import sqlite3

import ap_jobs as jobs
from ap_jobs import Fault, atomic, check, number, owner, rows
from board import valid_member_id
from db_writes import require_one

TABLES = {
    "ap_feed_ended": """(
        room INTEGER PRIMARY KEY CHECK(room>0),
        removed INTEGER NOT NULL DEFAULT 0 CHECK(removed IN (0,1)))""",
    "ap_feed_refs": """(
        memory_id INTEGER NOT NULL CHECK(memory_id>0), rev INTEGER NOT NULL CHECK(rev>0),
        room INTEGER NOT NULL CHECK(room>0), round_no INTEGER NOT NULL CHECK(round_no>0),
        game_type TEXT NOT NULL CHECK(game_type IN ('wolf','millions','beacon')),
        witnesses TEXT NOT NULL, proof TEXT NOT NULL, auto_scope TEXT,
        confirmed INTEGER CHECK(confirmed IN (0,1)),
        revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0,1)),
        CHECK((confirmed IS 1)=(auto_scope IS NOT NULL)),
        PRIMARY KEY(memory_id,rev))""",
    "ap_feed_items": """(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        root_id INTEGER REFERENCES ap_feed_items(id), parent_id INTEGER REFERENCES ap_feed_items(id),
        depth INTEGER NOT NULL CHECK(depth BETWEEN 0 AND 2),
        author TEXT NOT NULL, job_id INTEGER UNIQUE REFERENCES ap_job_tasks(id),
        body TEXT, emoji TEXT, created INTEGER NOT NULL,
        memory_id INTEGER, source_rev INTEGER, audience TEXT NOT NULL,
        rev INTEGER NOT NULL DEFAULT 1 CHECK(rev IN (1,2)),
        FOREIGN KEY(memory_id,source_rev) REFERENCES ap_feed_refs(memory_id,rev),
        CHECK((memory_id IS NULL)=(source_rev IS NULL)),
        CHECK((depth=0)=(parent_id IS NULL) AND (depth=0)=(root_id IS NULL)),
        CHECK((body IS NULL)=(rev=2)), CHECK(job_id IS NULL OR memory_id IS NOT NULL),
        CHECK(emoji IS NULL OR (body IS NOT NULL AND job_id IS NOT NULL)))""",
    "ap_feed_marks": """(
        item INTEGER NOT NULL REFERENCES ap_feed_items(id), actor TEXT NOT NULL,
        liked INTEGER NOT NULL DEFAULT 0 CHECK(liked IN (0,1)),
        hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)),
        seen INTEGER NOT NULL DEFAULT 0 CHECK(seen IN (0,1)),
        PRIMARY KEY(item,actor))""",
    "ap_feed_mutes": "(member TEXT NOT NULL PRIMARY KEY)",
    "ap_feed_requests": """(
        request_id TEXT NOT NULL PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
        signature TEXT NOT NULL, target INTEGER REFERENCES ap_feed_items(id), rev INTEGER)""",
}
INDEXES = {
    "ap_feed_page": "INDEX ap_feed_page ON ap_feed_items(root_id,id)",
    "ap_feed_origin": "INDEX ap_feed_origin ON ap_feed_refs(room)",
    "ap_feed_active": "UNIQUE INDEX ap_feed_active ON ap_feed_refs(memory_id) WHERE revoked=0",
    "ap_feed_receipt": "INDEX ap_feed_receipt ON ap_feed_requests(target,action)",
}
ALL_TABLES = tuple(TABLES) + tuple(jobs.TABLES)
READS = {"feed.list", "feed.detail", "automation.status"}
WRITES = {"feed.post", "feed.reply", "feed.like", "feed.hide", "feed.delete", "feed.mute",
          "feed.read", "automation.configure", "automation.pause", "automation.resume"}
_REQUEST = re.compile(r"[a-zA-Z0-9._:-]{1,128}")


def initialize(c):
    with atomic(c):
        for table, ddl in TABLES.items():
            c.execute(f"CREATE TABLE IF NOT EXISTS {table} {ddl}")
        for ddl in INDEXES.values():
            c.execute("CREATE " + ddl.replace("INDEX ", "INDEX IF NOT EXISTS ", 1))
        jobs.initialize(c)


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_encode(value).encode("ascii")).hexdigest()


def _ref(value):
    check(type(value) is dict and value.keys() == {"memory_id", "rev"})
    return {"memory_id": number(value["memory_id"]), "rev": number(value["rev"])}


def _reference(row):
    if row["memory_id"] is not None:
        return {"memory_id": row["memory_id"], "rev": row["source_rev"]}


def _member(value):
    check(valid_member_id(value))
    return value


def _audience(value):
    check(type(value) in (tuple, list) and len(value) <= 12)
    members = tuple(sorted(_member(v) for v in value))
    check(len(set(members)) == len(members))
    return members


def _viewers(ctx):
    return _audience(getattr(ctx, "audience", ()))


def _body(value, limit):
    check(isinstance(value, str) and 0 < len(value) <= limit and value.strip() and "\x00" not in value)
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise Fault("invalid") from None
    return value.strip()


def _resolve(ctx, ref, audience):
    """Authorize before projecting. No raw host dictionary leaves this function."""
    try:
        raw = ctx.resolve(dict(ref), audience)
        check(type(raw) is dict and _ref(raw["ref"]) == ref)
        check(raw.get("kind", "event") == "event" and raw.get("source", "game") == "game"
              and raw.get("writer", "user") == "user" and raw.get("confirmed", True) is True
              and raw.get("settled", True) is True)
        kind = raw["game_type"]
        turn = number(raw["round"])
        check(kind in ("beacon", "millions") or (kind == "wolf" and turn == 1))
        witnesses = _audience(raw["witnesses"])
        check(len(witnesses) >= 2)
        fact = dict(ref=ref, room=number(raw["room"]), round=turn, game_type=kind,
                    body=_body(raw["body"], 240), witnesses=witnesses)
    except PermissionError:
        raise Fault("forbidden") from None
    except (LookupError, ValueError, TypeError):
        raise Fault("stale") from None
    check(set(audience) <= set(witnesses), "forbidden")
    return fact


def _stored(c, ref):
    return rows(c, """SELECT * FROM ap_feed_refs WHERE memory_id=:memory_id AND rev=:rev""",
                ref).fetchone()


def _live(c, ctx, ref, audience):
    saved = _stored(c, ref)
    check(saved and not saved["revoked"], "stale")
    check(set(audience) <= set(_audience(json.loads(saved["witnesses"]))), "forbidden")
    fact = _resolve(ctx, ref, audience)
    check(saved["proof"] == _digest(fact) and saved["room"] == fact["room"]
          and saved["round_no"] == fact["round"] and saved["game_type"] == fact["game_type"]
          and saved["witnesses"] == _encode(fact["witnesses"]), "stale")
    return fact


def _track(c, ctx, ref):
    """Pin identity, audience and a change detector, never the memory text."""
    viewers = _viewers(ctx)
    saved = _stored(c, ref)
    if saved:
        _live(c, ctx, ref, viewers)
        return saved
    fact = _resolve(ctx, ref, viewers)
    check(not c.execute("SELECT 1 FROM ap_feed_ended WHERE room=? AND removed=1",
                        (fact["room"],)).fetchone(), "stale")
    previous = rows(c, """SELECT * FROM ap_feed_refs WHERE memory_id=?
                          ORDER BY rev DESC LIMIT 1""", (ref["memory_id"],)).fetchone()
    if previous:
        check(previous["rev"] < ref["rev"] and previous["room"] == fact["room"]
              and previous["round_no"] == fact["round"] and previous["game_type"] == fact["game_type"],
              "stale")
        on_revoked(c, dict(memory_id=ref["memory_id"], rev=previous["rev"]))
    require_one(c.execute("""INSERT INTO ap_feed_refs
        (memory_id,rev,room,round_no,game_type,witnesses,proof) VALUES(?,?,?,?,?,?,?)""",
        (ref["memory_id"], ref["rev"], fact["room"], fact["round"], fact["game_type"],
         _encode(fact["witnesses"]), _digest(fact))))
    return _stored(c, ref)


def on_ended(c, room_id):
    """Idempotent, no context or paid work in the game's authoritative save."""
    cursor = c.execute("""INSERT INTO ap_feed_ended(room) VALUES(?)
                          ON CONFLICT(room) DO NOTHING""", (number(room_id),))
    if not cursor.rowcount:
        check(c.execute("SELECT 1 FROM ap_feed_ended WHERE room=?", (room_id,)).fetchone(), "internal")
    return bool(cursor.rowcount)


def on_revoked(c, ref):
    """Tombstone an exact old version without refunding or touching independent posts."""
    key = _ref(ref)
    with atomic(c):
        c.execute("""UPDATE ap_feed_refs SET revoked=1 WHERE memory_id=:memory_id
                     AND rev=:rev AND revoked=0""", key)
        saved = _stored(c, key)
        check(not saved or saved["revoked"], "internal")
        jobs.cancel(c, "memory_id=:memory_id AND source_rev=:rev", key)


def on_room_deleted(c, room_id):
    with atomic(c):
        require_one(c.execute("""INSERT INTO ap_feed_ended(room,removed) VALUES(?,1)
            ON CONFLICT(room) DO UPDATE SET removed=1""", (number(room_id),)))
        c.execute("UPDATE ap_feed_refs SET revoked=1 WHERE room=?", (room_id,))
        check(not c.execute("SELECT 1 FROM ap_feed_refs WHERE room=? AND revoked=0 LIMIT 1",
                            (room_id,)).fetchone(), "internal")
        jobs.cancel(c, "room=?", (room_id,))


def _eligible(ctx, room):
    allowed = getattr(ctx, "auto_eligible", None)
    try:
        return callable(allowed) and allowed(room) is True
    except (LookupError, ValueError, PermissionError):
        return False


def on_confirmed(c, ctx, ref):
    """Return an AP1 receipt. Consume a new confirmation even in manual mode."""
    try:
        owner(ctx)
        check(getattr(ctx, "method", "POST") == "POST", "forbidden")
        ref = _ref(ref)
        with atomic(c):
            source = _track(c, ctx, ref)
            if source["confirmed"] is not None:
                return {"ok": True, "data": dict(scheduled=False, duplicate=True)}
            room = source["room"]
            ended = c.execute("SELECT 1 FROM ap_feed_ended WHERE room=? AND removed=0", (room,))
            eligible = bool(ended.fetchone() and _eligible(ctx, room))
            viewers = _viewers(ctx)
            scope = _encode(viewers) if viewers else source["witnesses"]
            # Saving verified owner history grants no delivery permission.
            # Only distribution needs every intended recipient to be live.
            if eligible and not viewers:
                _live(c, ctx, ref, _audience(json.loads(scope)))
            require_one(c.execute("""UPDATE ap_feed_refs SET confirmed=?, auto_scope=?
                WHERE memory_id=? AND rev=? AND confirmed IS NULL AND revoked=0""",
                (int(eligible), scope if eligible else None, ref["memory_id"], ref["rev"])))
            scheduled = eligible and jobs.queue(c, ref, room, ctx=ctx)
        return {"ok": True, "data": dict(scheduled=scheduled, duplicate=False)}
    except Exception as exc:
        return jobs.error(exc)


# At depth <= 2, these are all ancestors. Apply the same predicate to list,
# detail, unread/comment counts, reactions and both phases of model execution.
_VISIBLE = """i.body IS NOT NULL
    AND (i.depth=0 OR EXISTS(
        SELECT 1 FROM ap_feed_items p JOIN ap_feed_items r ON r.id=i.root_id
        WHERE p.id=i.parent_id AND p.depth=i.depth-1 AND r.depth=0
          AND coalesce(p.root_id,p.id)=r.id AND p.audience=i.audience AND r.audience=i.audience
          AND p.memory_id IS i.memory_id AND r.memory_id IS i.memory_id
          AND p.source_rev IS i.source_rev AND r.source_rev IS i.source_rev))
    AND NOT EXISTS(
    SELECT 1 FROM ap_feed_items a
    LEFT JOIN ap_feed_marks h ON h.item=a.id AND h.actor=:actor
    LEFT JOIN ap_feed_mutes u ON u.member=a.author AND a.job_id IS NOT NULL
    WHERE a.id IN (i.id,i.parent_id,i.root_id)
      AND (a.body IS NULL OR (h.hidden=1 AND a.id<>:unhide) OR u.member IS NOT NULL))
    AND (i.memory_id IS NULL OR EXISTS(
        SELECT 1 FROM ap_feed_refs r WHERE r.memory_id=i.memory_id
        AND r.rev=i.source_rev AND r.revoked=0))"""
_FROM = """ FROM ap_feed_items i
    LEFT JOIN ap_feed_marks m ON m.item=i.id AND m.actor=:actor WHERE """ + _VISIBLE
_SELECT = """SELECT i.*, coalesce(m.liked,0) liked,coalesce(m.seen,0) seen,
    (SELECT count(*) FROM ap_feed_marks l WHERE l.item=i.id AND l.liked=1) likes""" + _FROM


def _scope(ctx, item):
    scope = _audience(json.loads(item["audience"]))
    check(set(_viewers(ctx)) <= set(scope), "forbidden")
    return scope


def _authorize(c, ctx, item):
    scope = _scope(ctx, item)
    ref = _reference(item)
    if ref:
        _live(c, ctx, ref, scope)


def _local_item(c, ctx, item_id, *, unhide=False):
    """Check local visibility only. The caller must still authorize the live reference."""
    params = dict(actor=owner(ctx), id=number(item_id), unhide=item_id if unhide else 0)
    item = rows(c, _SELECT + " AND i.id=:id", params).fetchone()
    check(item, "stale")
    return item


def _item(c, ctx, item_id, *, unhide=False):
    item = _local_item(c, ctx, item_id, unhide=unhide)
    _authorize(c, ctx, item)
    return item


def _present(c, ctx, item):
    fields = ("id", "parent_id", "root_id", "depth", "author", "body", "emoji", "created", "rev", "likes")
    out = {k: item[k] for k in fields}
    if out["emoji"]:
        card = _card(ctx, item["author"])
        if not card or out["emoji"] not in card[1]:
            out["emoji"] = None
    generated = item["job_id"] is not None
    unseen = int(generated and not item["seen"])
    if not item["depth"]:
        count, unread = c.execute("""SELECT count(*), count(*) FILTER(
            WHERE i.job_id IS NOT NULL AND coalesce(m.seen,0)=0)""" + _FROM +
            " AND i.root_id=:root", dict(actor=ctx.actor, unhide=0, root=item["id"])).fetchone()
        out["comments"] = count
        unseen += unread
    out.update(generated=generated, ref=_reference(item), liked=bool(item["liked"]),
               unread=bool(unseen), unread_count=unseen)
    return out


def _page(c, ctx, action, payload):
    detail = action == "feed.detail"
    check(payload.keys() <= ({"id", "limit", "before"} if detail else {"limit", "before"}))
    limit = number(payload.get("limit", 20), 50)
    before = number(payload["before"]) if "before" in payload else jobs.MAX_ID + 1
    params = dict(actor=ctx.actor, unhide=0, before=before, fetch=limit + 1)
    result = {}
    if detail:
        root = _item(c, ctx, payload.get("id"))
        check(root["depth"] == 0)
        result["post"] = _present(c, ctx, root)
        params["root"] = root["id"]
        where = "i.root_id=:root"
    else:
        where = "i.root_id IS NULL"
        viewers = _viewers(ctx)
        if viewers:
            # Restrict the candidate set before LIMIT and cursor construction.
            # JSON strings preserve distinct IDs such as "01", "1" and "A".
            where += """ AND NOT EXISTS (SELECT value FROM json_each(:viewers)
                        EXCEPT SELECT value FROM json_each(i.audience))"""
            params["viewers"] = _encode(viewers)
        else:
            result["muted"] = [r[0] for r in c.execute("SELECT member FROM ap_feed_mutes ORDER BY member")]
    # Bound source resolutions too. A filtered page may be shorter than limit.
    cursor = rows(c, _SELECT + f" AND {where} AND i.id<:before ORDER BY i.id DESC LIMIT :fetch", params)
    page = cursor.fetchall()
    items = []
    authorized = set()  # One archive verification per distinct ref/scope in this read snapshot.
    for item in page[:limit]:
        key = item["memory_id"], item["source_rev"], item["audience"]
        try:
            if not detail and key not in authorized:
                _authorize(c, ctx, item)
                authorized.add(key)
        except Fault as exc:
            if exc.code in ("stale", "forbidden"):
                continue
            raise
        items.append(_present(c, ctx, item))
    result["comments" if detail else "items"] = items
    result["more"] = len(page) > limit
    result["before"] = page[limit - 1]["id"] if result["more"] else None
    return result


def _insert(c, ctx, author, body, audience, ref, parent=None, job_id=None, emoji=None):
    depth = parent["depth"] + 1 if parent else 0
    check(depth <= 2, "limit")
    parent_id = parent["id"] if parent else None
    root = (parent["root_id"] or parent_id) if parent else None
    key = (ref["memory_id"], ref["rev"]) if ref else (None, None)
    item = require_one(c.execute("""INSERT INTO ap_feed_items(root_id,parent_id,depth,author,
        job_id,body,emoji,created,memory_id,source_rev,audience) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (root, parent_id, depth, author, job_id, body, emoji, jobs.now(ctx), *key, _encode(audience))))
    if ref and depth < 2:
        source = _stored(c, ref)
        if (source["confirmed"] and set(audience) <= set(json.loads(source["auto_scope"]))
                and _eligible(ctx, source["room"])):
            jobs.queue(c, ref, source["room"], item.lastrowid, ctx=ctx)
    return item.lastrowid


def _speak(c, ctx, action, payload, expected, ref):
    parent = None
    scope = _viewers(ctx)
    if action == "feed.post":
        check(payload.keys() == {"body"} and (expected is None or (type(expected) is int and expected == 0)))
        if ref:
            source = _track(c, ctx, ref)
            if not scope:
                scope = _audience(json.loads(source["witnesses"]))
                _live(c, ctx, ref, scope)
    else:
        check(payload.keys() == {"body", "parent_id"})
        parent = _item(c, ctx, payload["parent_id"])
        check(number(expected) == parent["rev"], "conflict")
        check(ref is None or ref == _reference(parent), "forbidden")
        ref = _reference(parent)
        inherited = _scope(ctx, parent)
        check(not scope or scope == inherited, "forbidden")
        scope = inherited
    item = _insert(c, ctx, ctx.actor, _body(payload["body"], 1000), scope, ref, parent)
    return dict(id=item, rev=1)


def _mute(c, ctx, payload):
    check(payload.keys() == {"member", "muted"} and type(payload["muted"]) is bool)
    member = _member(payload["member"])
    if payload["muted"]:
        check(_card(ctx, member) is not None, "stale")
        c.execute("INSERT INTO ap_feed_mutes VALUES(?) ON CONFLICT(member) DO NOTHING", (member,))
        jobs.cancel(c, """member=? OR parent_id IN (SELECT p.id FROM ap_feed_items p
            JOIN ap_feed_items a ON a.id IN (p.id,p.parent_id,p.root_id)
            WHERE a.author=? AND a.job_id IS NOT NULL)""", (member, member))
    else:
        c.execute("DELETE FROM ap_feed_mutes WHERE member=?", (member,))
    muted = c.execute("SELECT 1 FROM ap_feed_mutes WHERE member=?", (member,)).fetchone()
    check(bool(muted) == payload["muted"], "internal")
    return {}


def _react(c, ctx, action, payload, expected):
    flag = {"feed.like": "liked", "feed.hide": "hidden"}.get(action)
    check(payload.keys() == ({"id", flag} if flag else {"id"}))
    if flag:
        check(type(payload[flag]) is bool)
    item_id = number(payload["id"])
    item = _item(c, ctx, item_id, unhide=action == "feed.hide")
    check(number(expected) == item["rev"], "conflict")
    rev = item["rev"]
    if action == "feed.delete":
        check(item["job_id"] is not None or item["author"] == ctx.actor, "forbidden")
        require_one(c.execute("""UPDATE ap_feed_items SET body=NULL,emoji=NULL,rev=rev+1
            WHERE id=? AND rev=? AND body IS NOT NULL""", (item_id, expected)))
        rev += 1
    else:
        column = flag or "seen"
        value = int(payload[flag]) if flag else 1
        require_one(c.execute(f"""INSERT INTO ap_feed_marks(item,actor,{column}) VALUES(?,?,?)
            ON CONFLICT(item,actor) DO UPDATE SET {column}=excluded.{column}""",
            (item_id, ctx.actor, value)))
    if action == "feed.delete" or (action == "feed.hide" and payload["hidden"]):
        jobs.cancel(c, """parent_id IN (SELECT id FROM ap_feed_items
                    WHERE id=? OR parent_id=? OR root_id=?)""", (item_id,) * 3)
    return dict(id=item_id, rev=rev)


def _write(c, ctx, request, action, payload):
    key = request.get("request_id")
    check(type(key) is str and _REQUEST.fullmatch(key))
    signature = _digest([request, ctx.actor, _viewers(ctx)])
    existing = rows(c, "SELECT * FROM ap_feed_requests WHERE request_id=?", (key,)).fetchone()
    if existing:
        check(existing["actor"] == ctx.actor, "forbidden")
        check(existing["signature"] == signature and existing["action"] == action, "duplicate")
        data = {"replayed": True}
        if existing["target"] is not None:
            data["id"] = existing["target"]
        if existing["rev"] is not None:
            data["rev"] = existing["rev"]
        return data
    expected = request.get("expected_rev")
    if action in ("feed.post", "feed.reply"):
        ref = _ref(request["ref"]) if "ref" in request else None
        result = _speak(c, ctx, action, payload, expected, ref)
    else:
        check("ref" not in request)
        if action.startswith("automation."):
            result = jobs.configure(c, action, payload, expected)
        elif action == "feed.mute":
            check(expected is None)
            result = _mute(c, ctx, payload)
        else:
            result = _react(c, ctx, action, payload, expected)
    require_one(c.execute("""INSERT INTO ap_feed_requests
        (request_id,actor,action,signature,target,rev) VALUES(?,?,?,?,?,?)""",
        (key, ctx.actor, action, signature, result.get("id"), result.get("rev"))))
    return dict(result, replayed=False)


def handle(c, ctx, request):
    """Only the three READS are side effect free. All errors are public codes."""
    try:
        owner(ctx)
        check(type(request) is dict and request.keys() <=
              {"action", "payload", "request_id", "expected_rev", "ref"})
        action, payload = request.get("action"), request.get("payload", {})
        check(type(action) is str and action in READS | WRITES and type(payload) is dict)
        if action in READS:
            check(request.keys() <= {"action", "payload", "request_id"})
            data = (jobs.status(c, ctx, payload) if action == "automation.status"
                    else _page(c, ctx, action, payload))
        else:
            check(getattr(ctx, "method", "POST") == "POST", "forbidden")
            with atomic(c):
                data = _write(c, ctx, request, action, payload)
        return {"ok": True, "data": data}
    except Exception as exc:
        return jobs.error(exc)


def _card(ctx, member):
    get = getattr(ctx, "card", None)
    if not callable(get):
        return None
    try:
        card = get(member)
    except (ValueError, LookupError, PermissionError):
        return None
    if type(card) is not dict:
        return None
    rev, allowed = card.get("rev"), card.get("emojis", ())
    if not ((type(rev) is int and 0 < rev <= jobs.MAX_ID) or
            (type(rev) is str and 0 < len(rev) <= 128 and rev.isprintable())):
        return None
    if not isinstance(allowed, (tuple, list, set, frozenset)):
        return None
    return rev, [e for e in jobs.EMOJIS if e in allowed]


def candidates(c, ctx, job, *, selected=None):
    """Verify one shared source once. R2 may narrow this to the claimed author."""
    ref = _reference(job)
    source = _stored(c, ref)
    check(source and source["confirmed"] and not source["revoked"] and source["room"] == job["room"],
          "stale")
    check(c.execute("SELECT 1 FROM ap_feed_ended WHERE room=? AND removed=0",
                    (job["room"],)).fetchone() and _eligible(ctx, job["room"]), "stale")
    parent = None
    scope = _audience(json.loads(source["auto_scope"]))
    if job["parent_id"] is not None:
        parent = _local_item(c, ctx, job["parent_id"])
        check(parent["depth"] < 2 and _reference(parent) == ref, "stale")
        parent_scope = _scope(ctx, parent)
        check(set(parent_scope) <= set(scope), "forbidden")
        scope = parent_scope
    viewers = _viewers(ctx)
    check(scope and (not viewers or viewers == scope), "forbidden")
    fact = _live(c, ctx, ref, scope)
    # Selection is local. The card may share a provider/model with another
    # witness. The member ID, not a connector or player seat, owns the text.
    offset = (fact["room"] + fact["round"] - 1) % len(scope)
    plan = dict(kind="reply" if parent else "post",
                fact={k: fact[k] for k in ("room", "round", "game_type", "body")})
    stamp = getattr(ctx, "scope_revision", None)
    if callable(stamp):
        # Includes the author whose public name may appear in a reply prompt.
        # This version is a dispatch guard and never part of the prompt.
        plan["scope_rev"] = stamp(scope)
    if parent:
        plan["parent"] = dict(author=parent["author"], body=parent["body"][:240])
    for member in scope[offset:] + scope[:offset]:
        if selected is not None and member != selected or parent and member == parent["author"]:
            continue
        if c.execute("SELECT 1 FROM ap_feed_mutes WHERE member=?", (member,)).fetchone():
            continue
        card = _card(ctx, member)
        if card is not None:
            yield dict(plan, member=member, card_rev=card[0], emojis=card[1]), scope


def prepare(c, ctx, job, *, selected=None):
    # The original AP1 offset remains authoritative unless R2 actually chose a member.
    result = next(candidates(c, ctx, job, selected=selected), None)
    check(result is not None, "unavailable")
    return result


def publish(c, ctx, job, body, emoji):
    """Only ap_jobs calls this after its conditional receipt transition."""
    ref = _reference(job)
    parent = _item(c, ctx, job["parent_id"]) if job["parent_id"] else None
    scope = parent["audience"] if parent else _stored(c, ref)["auto_scope"]
    audience = _audience(json.loads(scope))
    return _insert(c, ctx, job["member"], body, audience, ref, parent, job["id"], emoji)


def _schema(c):
    # S2 owns this entire namespace. Exact DDL also checks affinities, binary
    # comparison, partial unique indexes, CHECKs, FKs and non-reusable IDs.
    actual = {name: sql for name, sql in c.execute("""SELECT name,sql FROM sqlite_master
        WHERE lower(name) GLOB 'ap_feed_*' OR lower(name) GLOB 'ap_job_*'
          OR (type='trigger' AND (lower(tbl_name) GLOB 'ap_feed_*'
              OR lower(tbl_name) GLOB 'ap_job_*'))""")}
    if not actual:
        return False
    expected = {name: f"CREATE TABLE {name} {ddl}"
                for name, ddl in {**TABLES, **jobs.TABLES}.items()}
    expected.update({name: f"CREATE {ddl}" for name, ddl in {**INDEXES, **jobs.INDEXES}.items()})
    check(actual.keys() == expected.keys())
    for name, ddl in expected.items():
        check(actual[name] and actual[name].split() == ddl.split())
    for name in ALL_TABLES:
        check(not c.execute(f"PRAGMA foreign_key_check({name})").fetchone())
        check(c.execute(f"PRAGMA quick_check({name})").fetchone()[0] == "ok")
    return True


def _saved_scope(row, field="audience"):
    audience = _audience(json.loads(row[field]))
    check(row[field] == _encode(audience))
    return audience


def _validate_refs(c, ctx):
    for room, in c.execute("SELECT room FROM ap_feed_ended"):
        number(room)
    for r in rows(c, """SELECT r.*,e.removed FROM ap_feed_refs r
                        LEFT JOIN ap_feed_ended e ON e.room=r.room"""):
        ref = _ref(dict(memory_id=r["memory_id"], rev=r["rev"]))
        number(r["room"])
        number(r["round_no"])
        check(r["game_type"] != "wolf" or r["round_no"] == 1)
        check(re.fullmatch("[a-f0-9]{64}", r["proof"]))
        check(not r["confirmed"] or r["removed"] is not None)
        check(not r["removed"] or r["revoked"])
        witnesses = _saved_scope(r, "witnesses")
        check(len(witnesses) >= 2)
        scope = _saved_scope(r, "auto_scope") if r["confirmed"] else witnesses
        check(scope and set(scope) <= set(witnesses))
        if ctx is not None and not r["revoked"]:
            _live(c, ctx, ref, scope)
    check(not c.execute("""SELECT 1 FROM ap_feed_refs a JOIN ap_feed_refs b
        ON a.memory_id=b.memory_id AND a.rev<b.rev WHERE a.revoked=0 OR a.room<>b.room
        OR a.round_no<>b.round_no OR a.game_type<>b.game_type LIMIT 1""").fetchone())


def _validate_items(c):
    for item in rows(c, """SELECT i.*,r.witnesses authorized,r.auto_scope FROM ap_feed_items i
                           LEFT JOIN ap_feed_refs r ON i.memory_id=r.memory_id AND i.source_rev=r.rev"""):
        number(item["id"])
        check(type(item["created"]) is int and 0 <= item["created"] < 253402214400)
        scope = _saved_scope(item)
        if item["authorized"] is not None:
            check(scope and set(scope) <= set(json.loads(item["authorized"])))
        if item["job_id"] is not None:
            check(_member(item["author"]) in scope and set(scope) <= set(json.loads(item["auto_scope"])))
            if not item["depth"]:
                check(item["audience"] == item["auto_scope"])
        if item["emoji"] is not None:
            check(item["emoji"] in jobs.EMOJIS)
        if item["body"] is not None:
            check(_body(item["body"], 240 if item["job_id"] else 1000) == item["body"])
    check(not c.execute("""SELECT 1 FROM ap_feed_items i JOIN ap_feed_items p ON p.id=i.parent_id
        WHERE p.id>=i.id OR i.depth<>p.depth+1 OR i.root_id<>coalesce(p.root_id,p.id)
        OR i.audience<>p.audience OR i.memory_id IS NOT p.memory_id
        OR i.source_rev IS NOT p.source_rev LIMIT 1""").fetchone())
    check(not c.execute("""SELECT 1 FROM ap_feed_items i WHERE job_id IS NULL AND NOT EXISTS(
        SELECT 1 FROM ap_feed_requests r WHERE r.target=i.id AND r.actor=i.author
          AND r.action=CASE WHEN i.depth=0 THEN 'feed.post' ELSE 'feed.reply' END) LIMIT 1""").fetchone())
    for member, in c.execute("SELECT member FROM ap_feed_mutes"):
        _member(member)
    cfg = jobs.config(c)
    check(cfg)
    for r in rows(c, "SELECT * FROM ap_feed_requests"):
        check(_REQUEST.fullmatch(r["request_id"]) and r["action"] in WRITES
              and re.fullmatch("[a-f0-9]{64}", r["signature"]))
        if r["action"] == "feed.mute":
            check(r["target"] is None and r["rev"] is None)
        elif r["action"].startswith("automation."):
            check(r["target"] is None and number(r["rev"]) <= cfg["rev"])
        else:
            check(number(r["target"]) and r["rev"] == (2 if r["action"] == "feed.delete" else 1))
    for actor, in c.execute("""SELECT actor FROM ap_feed_marks UNION SELECT actor FROM ap_feed_requests"""):
        check(isinstance(actor, str) and 0 < len(actor) <= 128 and actor == actor.strip()
              and actor.isprintable())


def validate(c, ctx=None):
    """Read only. Raise ValueError for a partial, corrupt or unauthorized S2 backup."""
    try:
        if not _schema(c):
            return
        if ctx is not None:
            owner(ctx)
        _validate_refs(c, ctx)
        _validate_items(c)
        jobs.validate(c)
    except (ValueError, TypeError, KeyError, IndexError, sqlite3.Error, OverflowError) as exc:
        raise ValueError("朋友圈、自动任务或来源校验失败。") from exc
