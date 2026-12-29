"""AB6 schema v1 and minimal, non-replayable-by-content workspace receipts."""
from hashlib import sha256
import json
import re

from ab6_contract import Fault, WRITES, positive
from db_writes import require_one

# As in AP1, these definitions are also the offline schema allowlist. No
# executescript: initialization belongs to the caller's write transaction.
_SCHEMA = {
    "ab6_meta": """CREATE TABLE ab6_meta(
        version INTEGER PRIMARY KEY CHECK(version=1))""",
    "ab6_requests": """CREATE TABLE ab6_requests(
        request_id TEXT NOT NULL PRIMARY KEY, action TEXT NOT NULL,
        fingerprint TEXT NOT NULL, target TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>0),
        checksum TEXT NOT NULL)""",
    "ab6_created": """CREATE UNIQUE INDEX ab6_created ON ab6_requests(action,target)
        WHERE action IN ('pledges.create','campaign_album.confirm')""",
    "ab6_campaigns": """CREATE TABLE ab6_campaigns(
        id INTEGER PRIMARY KEY AUTOINCREMENT, archive_id TEXT UNIQUE NOT NULL,
        rev INTEGER NOT NULL CHECK(rev>0), stamp TEXT NOT NULL,
        ruleset TEXT NOT NULL CHECK(ruleset IN ('classic','pf2e')),
        won INTEGER NOT NULL CHECK(won IN (0,1)), at INTEGER NOT NULL CHECK(at>=0),
        proof TEXT NOT NULL)""",
    "ab6_pledges": """CREATE TABLE ab6_pledges(
        id INTEGER PRIMARY KEY AUTOINCREMENT, rev INTEGER NOT NULL CHECK(rev BETWEEN 1 AND 3),
        memory_id INTEGER NOT NULL REFERENCES bond_memories(id) ON DELETE CASCADE,
        source_rev INTEGER NOT NULL CHECK(source_rev=1),
        source_room INTEGER NOT NULL REFERENCES wolf_rooms(id),
        invite INTEGER NOT NULL UNIQUE REFERENCES ap_action_drafts(id),
        invite_rev INTEGER NOT NULL CHECK(invite_rev=2),
        room INTEGER UNIQUE REFERENCES wolf_rooms(id) CHECK(room>source_room),
        status TEXT NOT NULL, lit INTEGER,
        CHECK((status='open' AND rev=1 AND room IS NULL AND lit IS NULL)
           OR (status='bound' AND rev=2 AND room IS NOT NULL AND lit IS NULL)
           OR (status='cancelled' AND rev=2+(room IS NOT NULL) AND lit IS NULL)
           OR (status IN ('fulfilled','missed') AND rev=3 AND room IS NOT NULL
               AND lit IS NOT NULL AND lit BETWEEN 0 AND 3 AND (status='fulfilled')=(lit=3))))""",
    "ab6_one_challenge": """CREATE UNIQUE INDEX ab6_one_challenge ON ab6_pledges(source_room)
        WHERE status IN ('open','bound')""",
    "ab6_by_memory": "CREATE INDEX ab6_by_memory ON ab6_pledges(memory_id)",
    "ab6_usage": """CREATE TABLE ab6_usage(
        id TEXT NOT NULL PRIMARY KEY, round_id TEXT NOT NULL,
        seat INTEGER NOT NULL CHECK(seat BETWEEN 1 AND 6),
        attempt INTEGER NOT NULL CHECK(attempt IN (1,2)),
        outcome TEXT NOT NULL CHECK(outcome IN ('sent','succeeded','failed','cancelled','timeout')),
        input_tokens INTEGER CHECK(input_tokens>=0), output_tokens INTEGER CHECK(output_tokens>=0),
        total_tokens INTEGER CHECK(total_tokens>=0), UNIQUE(round_id,seat,attempt))""",
}


def digest(value):
    encoded = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(encoded.encode("ascii")).hexdigest()


def present(c):
    actual = dict(c.execute("""SELECT name,sql FROM sqlite_master
              WHERE lower(name) GLOB 'ab6_*' OR (type='trigger' AND lower(tbl_name) GLOB 'ab6_*')"""))
    if not actual:
        return False
    if actual != _SCHEMA or [r[0] for r in c.execute("SELECT version FROM ab6_meta")] != [1]:
        raise ValueError("工作台扩展记录不完整或版本不兼容。")
    return True


def initialize(c):
    if not present(c):
        if c.execute("SELECT 1 FROM bond_memories WHERE source='campaign' LIMIT 1").fetchone():
            raise ValueError("缺少战役经历来源")
        for statement in _SCHEMA.values():
            c.execute(statement)
        require_one(c.execute("INSERT INTO ab6_meta(version) VALUES(1)"))


