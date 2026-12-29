"""Workspace-owned R2 records. AP1 retains the only receipt for a share attempt."""
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
import re
import sqlite3

import ap_jobs
import away_contract as wire
from ab6_store import digest
from away_contract import Fault, check, integer
from board import encode
from db_writes import require_one

# Keep the exact SQLite definitions as the restore allowlist. A partial upgrade
# cannot silently turn an old paid attempt into new work.
SCHEMA = {
    "away_meta": """CREATE TABLE away_meta(
        id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL CHECK(version=1),
        rev INTEGER NOT NULL CHECK(rev>0), mode TEXT NOT NULL CHECK(mode IN ('off','paused','active')),
        settings TEXT NOT NULL, cursor TEXT NOT NULL, watermark INTEGER NOT NULL CHECK(watermark>=0),
        prefer TEXT NOT NULL CHECK(prefer IN ('ap','g')))""",
    "away_mutes": "CREATE TABLE away_mutes(member TEXT NOT NULL PRIMARY KEY)",
    "away_roles": """CREATE TABLE away_roles(
        member TEXT NOT NULL PRIMARY KEY, revision INTEGER NOT NULL CHECK(revision>0))""",
    "away_jobs": """CREATE TABLE away_jobs(
        job INTEGER PRIMARY KEY REFERENCES ap_job_tasks(id),
        due INTEGER NOT NULL, expires INTEGER NOT NULL CHECK(expires>due),
        defers INTEGER NOT NULL CHECK(defers BETWEEN 0 AND 3),
        goals INTEGER NOT NULL CHECK(goals IN (0,1)))""",
    "away_due": "CREATE INDEX away_due ON away_jobs(due,job)",
    "away_requests": """CREATE TABLE away_requests(
        request_id TEXT NOT NULL PRIMARY KEY, action TEXT NOT NULL, fingerprint TEXT NOT NULL,
        target INTEGER NOT NULL CHECK(target>=0), checksum TEXT NOT NULL)""",
    "away_intents": """CREATE TABLE away_intents(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_key TEXT NOT NULL UNIQUE, proof TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('host_chat','host_lobby','agent_goal','ap1')),
        organizer TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>0), state TEXT NOT NULL,
        phase TEXT NOT NULL, stamp TEXT NOT NULL,
        due INTEGER NOT NULL CHECK(due>=0), expires INTEGER NOT NULL,
        defers INTEGER NOT NULL CHECK(defers BETWEEN 0 AND 3),
        paused INTEGER NOT NULL CHECK(paused IN (0,1)), reason TEXT NOT NULL,
        revoking INTEGER NOT NULL DEFAULT 0 CHECK(revoking IN (0,1)),
        room INTEGER UNIQUE REFERENCES wolf_rooms(id),
        game_calls INTEGER NOT NULL DEFAULT 0 CHECK(game_calls BETWEEN 0 AND 500),
        released INTEGER NOT NULL DEFAULT 0 CHECK(released IN (0,1)),
        CHECK((room IS NOT NULL)=(phase='opened')))""",
    "away_lobby": """CREATE TABLE away_lobby(
        intent INTEGER PRIMARY KEY REFERENCES away_intents(id),
        original TEXT NOT NULL, stamp TEXT NOT NULL)""",
    "away_tickets": """CREATE TABLE away_tickets(
        invite INTEGER PRIMARY KEY REFERENCES ap_action_drafts(id),
        revision INTEGER NOT NULL CHECK(revision>0),
        intent INTEGER NOT NULL UNIQUE REFERENCES away_intents(id))""",
    "away_pending": "CREATE INDEX away_pending ON away_intents(paused,phase,due)",
    "away_attempts": """CREATE TABLE away_attempts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, intent INTEGER NOT NULL REFERENCES away_intents(id),
        revision INTEGER NOT NULL CHECK(revision>0), member TEXT NOT NULL,
        stage TEXT NOT NULL CHECK(stage IN ('organize','invitee')),
        day TEXT NOT NULL, started INTEGER NOT NULL CHECK(started>=0),
        state TEXT NOT NULL CHECK(state IN ('running','done','silent','failed','discarded','uncertain')),
        declined INTEGER NOT NULL DEFAULT 0 CHECK(declined IN (0,1)),
        consent TEXT,
        total_tokens INTEGER CHECK(total_tokens>=0), elapsed_ms INTEGER CHECK(elapsed_ms>=0),
        UNIQUE(intent,revision))""",
    "away_day": "CREATE INDEX away_day ON away_attempts(day,member)",
    "away_single": """CREATE UNIQUE INDEX away_single ON away_attempts(state) WHERE state='running'""",
    "away_flight": """CREATE TABLE away_flight(
        id INTEGER PRIMARY KEY CHECK(id=1), ticket INTEGER NOT NULL CHECK(ticket<>0),
        expires INTEGER NOT NULL CHECK(expires>0))""",
    "away_baselines": """CREATE TABLE away_baselines(member TEXT NOT NULL PRIMARY KEY,
        state TEXT NOT NULL)""",
    "away_events": """CREATE TABLE away_events(
        member TEXT NOT NULL, event_key TEXT NOT NULL, expires INTEGER NOT NULL,
        event TEXT NOT NULL, item INTEGER, PRIMARY KEY(member,event_key))""",
    "away_goals": """CREATE TABLE away_goals(
        id INTEGER PRIMARY KEY AUTOINCREMENT, member TEXT NOT NULL, room INTEGER NOT NULL,
        memory_id INTEGER NOT NULL, source_rev INTEGER NOT NULL, expires INTEGER NOT NULL,
        state TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0 CHECK(used IN (0,1)),
        UNIQUE(member,room))""",
}
LIVE = ("organizing", "inviting", "ready")
ACTIVE = "phase IN ('organizing','inviting','ready')"


