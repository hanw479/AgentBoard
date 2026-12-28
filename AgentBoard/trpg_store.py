"""One portable SQLite file per adventure, independent of the board and its game tables."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid

from board import clean, encode, number
import classic_lore
import lore_shelf
import trpg
import trpg_lore

_SCHEMA = """
CREATE TABLE current(
 id INTEGER PRIMARY KEY CHECK(id=1), rev INTEGER NOT NULL,
 updated TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE checkpoints(
 id INTEGER PRIMARY KEY, rev INTEGER UNIQUE NOT NULL,
 label TEXT NOT NULL, created TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE calls(
 input_chars INTEGER NOT NULL, total_tokens INTEGER);
"""
_ID = re.compile(r"[0-9a-f]{32}")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def summary(c):
    task, _ = trpg.stage(c)
    try:
        trpg.check_seats(c)
        blocked = ""
    except ValueError as exc:
        blocked = str(exc)
    return dict(title=c["title"], mode=c["mode"], story=c["story"], count=len(c["seats"]), blocked_reason=blocked,
                rounds=c["rounds"], turn=c["turn"], task=task, won=c["won"],
                ruleset_id=c.get("ruleset_id", "classic"))


def _text(value, limit):
    if clean(value, limit) != value:
        raise ValueError
    value.encode("utf-8")


def _unique(items):
    values = dict(items)
    if len(values) != len(items):
        raise ValueError("存档存在重复字段")
    return values


class IntegrityError(ValueError):
    """A damaged snapshot may still have a good checkpoint in the same archive."""


def decode(body, *, db=None, rev=None, point=0, previous=None, source=None):
    try:
        c = json.loads(body, object_pairs_hook=_unique)
        if db is not None:
            # Check stored bytes/identity before comparing the pin to the live installation.
            # A corrupted pin can be recovered. A valid but unavailable edition must wait.
            _integrity(db, c, rev, point)
        lore_shelf.restore(c, db=db, source=previous if previous is not None else source)
        if c.get("ruleset_id") == "pf2e" or c.get("version") == 3:
            import pf_campaign
            return pf_campaign.validate(c)
        if type(c["version"]) is not int or c["version"] not in (1, 2, classic_lore.VERSION):
            raise ValueError
        dynamic = c["version"] == classic_lore.VERSION
        if dynamic != ("lore" in c):
            raise ValueError
        if dynamic and not {"books", "reference", "sentence_from"} <= c.keys():
            raise ValueError
        # Reuse the creation rules without requiring the original model still to be installed.
        team = {k: {"provider": "openai", "model": "archive", "connection": "archive"} for k in [c["gm"], *c["seats"]]
                if isinstance(k, str) and k}
        # Old campaigns and checkpoints used only the original three stories or a custom brief.
        pre_books = c["version"] == 1 and "books" not in c
        c.setdefault("books", [])
        c.setdefault("reference", False)
        setup = trpg.setup(c, team)
        if set(setup) - c.keys() or any(setup[k] != c[k] for k in setup if k != "premise"):
            raise ValueError
        if dynamic:
            classic_lore.verify(c)
        elif any(k in c for k in ("ruleset_id", "ruleset_version", "dataset_fingerprint", "worldbook_version")):
            if any(c.get(k) != v for k, v in trpg.classic_pin(c).items()):
                raise trpg_lore.VersionConflict("经典规则或世界书版本不一致，请恢复原版本")
        if not dynamic:
            if trpg_lore.active(c):
                c["version"] = 2  # Upgrade early worldbook saves on the next write.
            elif c["version"] != 1:
                raise ValueError
        _text(c["premise"], 900)
        count = len(c["seats"])
        total = count * c["rounds"]
        for field in ("seed", "turn", "progress", "peril"):
            number(c[field], 0)
        if (c["progress"] + c["peril"] > c["turn"] or c["turn"] > total
                or not isinstance(c["pending"], str) or not isinstance(c["truth"], str)
                or not isinstance(c["premise"], str) or type(c["won"]) not in (bool, type(None))
                or any(not isinstance(c[k], list) for k in ("history", "cards", "goals", "achieved"))
                or len(c["cards"]) > count or len(c["goals"]) != len(c["achieved"])):
            raise ValueError
        for n, card in enumerate(c["cards"], 1):
            if type(card["seat"]) is not int or card["seat"] != n or set(card) != set(trpg.CARD) | {"seat"}:
                raise ValueError
            fields = {k: card[k] for k in trpg.CARD}
            if trpg.validated(fields, trpg.CARD) != fields:
                raise ValueError
            if c["hero"] and c["seats"][n-1] is None and fields != c["hero"]:
                raise ValueError
        if len({card["name"] for card in c["cards"]}) != len(c["cards"]):
            raise ValueError
        # Keep the old validation rules for already committed text, including v2 checkpoints.
        # All future turns of an imported adventure use the same checks as a new campaign.
        if pre_books or "sentence_from" not in c:
            c["sentence_from"] = len(c["history"])
        first = number(c["sentence_from"], 0)
        if first > len(c["history"]):
            raise ValueError
        if c["goals"]:
            if (not c["truth"] or len(c["cards"]) != count or len(c["goals"]) != count
                    or any(not isinstance(g, str) or not g for g in c["goals"])
                    or any(type(v) is not bool for v in c["achieved"])):
                raise ValueError
            _text(c["truth"], 240)
            for goal in c["goals"]:
                _text(goal, 90)
            trpg.verify_opening(c, c["history"][0]["text"], c["truth"], c["goals"], archived=first > 0)
        elif c["turn"] or c["history"] or c["pending"] or c["truth"]:
            raise ValueError
        if (c["won"] is not None and c["turn"] != total) or (c["pending"] and c["turn"] == total):
            raise ValueError
        kinds = ["opening"] if c["goals"] else []
        kinds += ["act", "outcome"] * c["turn"]
        if c["pending"]:
            kinds.append("act")
        if c["won"] is not None:
            kinds.append("ending")
        if [e["kind"] for e in c["history"]] != kinds:
            raise ValueError
        if c["pending"] and c["pending"] != c["history"][-1]["text"]:
            raise ValueError
        passed = failed = 0
        possible = set()
        old, recent = [], []
        with_lore = trpg_lore.active(c)
        limits = {"opening": 320, "act": 500, "outcome": 240, "ending": 420}
        for i, e in enumerate(c["history"]):
            recorded = old if i < first else recent
            expected_round = min(c["rounds"], (max(i-1, 0) // 2) // count + 1)
            # Events are forwarded to other seats. Unknown fields must never be forwarded.
            keys = {"kind", "seat", "round", "text"}
            if e["kind"] == "outcome":
                keys.update(("reason", "roll"))
            if set(e) != keys or number(e["round"]) != expected_round:
                raise ValueError
            _text(e["text"], limits[e["kind"]])
            if e["kind"] == "act":
                recorded.append(e["text"])
            seat = ((i-1)//2 % count) + 1 if e["kind"] in ("act", "outcome") else 0
            if number(e["seat"], 0) != seat:
                raise ValueError
            if e["kind"] == "outcome":
                _text(e["reason"], 65)
                recorded.extend((e["text"], e["reason"]))
                if with_lore or i >= first:
                    recorded.append(e["reason"] + e["text"])
                r = e["roll"]
                if r is None:
                    possible.add(seat)
                    continue
                if (type(r["passed"]) is not bool or
                        any(type(r[k]) is not int for k in ("bonus", "total", "target")) or
                        r != trpg.adjudicate(c["cards"][seat-1], r["skill"], r["difficulty"], r["die"])):
                    raise ValueError
                if r["passed"]:
                    passed += 1
                    possible.add(seat)
                else:
                    failed += 1
        if old:
            trpg.verify_public(c, *old, archived=True)
        if recent:
            trpg.verify_public(c, *recent)
        if any(done and seat not in possible for seat, done in enumerate(c["achieved"], 1)):
            raise ValueError
        if (passed, failed) != (c["progress"], c["peril"]):
            raise ValueError
        if c["won"] is not None and c["won"] != (passed >= trpg.turn_info(c)["target"]):
            raise ValueError
        if dynamic:
            if previous is None:
                classic_lore.validate(c)
            else:
                classic_lore.verify_transition(c, previous)
        return c
    except (trpg_lore.VersionConflict, IntegrityError):
        raise
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, OverflowError):
        raise ValueError("战役存档不完整或版本不兼容") from None


def _table(c):
    if c.get("ruleset_id") == "pf2e":
        return "pf_integrity"
    if c.get("version") == classic_lore.VERSION:
        return "classic_integrity"


def _stored_table(db):
    found = db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                       "AND name IN ('pf_integrity','classic_integrity')").fetchall()
    if len(found) > 1:
        raise IntegrityError("战役校验表冲突")
    return found[0][0] if found else None


def _integrity(db, campaign, rev, point=0):
    """An independent checksum catches mixed or damaged snapshots, even during recovery.

    This is an integrity check for a local archive, not authentication of its owner.
    No schema change on reads or in existing classic campaigns.
    """
    table = _table(campaign)
    if _stored_table(db) != table:
        raise IntegrityError("存档点与战役规则不符")
    if not table:
        return
    check = db.execute(f"SELECT rev, checksum FROM {table} WHERE point=?", (point,)).fetchone()
    if not check or check[0] != rev or check[1] != classic_lore.digest(campaign):
        raise IntegrityError("战役记录或存档点校验失败")


class Archive:
    def __init__(self, board):
        path = Path(board)
        self.folder = path.with_name(path.name + ".campaigns")

    def path(self, key):
        if not isinstance(key, str) or not _ID.fullmatch(key):
            raise ValueError("无效的战役编号")
        return self.folder / (key + ".sqlite3")

    def claim(self, key):
        """A zero-byte lock file holds no game data. The OS releases it on process exit."""
        if not self.path(key).is_file():
            raise ValueError("找不到这份战役存档")
        locks = self.folder / ".runs"
        locks.mkdir(exist_ok=True)
        lease = sqlite3.connect(locks / key, timeout=.05, check_same_thread=False)
        try:
            lease.execute("BEGIN EXCLUSIVE")
            return lease
        except sqlite3.Error:
            lease.close()
            raise ValueError("这份战役正由另一服务推进，请在原页面暂停后再操作") from None

    def busy(self, key):
        path = self.folder / ".runs" / key
        if not path.is_file():
            return False
        try:
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=0)) as db:
                db.execute("PRAGMA schema_version").fetchone()
            return False
        except sqlite3.Error:
            return True

    def create(self, campaign):
        key = uuid.uuid4().hex
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.path(key)
        # Publish the first snapshot only once it has been committed and closed.
        # A second process scanning *.sqlite3 must never see the empty database.
        pending = path.with_suffix(".building")
        pending.touch(exist_ok=False)
        try:
            with closing(sqlite3.connect(pending)) as db, db:
                db.executescript(_SCHEMA)
                table = _table(campaign)
                body = encode(campaign)
                if table:
                    if table == "pf_integrity":
                        import pf_world
                        pf_world.verify(campaign["pin"])
                    else:
                        decode(body, source=campaign)
                    lore_shelf.save(db, campaign)
                    db.execute(f"CREATE TABLE {table}(point INTEGER PRIMARY KEY, rev INTEGER NOT NULL,"
                               "checksum TEXT NOT NULL)")
                    db.execute(f"INSERT INTO {table} VALUES(0,1,?)", (classic_lore.digest(campaign),))
                db.execute("INSERT INTO current VALUES(1,1,?,?)", (now(), body))
            if os.name == "nt":
                pending.rename(path)  # On Windows rename refuses to replace an existing path.
            else:
                os.link(pending, path)
        finally:
            pending.unlink(missing_ok=True)
        return key

    @contextmanager
    def open(self, key, *, write=False):
        path = self.path(key)
        if not path.is_file() or path.is_symlink():
            raise ValueError("找不到这份战役存档")
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.4)
        db.row_factory = sqlite3.Row
        try:
            with db:
                # Lock only this adventure. Readers still see the last completed stage.
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def index(self, *, recovery=None, incompatible=None):
        entries = []
        damaged = 0
        for path in self.folder.glob("*.sqlite3"):
            if not _ID.fullmatch(path.stem):
                continue
            try:
                with self.open(path.stem) as db:
                    _, updated, c = self.read(db)
                    entries.append(dict(summary(c), id=path.stem, updated=updated))
            except trpg_lore.VersionConflict:
                if incompatible is not None:
                    incompatible.append(path.stem)
                else:
                    damaged += 1
            except (OSError, ValueError, TypeError, sqlite3.Error):
                damaged += 1
                if recovery is not None:
                    try:
                        with self.open(path.stem) as db:
                            item = self._recoverable(db, path.stem)
                            if item:
                                recovery.append(item)
                    except (OSError, ValueError, TypeError, sqlite3.Error):
                        pass  # A broken database need not have any readable checkpoints.
        return sorted(entries, key=lambda entry: entry["updated"], reverse=True), damaged

    def _recoverable(self, db, key):
        """Only expose metadata for checkpoints whose individual snapshots validate."""
        try:
            self.read(db)
        except ValueError:
            pass
        else:
            return None  # A transient lock or a concurrent repair has already cleared.
        title, valid = "", []
        for point in self.checkpoints(db):
            try:
                number(point["id"])
                number(point["rev"])
                _text(point["label"], 36)
                datetime.fromisoformat(point["created"])
                c = self.rewind(db, point["id"])
            except (ValueError, TypeError, sqlite3.Error):
                continue
            valid.append(point)
            title = title or c["title"]
        if valid:
            return dict(id=key, title=title, checkpoints=valid)

    def recover(self, key, checkpoint, rev):
        # The caller holds the process lease. Recover by copying one good snapshot,
        # never by replacing a current state that another user may have repaired.
        with self.open(key) as db:
            try:
                self.read(db)
            except trpg_lore.VersionConflict:
                raise
            except ValueError:
                pass
            else:
                raise ValueError("当前战役可正常打开，请在存档点另开分支")
            row = db.execute("SELECT rev FROM checkpoints WHERE id=?", (number(checkpoint),)).fetchone()
            if row is None or number(row["rev"]) != number(rev):
                raise ValueError("存档点已变化，请刷新列表后重试")
            snapshot = self.rewind(db, checkpoint)
        return self.branch(snapshot, "恢复")

    def branch(self, snapshot, suffix):
        # A new suffix can combine with the last words of a title to reveal
        # a goal. In that case retain the original, already validated title.
        candidate = dict(snapshot, title=snapshot["title"][:35] + " · " + suffix)
        try:
            decode(encode(candidate), source=snapshot)
        except ValueError:
            candidate = snapshot
        return self.create(candidate)

    @staticmethod
    def read(db, rev=None):
        row = db.execute("SELECT rev,updated,body FROM current WHERE id=1").fetchone()
        if row is None:
            raise ValueError("战役缺少当前进度")
        if not isinstance(row["updated"], str):
            raise ValueError("存档时间无效")
        datetime.fromisoformat(row["updated"])
        number(row["rev"])
        if rev is not None and number(rev) != row["rev"]:
            raise ValueError("进度已改变，请刷新后再操作")
        campaign = decode(row["body"], db=db, rev=row["rev"])
        return row["rev"], row["updated"], campaign

    @staticmethod
    def commit(db, rev, c):
        table = _table(c)
        if _stored_table(db) != table:
            raise IntegrityError("不能切换已绑定的战役规则")
        body = encode(c)
        if table == "pf_integrity":
            import pf_campaign
            import pf_world
            _, _, previous = Archive.read(db, rev)
            stamp = pf_campaign.verify_transition(c, previous)
            # Model calls run outside the write transaction. A changed dataset must
            # leave the previous revision (including its saved rolls) untouched.
            pf_world.verify(c["pin"])
        elif table == "classic_integrity":
            _, _, previous = Archive.read(db, rev)
            # Apply the same validation as a cold read, replaying only the
            # newly completed activation against the verified history prefix.
            stamp = classic_lore.digest(decode(body, previous=previous))
        result = db.execute("UPDATE current SET rev=rev+1,updated=?,body=? WHERE id=1 AND rev=?",
                            (now(), body, rev))
        if result.rowcount != 1:
            raise ValueError("该步骤已被其他窗口处理")
        if table:
            saved = db.execute(f"UPDATE {table} SET rev=?, checksum=? WHERE point=0 AND rev=?",
                               (rev+1, stamp, rev))
            if saved.rowcount != 1:
                raise ValueError("战役校验记录已过期")

    @staticmethod
    def usage(db):
        return dict(db.execute("""SELECT count(*) calls, count(total_tokens) measured,
                    sum(total_tokens) tokens, coalesce(sum(input_chars),0) chars FROM calls""").fetchone())

    def record(self, key, receipt):
        # Numeric counters only. A rejected or cancelled answer can still incur a charge.
        try:
            with self.open(key, write=True) as db:
                db.execute("INSERT INTO calls VALUES(?,?)", (receipt["input_chars"], receipt["total_tokens"]))
        except (OSError, sqlite3.Error, ValueError):
            pass  # Accounting must not trigger a second model request.

    @staticmethod
    def checkpoints(db):
        result = []
        for row in db.execute("SELECT id,rev,label,created FROM checkpoints ORDER BY id DESC"):
            if (isinstance(row["label"], str) and isinstance(row["created"], str)
                    and type(row["rev"]) is int):
                result.append(dict(row))
        return result

    @staticmethod
    def bookmark(db, label):
        db.execute("""INSERT INTO checkpoints(rev,label,created,body)
                   SELECT rev,?,?,body FROM current WHERE id=1
                   ON CONFLICT(rev) DO UPDATE SET label=excluded.label""", (label, now()))
        table = _stored_table(db)
        if table:
            db.execute(f"""INSERT OR IGNORE INTO {table}(point,rev,checksum)
                       SELECT c.id,c.rev,i.checksum FROM checkpoints c JOIN {table} i
                       ON c.rev=i.rev AND i.point=0""")

    @staticmethod
    def rewind(db, checkpoint):
        row = db.execute("SELECT rev,body FROM checkpoints WHERE id=?", (number(checkpoint),)).fetchone()
        if row is None:
            raise ValueError("找不到该存档点")
        return decode(row["body"], db=db, rev=row["rev"], point=checkpoint)