def _checked(row):
    key, action, fingerprint, target, rev, checksum = row
    if (not all(isinstance(v, str) for v in (key, action, fingerprint, target, checksum))
            or action not in WRITES or not re.fullmatch(r"[A-Za-z0-9._-]{8,96}", key)
            or not re.fullmatch(r"[a-f0-9]{64}", fingerprint) or not positive(rev)
            or checksum != digest([key, action, fingerprint, target, rev])):
        raise Fault("storage")
    if action in ("pledges.create", "campaign_album.confirm") and rev != 1:
        raise Fault("storage")
    if action in ("pledges.cancel", "campaign_album.forget") and rev != 2:
        raise Fault("storage")
    if action.startswith("chemistry."):
        if not re.fullmatch(r"[a-f0-9]{32}", target):
            raise Fault("storage")
    elif not re.fullmatch(r"[1-9][0-9]{0,15}", target) or not positive(int(target)):
        raise Fault("storage")
    return target, rev


def replay(c, command):
    row = c.execute("SELECT * FROM ab6_requests WHERE request_id=?", (command["request_id"],)).fetchone()
    if row is None:
        return None
    result = _checked(row)
    if row["action"] != command["action"] or row["fingerprint"] != digest(command):
        raise Fault("conflict")
    return result


def remember(c, command, target, rev):
    receipt = [command["request_id"], command["action"], digest(command), str(target), rev]
    row = (*receipt, digest(receipt))
    _checked(row)
    require_one(c.execute("INSERT INTO ab6_requests VALUES(?,?,?,?,?,?)", row))


def validate(c, tables, profiles, damaged):
    """Offline verification never opens, restores, or otherwise depends on a campaign file."""
    if not present(c):
        if "bond_memories" in tables and c.execute(
                "SELECT 1 FROM bond_memories WHERE source='campaign' LIMIT 1").fetchone():
            raise ValueError("缺少战役经历来源")
        return
    # Older social backups can predate both journal tables. Only a completely
    # empty extension can coexist with that layout. Never skip schema checks.
    if not {"bond_memories", "bond_witnesses"} & tables and not any(
            c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
            for table in ("ab6_campaigns", "ab6_pledges", "ab6_usage", "ab6_requests")):
        return
    if not {"bond_memories", "bond_witnesses", "ap_action_drafts", "ap_action_requests",
            "wolf_rooms", "ap_host_requests"} <= tables:
        raise ValueError("工作台扩展缺少原记录")
    for row in c.execute("SELECT * FROM ab6_requests"):
        _checked(row)
    # Forgotten records retain their receipts. The reverse relation is mandatory
    # for every live object, or an old request ID could be reused after restore.
    if c.execute("""SELECT 1 FROM ab6_pledges p WHERE NOT EXISTS (
              SELECT 1 FROM ab6_requests r WHERE r.action='pledges.create' AND r.target=CAST(p.id AS TEXT))
              UNION ALL SELECT 1 FROM bond_memories m WHERE m.source='campaign' AND NOT EXISTS (
              SELECT 1 FROM ab6_requests r WHERE r.action='campaign_album.confirm' AND r.target=CAST(m.id AS TEXT))
              LIMIT 1""").fetchone():
        raise ValueError("缺少工作台确认回执")
    # A round may have no usage when a request was cancelled before send.
    # The reverse is never valid. Each attempt must belong to a committed action.
    if c.execute("""WITH rounds AS (
                     SELECT target, sum(action IN ('chemistry.start','chemistry.next')) AS starts,
                            sum(action='chemistry.lock') AS locks, sum(action='chemistry.retry') AS retries
                     FROM ab6_requests WHERE action LIKE 'chemistry.%' GROUP BY target
                 ), attempts AS (
                     SELECT round_id,sum(attempt=2) AS retried FROM ab6_usage GROUP BY round_id
                 )
                 SELECT 1 FROM rounds WHERE starts!=1 OR locks>1 OR retries>6 OR (retries>0 AND locks=0)
                 UNION ALL
                 SELECT 1 FROM attempts LEFT JOIN rounds ON target=round_id
                 WHERE target IS NULL OR locks!=1 OR retried>retries LIMIT 1""").fetchone():
        raise ValueError("默契题调用与请求回执不符")
    for row in c.execute("SELECT * FROM ab6_usage"):
        if (not all(isinstance(key, str) and re.fullmatch(r"[a-f0-9]{32}", key) for key in row[:2])
                or any(n is not None and (type(n) is not int or not 0 <= n < 2**53) for n in row[5:])
                or type(row["seat"]) is not int or type(row["attempt"]) is not int):
            raise ValueError("默契题用量记录无效")
    if c.execute("""SELECT 1 FROM ab6_campaigns s LEFT JOIN bond_memories m
                 ON m.source='campaign' AND m.origin_id=s.id AND m.origin_item=s.rev
                 WHERE m.id IS NULL LIMIT 1""").fetchone():
        raise ValueError("战役证明缺少确认记录")
    from ab6_games import validate_pledges
    validate_pledges(c, profiles, damaged)