def present(c):
    actual = dict(c.execute("""SELECT name,sql FROM sqlite_master WHERE lower(name) GLOB 'away_*'
        OR (type='trigger' AND lower(tbl_name) GLOB 'away_*')"""))
    if not actual:
        return False
    check(actual == SCHEMA and [r[0] for r in c.execute("SELECT version FROM away_meta")] == [1], "storage")
    return True


def initialize(c):
    if not present(c):
        for sql in SCHEMA.values():
            c.execute(sql)
        require_one(c.execute("INSERT INTO away_meta VALUES(1,1,1,'off',?,?,0,'ap')",
                              (encode(wire.settings()), encode(dict(at=0, last=None, rev=1)))))
        return
    config(c)
    # Never redispatch a request with uncertain delivery, even on explicit
    # resume. An unsent turn can resume only with a new owner authorization.
    c.execute("UPDATE away_meta SET mode='paused',rev=rev+1 WHERE mode='active'")
    c.execute(f"""UPDATE away_intents SET paused=1,rev=rev+1,reason=CASE WHEN EXISTS (
        SELECT 1 FROM away_attempts a WHERE a.intent=away_intents.id AND a.state='running')
        THEN 'uncertain' ELSE 'restart' END WHERE {ACTIVE} AND paused=0""")
    interrupt(c)


def interrupt(c, target=None):
    clause = "" if target is None else " AND intent=?"
    args = () if target is None else (target,)
    c.execute("UPDATE away_attempts SET state='uncertain' WHERE state='running'"+clause, args)
    check(not c.execute("SELECT 1 FROM away_attempts WHERE state='running'"+clause, args).fetchone(), "storage")


@contextmanager
def inference_slot(db, *, timeout=0):
    """OS lock only. No record or private data in the zero-byte companion.

    As in model_access.writing, the lock follows process lifetime. Its single
    purpose is to prevent overlap if the UTC clock jumps during a paid call.
    All ownership, accounting and receipts remain in the workspace database.
    """
    path = Path(db).resolve()
    lock = path.with_name(path.name+".away.lock")
    check(not lock.is_symlink() and (not lock.exists() or lock.is_file() and lock.stat().st_nlink == 1),
          "storage")
    with closing(sqlite3.connect(lock, timeout=timeout)) as handle, handle:
        handle.execute("BEGIN IMMEDIATE")
        yield


def role_versions(c, members):
    if not members:
        return {}
    slots = ",".join("?" for _ in members)
    return dict(c.execute(f"SELECT member,revision FROM away_roles WHERE member IN ({slots})", tuple(members)))


