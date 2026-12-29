"""Numeric, per-attempt game accounting. No prompts, identities, replies or diagnostics."""
from itertools import chain
import re
import sqlite3
import threading
from time import perf_counter_ns

from db_writes import require_one
from model_access import binding_version

SCHEMA = """
CREATE TABLE IF NOT EXISTS game_usage(
    room INTEGER NOT NULL REFERENCES wolf_rooms(id), provider TEXT NOT NULL,
    model TEXT NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL,
    retry INTEGER NOT NULL, elapsed_ms INTEGER NOT NULL, input_chars INTEGER NOT NULL,
    estimated_input_tokens INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
    total_tokens INTEGER, binding TEXT);
CREATE INDEX IF NOT EXISTS usage_by_room ON game_usage(room);
"""
INSERT = """INSERT INTO game_usage(
    room,provider,model,action,outcome,retry,elapsed_ms,input_chars,estimated_input_tokens,
    input_tokens,output_tokens,total_tokens,binding)
    VALUES(:room,:provider,:model,:action,:outcome,:retry,:elapsed_ms,:input_chars,
           :estimated_input_tokens,:input_tokens,:output_tokens,:total_tokens,:binding)"""
TOKENS = ("input_tokens", "output_tokens", "total_tokens")


def _label(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,99}", value) else "unknown"


def valid_measurement(row):
    """A malformed numeric record cannot supply an arbitrary key to the totals."""
    if (row["outcome"] not in ("succeeded", "failed", "cancelled")
            or type(row["retry"]) is not int or row["retry"] not in (0, 1)
            or type(row["room"]) is not int or row["room"] < 1):
        return False
    if "binding" in row.keys() and row["binding"] is not None and (
            not isinstance(row["binding"], str) or not re.fullmatch("[a-f0-9]{16}", row["binding"])):
        return False
    if any(_label(row[k]) != row[k] for k in ("provider", "model", "action")):
        return False
    for field in ("elapsed_ms", "input_chars", "estimated_input_tokens", *TOKENS):
        n = row[field]
        if field in TOKENS and n is None:
            continue
        # A computed input + output total can use one additional bit.
        if type(n) is not int or not 0 <= n < 2**(54 if field == "total_tokens" else 53):
            return False
    return True


class Attempt(threading.Event):
    """One cancellable call. The same event reaches the adapter and its watchdog."""

    def __init__(self, room, profile, action, retry, *, guarded=False):
        super().__init__()
        self.guarded = guarded
        self.data = dict(room=room, provider=_label(profile.get("provider")), binding=binding_version(profile),
                         model=_label(profile.get("model")), action=_label(action),
                         outcome="failed", retry=int(retry), elapsed_ms=0, input_chars=0,
                         estimated_input_tokens=0, **dict.fromkeys(TOKENS))
        self.started = perf_counter_ns()

    def measure(self, user_json):
        self.data["input_chars"] = len(user_json)
        # A repeatable, coarse estimate of the user JSON only. Never a billing figure.
        self.data["estimated_input_tokens"] = (len(user_json.encode("utf8")) + 2) // 3

    def on_usage(self, receipt):
        if not isinstance(receipt, dict):
            return
        # Each provider snapshot supersedes the previous one. Missing fields must not
        # borrow numbers from an earlier notification for the same invocation.
        values = dict.fromkeys(TOKENS)
        for key in TOKENS:
            n = receipt.get(key)
            if type(n) is int and 0 <= n < 2**53:
                values[key] = n
        if any(n is not None for n in values.values()):
            self.data.update(values)

    def succeed(self):
        self.data["outcome"] = "succeeded"

    def stop_timer(self):
        self.data["elapsed_ms"] = (perf_counter_ns() - self.started + 500_000) // 1_000_000

    def result(self):
        row = self.data.copy()
        if row["outcome"] != "succeeded" and self.is_set():
            row["outcome"] = "cancelled"
        if row["total_tokens"] is None and None not in (row["input_tokens"], row["output_tokens"]):
            row["total_tokens"] = row["input_tokens"] + row["output_tokens"]
        return row


def _stats():
    return dict(calls=0, succeeded=0, failed=0, cancelled=0, retries=0, elapsed_ms=0,
                input_chars=0, estimated_input_tokens=0, measured_calls=0, **dict.fromkeys(TOKENS))


def _add(stats, row):
    stats["calls"] += 1
    stats[row["outcome"]] += 1
    stats["retries"] += row["retry"]
    for key in ("elapsed_ms", "input_chars", "estimated_input_tokens"):
        stats[key] += row[key]
    if any(row[k] is not None for k in TOKENS):
        stats["measured_calls"] += 1
        for key in TOKENS:
            if row[key] is not None:
                stats[key] = (stats[key] or 0) + row[key]


class Usage:
    """The referee serializes completions. Flush failed metric writes on the next call."""

    def __init__(self, c):
        # A second workspace may be opening the same pre-binding ledger.
        with c:
            c.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
            if "binding" not in {row[1] for row in c.execute("PRAGMA table_info(game_usage)")}:
                c.execute("ALTER TABLE game_usage ADD COLUMN binding TEXT")
        self.pending = []

    def save(self, ws, attempt):
        # Never turn a telemetry failure into a second model request or undo a move.
        with ws.lock:
            self.pending.append(attempt.result())
            try:
                with ws.conn() as c:
                    for row in self.pending:
                        # A paused or interrupted call leaves the same move at the head of the
                        # queue, even after restart. Do not persist an action key or seat ID.
                        last = c.execute("""SELECT action=? AND outcome IN ('failed','cancelled')
                            FROM game_usage WHERE room=? ORDER BY rowid DESC LIMIT 1""",
                                         (row["action"], row["room"])).fetchone()
                        if last and last[0]:
                            row["retry"] = 1
                        require_one(c.execute(INSERT, row))
            except (sqlite3.Error, OSError):
                return
            self.pending.clear()

    def summary(self, c, room, *, limited=False):
        pending = [r for r in self.pending if r["room"] == room]
        groups = {}
        total = _stats()
        incomplete = False
        try:
            rows = c.execute("SELECT * FROM game_usage WHERE room=? ORDER BY rowid", (room,))
            for row in chain(pending, rows):
                if not valid_measurement(row):
                    incomplete = True
                    continue
                key = row["provider"], row["model"], row["action"], row["binding"]
                if key not in groups:
                    groups[key] = dict(provider=key[0], model=key[1], action=key[2], **_stats())
                    if key[3]:
                        groups[key]["binding"] = key[3]
                _add(groups[key], row)
                _add(total, row)
        except (sqlite3.Error, UnicodeError, IndexError, KeyError):
            # An unreadable text column must not make the whole game inaccessible.
            incomplete = True
        if limited:
            fields = ("calls", "succeeded", "failed", "cancelled", "retries", "elapsed_ms")
            data = dict(total={k: total[k] for k in fields}, rows=[], limited=True)
        else:
            data = dict(total=total, rows=list(groups.values()))
        if incomplete or pending:
            data["warning"] = (("部分用量记录无法读取，以下统计不完整。" if incomplete else "") +
                               ("部分回执仅保存在内存，会在下次模型调用后重试写入。" if pending else ""))
        return data