def invalidate_roles(c, members):
    for m in members:
        require_one(c.execute("""INSERT INTO away_roles VALUES(?,1)
            ON CONFLICT(member) DO UPDATE SET revision=revision+1""", (m,)))


def lobby_message(c, ident):
    row = c.execute("SELECT original,stamp FROM away_lobby WHERE intent=?", (ident,)).fetchone()
    check(row and wire.text(row[0], 1000) and row[1] == digest([ident, row[0]]), "storage")
    return row[0]


def config(c):
    row = dict(c.execute("SELECT * FROM away_meta WHERE id=1").fetchone())
    for field in ("settings", "cursor"):
        row[field] = wire.loads(row[field])
    cursor = row["cursor"]
    check(wire.valid_settings(row["settings"]) and wire.fields(cursor, ("at", "last", "rev"))
          and integer(cursor["at"], 0, wire.MAX_TIME) and integer(cursor["rev"])
          and (cursor["last"] is None or wire.text(cursor["last"], 192)), "storage")
    return row


def muted(c, member):
    return bool(c.execute("""SELECT 1 FROM away_mutes WHERE member=?
        UNION ALL SELECT 1 FROM ap_feed_mutes WHERE member=?""", (member, member)).fetchone())


def _verified_request(row):
    key, action, fingerprint, target, checksum = row
    check(wire.request_id(key) and action in wire.CREATES + wire.CHANGES and integer(target, 0)
          and isinstance(fingerprint, str) and re.fullmatch("[0-9a-f]{64}", fingerprint) and (target > 0) == action.startswith("gathering.")
          and checksum == digest([key, action, fingerprint, target]), "storage")


def replay(c, command):
    row = c.execute("SELECT * FROM away_requests WHERE request_id=?", (command["request_id"],)).fetchone()
    if row is None:
        return None
    _verified_request(row)
    check(row["fingerprint"] == digest(command) and row["action"] == command["action"], "duplicate")
    return row["target"]


def remember(c, command, target=0):
    values = [command["request_id"], command["action"], digest(command), target]
    record = (*values, digest(values))
    _verified_request(record)
    require_one(c.execute("INSERT INTO away_requests VALUES(?,?,?,?,?)", record))


def state_check(state):
    required = ("intent", "rev", "roster_rev", "phase", "game", "roster", "accepted", "declined",
                "attempts", "room_id")
    check(wire.fields(state, required, ("detail",)), "storage")
    intent = wire.validate_intent(state["intent"])
    seats = intent["size"] - int(intent["host"])
    check(integer(state["rev"]) and integer(state["roster_rev"], 1, state["rev"])
          and state["phase"] in wire.PHASES and state["game"] in intent["games"]
          and integer(state["attempts"], 0, intent["call_limit"])
          and (state["room_id"] is None if state["phase"] != "opened" else integer(state["room_id"])),
          "storage")
    roster = state["roster"]
    check(wire.unique(roster, wire.member, 0, seats) and set(roster) <= set(intent["pool"])
          and wire.unique(state["accepted"], wire.member, 0, seats)
          and set(state["accepted"]) <= set(roster)
          and wire.unique(state["declined"], wire.member, 0, 16)
          and set(state["declined"]) <= set(intent["pool"]), "storage")
    if state["phase"] in LIVE + ("opened",):
        check(len(roster) == seats and intent["organizer"] in roster
              and not set(roster).intersection(state["declined"]), "storage")
    if state["phase"] in ("ready", "opened"):
        check(set(roster) == set(state["accepted"]) and state["attempts"] >= seats, "not_ready")
    return state


def stamp(state, proof, source_key, game_calls=0, released=0):
    return digest([state, proof, source_key, game_calls, released])


def decoded(row):
    check(row is not None, "stale")
    state = state_check(wire.loads(row["state"]))
    intent = state["intent"]
    check((row["id"], row["kind"], row["organizer"], row["phase"], row["room"], row["expires"])
          == (intent["id"], intent["source"]["kind"], intent["organizer"], state["phase"],
              state["room_id"], intent["expires"])
          and row["stamp"] == stamp(state, row["proof"], row["source_key"], row["game_calls"], row["released"])
          and integer(row["game_calls"], 0, intent["game_limit"])
          and (row["room"] is not None or not row["game_calls"])
          and (not row["released"] or row["game_calls"] == intent["game_limit"]), "storage")
    return state


def get(c, ident):
    check(integer(ident))
    row = c.execute("SELECT * FROM away_intents WHERE id=?", (ident,)).fetchone()
    return row, decoded(row)


def insert(c, state, key, proof):
    intent = state_check(state)["intent"]
    require_one(c.execute("""INSERT INTO away_intents
        (id,source_key,proof,kind,organizer,rev,state,phase,stamp,due,expires,defers,paused,reason)
        VALUES(?,?,?,?,?,1,?,?,?,?,?,0,0,'')""",
        (intent["id"], key, proof, intent["source"]["kind"], intent["organizer"], encode(state),
         state["phase"], stamp(state, proof, key), intent["created"], intent["expires"])))


def save(c, row, state, now, *, paused=False, reason=""):
    state_check(state)
    require_one(c.execute("""UPDATE away_intents SET rev=rev+1,state=?,phase=?,stamp=?,due=?,defers=0,
        paused=?,reason=?,room=?,revoking=? WHERE id=? AND rev=?""",
        (encode(state), state["phase"], stamp(state, row["proof"], row["source_key"]),
         now, int(paused), reason, state["room_id"],
         int(row["revoking"] and state["intent"]["policy"] == "auto"), row["id"], row["rev"])))
    if row["kind"] == "host_lobby" and state["phase"] not in ("organizing", "inviting"):
        c.execute("DELETE FROM away_lobby WHERE intent=?", (row["id"],))


def totals(c, day):
    """Independent attempts have no AP1 room slot. Count AP1 rows once, including failures."""
    return c.execute("""SELECT count(*),coalesce(sum(state='uncertain'),0) FROM (
          SELECT state FROM ap_job_tasks WHERE day=?
          UNION ALL SELECT state FROM away_attempts WHERE day=?)""", (day, day)).fetchone()


def spent(c, day, member):
    ap = c.execute("""SELECT count(*),count(*) FILTER (WHERE output_slot=1),
         count(*) FILTER (WHERE invited=1) FROM ap_job_tasks WHERE member=? AND day=?""",
         (member, day)).fetchone()
    # A ballot linked to an AP1 offer costs a call, but the offer itself
    # was already charged to the author's original AP1 receipt.
    other = c.execute("""SELECT count(*),count(DISTINCT a.intent)
        FILTER (WHERE a.stage='organize' AND i.kind!='ap1')
        FROM away_attempts a JOIN away_intents i ON i.id=a.intent
        WHERE a.member=? AND a.day=?""", (member, day)).fetchone()
    return ap[0]+other[0], ap[1], ap[2]+other[1]


def reserve(c, ticket, now, prefer):
    # Positive tickets reference ap_job_tasks. Negative ones reference away_attempts.
    require_one(c.execute("INSERT INTO away_flight VALUES(1,?,?)", (ticket, now+ap_jobs.TIMEOUT)))
    require_one(c.execute("UPDATE away_meta SET prefer=?,watermark=max(watermark,?)", (prefer, now)))


def release(c, ticket):
    c.execute("DELETE FROM away_flight WHERE ticket=?", (ticket,))


def valid_event(event):
    return (wire.fields(event, ("key", "kind", "at", "expires", "ref", "room", "intent", "audience", "actor"))
            and wire.text(event["key"], 192) and event["kind"] in wire.FEEDBACK
            and integer(event["at"], 0, wire.MAX_TIME)
            and integer(event["expires"], event["at"]+1, min(wire.MAX_TIME, event["at"]+7*wire.DAY))
            and wire.unique(event["audience"], wire.member, 1, 16) and event["actor"] in event["audience"]
            and (integer(event["intent"]) and event["room"] is None and event["ref"] is None
                 or event["intent"] is None and integer(event["room"]) and wire.reference(event["ref"])))


def valid_values(values):
    return wire.fields(values, wire.BASELINE) and all(
        integer(v, -100 if key == "mood" else 0, 100) for key, v in values.items())


def _validate_evidence(c):
    for row in c.execute("SELECT * FROM away_events"):
        event = wire.loads(row["event"])
        check(valid_event(event) and (row["member"], row["expires"], row["event_key"]) ==
              (event["actor"], event["expires"], event["key"]), "storage")
        if event["intent"]:
            check(row["item"] is None and c.execute("SELECT 1 FROM away_intents WHERE id=?",
                                                    (event["intent"],)).fetchone(), "storage")
        elif row["item"] is not None:
            check(c.execute("""SELECT 1 FROM ap_feed_items WHERE id=? AND author=?
                  AND memory_id=? AND source_rev=?""", (row["item"], event["actor"],
                  event["ref"]["memory_id"], event["ref"]["rev"])).fetchone(), "storage")
    for member, raw in c.execute("SELECT * FROM away_baselines"):
        from away_state import rebuild
        state = wire.loads(raw)
        # Baselines contain only time-derived values. Temporary effects
        # must be reconstructed from separate, reauthorizable receipts.
        rebuild(state, [], now=state["at"], enabled=False)
        check(state["member"] == member and state["base"] == state["values"]
              and state["effects"] == [] and not state.get("decline_dedup"), "storage")
    for row in c.execute("SELECT * FROM away_goals"):
        from away_goals import signal
        goal = wire.loads(row["state"])
        origin = goal["origin"]
        # Reuse E's pure snapshot validation, including its receipt history,
        # terminal phases, follow-up deadlines and formal pledge transitions.
        signal(goal, now=goal["at"])
        check(goal["member"] == row["member"] and row["expires"] == goal["expires"]
              and origin["room"] == row["room"]
              and origin["ref"] == dict(memory_id=row["memory_id"], rev=row["source_rev"]), "storage")
        for field, table in (("invite", "ap_action_drafts"), ("pledge", "ab6_pledges")):
            pointer = goal[field]
            if pointer is not None:
                check(wire.fields(pointer, ("id", "rev")) and all(integer(v) for v in pointer.values())
                      and c.execute(f"SELECT 1 FROM {table} WHERE id=? AND source_room=?",
                                    (pointer["id"], row["room"])).fetchone(), "storage")


def _validate_intent(c, row):
    from away_gathering import next_turn
    from away_intents import REASONS, source_key, verify_votes
    state = decoded(row)
    intent = state["intent"]
    # D checks the full ballot even for finished cards. Do not advance the
    # clock or authorize work when inspecting a backup.
    next_turn(state, now=intent["created"])
    check(row["reason"] in REASONS and row["rev"] >= state["rev"]
          and integer(row["due"], 0, wire.MAX_TIME) and row["source_key"] == source_key(
              intent["source"], intent["request_id"]) and re.fullmatch("[0-9a-f]{64}", row["proof"])
          and c.execute("""SELECT 1 FROM away_requests WHERE action='gathering.submit'
              AND request_id=? AND target=?""", (intent["request_id"], row["id"])).fetchone(), "storage")
    attempts = list(c.execute("SELECT * FROM away_attempts WHERE intent=? ORDER BY id", (row["id"],)))
    check(state["attempts"] <= len(attempts) <= min(intent["call_limit"], state["attempts"]+1), "storage")
    for a in attempts:
        day = date.fromisoformat(a["day"])
        check(day.isoformat() == a["day"] and abs(day.toordinal() - date(1970, 1, 1).toordinal()
              - a["started"] // wire.DAY) <= 1 and a["member"] in intent["pool"]
              and intent["created"] <= a["started"] < row["expires"]
              and (a["stage"] == "organize") == (a["member"] == row["organizer"])
              and integer(a["revision"], 1, row["rev"]) and (not a["declined"] or a["state"] == "done")
              and (a["consent"] is None or a["state"] == "done" and not a["declined"]
                   and re.fullmatch("[0-9a-f]{64}", a["consent"]))
              and all(a[k] is None or integer(a[k], 0) for k in ("elapsed_ms", "total_tokens"))
              and (a["state"] != "running" or row["phase"] in LIVE and not row["paused"]
                   and a["revision"] + row["revoking"] == row["rev"]), "storage")
    if row["kind"] == "host_lobby" and row["phase"] in ("organizing", "inviting"):
        lobby_message(c, row["id"])
    if row["kind"] == "agent_goal" and intent["source"]["ref"] is None:
        from away_group import verify as verify_opening
        verify_opening(c, intent)
    if row["kind"] == "ap1":
        source = intent["source"]
        check(c.execute("""SELECT 1 FROM away_tickets p JOIN ap_action_drafts d ON d.id=p.invite
              JOIN ap_action_requests r ON r.item_id=p.invite AND r.rev=p.revision
              WHERE p.intent=? AND p.revision=? AND r.action='invite.accept' AND d.source_room=?
              AND d.memory_id=? AND d.source_rev=? AND d.initiator=?""",
              (row["id"], source["rev"], source["room"], source["ref"]["memory_id"],
               source["ref"]["rev"], row["organizer"])).fetchone(), "storage")
    verify_votes(state, attempts)
    if row["room"]:
        check(c.execute("""SELECT 1 FROM wolf_rooms w JOIN ap_host_requests r ON w.id=r.room
              WHERE w.id=? AND r.operation='game.new' AND w.game_type=? AND w.size=? AND r.request_id=?""",
              (row["room"], state["game"], intent["size"], f"away:{row['id']}")).fetchone(), "storage")
        check(c.execute("SELECT 1 FROM away_requests WHERE target=? AND action='gathering.confirm'",
                        (row["id"],)).fetchone(), "storage")


def _validate(c, tables):
    if not present(c):
        return
    cfg = config(c)
    check(integer(cfg["rev"]) and integer(cfg["watermark"], 0, wire.MAX_TIME), "storage")
    if not {"ap_job_tasks", "wolf_rooms", "ap_host_requests"} <= tables:
        check(not any(c.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone()
                      for name, sql in SCHEMA.items() if name != "away_meta" and sql.startswith("CREATE TABLE")),
              "storage")
        return
    for member, in c.execute("SELECT member FROM away_mutes UNION SELECT member FROM away_roles"):
        check(wire.member(member), "storage")
    for row in c.execute("SELECT * FROM away_requests"):
        _verified_request(row)
    for row in c.execute("SELECT * FROM away_intents"):
        _validate_intent(c, row)
    check(not c.execute("""SELECT 1 FROM away_attempts a LEFT JOIN away_intents i ON i.id=a.intent
        WHERE i.id IS NULL UNION ALL SELECT 1 FROM away_jobs j LEFT JOIN ap_job_tasks t ON t.id=j.job
        WHERE t.id IS NULL OR j.due<0 OR j.expires>? UNION ALL SELECT 1 FROM away_requests r
        LEFT JOIN away_intents i ON i.id=r.target WHERE r.target<>0 AND i.id IS NULL
        UNION ALL SELECT 1 FROM away_lobby l LEFT JOIN away_intents i ON i.id=l.intent
        WHERE i.id IS NULL OR i.kind!='host_lobby' OR i.phase NOT IN ('organizing','inviting')
        UNION ALL SELECT 1 FROM away_tickets p LEFT JOIN away_intents i ON i.id=p.intent
        WHERE i.id IS NULL OR i.kind!='ap1'""", (wire.MAX_TIME,)).fetchone(), "storage")
    running = [r[0] for r in c.execute("""SELECT -id FROM away_attempts WHERE state='running'
        UNION ALL SELECT id FROM ap_job_tasks WHERE state='running'""")]
    flight = c.execute("SELECT ticket,expires FROM away_flight").fetchone()
    check(not running or flight and running == [flight[0]], "storage")
    if flight:
        ticket, expires = flight
        table = "away_attempts" if ticket < 0 else "ap_job_tasks"
        check(c.execute(f"""SELECT 1 FROM {table} WHERE id=? AND state IN ('uncertain','running')
              AND started=?""", (abs(ticket), expires-ap_jobs.TIMEOUT)).fetchone(), "storage")
    for day, in c.execute("SELECT DISTINCT day FROM away_attempts"):
        check(totals(c, day)[0] <= 20, "storage")
    _validate_evidence(c)


def validate(c, tables):
    """Read-only restore check. A database predating the entire schema is supported."""
    try:
        _validate(c, tables)
    except (ImportError, KeyError, IndexError, TypeError, OverflowError, ValueError, sqlite3.Error):
        raise Fault("storage") from None
