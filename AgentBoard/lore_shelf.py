"""Local operator's World Info shelf. Published adventures never read the mutable shelf."""
from collections import Counter, OrderedDict
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
import unicodedata
import uuid

from lore_import import MAX_PROJECTION, MAX_UPLOAD_LINKS, MAX_UPLOAD_ROWS, import_book
from trpg_lore import PrivateBookFilter, VersionConflict


MAX_BYTES = 32 * 1024 * 1024
MAX_SELECTED = 4
PAGE_SIZE = 12
_LIFETIME = 15 * 60
_SCHEMA = """CREATE TABLE IF NOT EXISTS shelf (
    id TEXT PRIMARY KEY, rev INTEGER NOT NULL, title TEXT NOT NULL,
    active INTEGER NOT NULL, shared INTEGER NOT NULL, canonical TEXT NOT NULL,
    summary TEXT NOT NULL, raw BLOB NOT NULL, UNIQUE(canonical, shared))"""
_ID = re.compile(r"[0-9a-f]{32}")


def _encoding(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _text(value, limit, *, empty=False):
    if (not isinstance(value, str) or len(value) > limit or not empty and not value.strip()
            or any(unicodedata.category(c) in ("Cc", "Cs") for c in value)):
        raise ValueError(f"请填写不超过 {limit} 字的有效文本")
    return value.strip()


def _ref(data):
    key, rev = data.get("id"), data.get("rev")
    if (not isinstance(key, str) or not _ID.fullmatch(key)
            or type(rev) is not int or not 1 <= rev < 2**53):
        raise ValueError("无效的书架编号或版本")
    return key, rev


def audience(row):
    if row.get("actor"):
        return "character"
    if row.get("scope") == "gm" or row.get("visibility") == "gm":
        return "gm"
    return "public"


def _visible(row):
    # Before a campaign exists there is no seat, scene, or world to authorize.
    return audience(row) == "public" and not any(k in row for k in ("scene", "campaign", "world"))


@dataclass
class Document:
    raw: bytes
    shared: bool
    rows: list
    summary: dict
    canonical: str


def _document(raw, shared):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES or type(shared) is not bool:
        raise ValueError("请选择不超过 32 MiB 的非空 UTF-8 JSON 文件")
    try:
        result = import_book(raw, namespace="upload", visibility="public" if shared else None, upload=True)
    except (UnicodeError, json.JSONDecodeError, RecursionError, OverflowError):
        raise ValueError("无法读取世界书，请检查 UTF-8 编码、JSON 语法与嵌套层数") from None
    report, rows = result["report"], result["entries"]
    width = sum(len(term) for r in rows for group in ("keywords", "aliases") for term in r[group])
    if width > 1_000_000:
        raise ValueError("关键词合计超过 100 万字，请按主题拆分")
    summary = {k: report[k] for k in ("total", "enabled", "disabled", "skipped", "format", "source_sha256",
                                       "links", "projection")}
    summary.update(unknown=len(report["unsupported"]), shared=shared, size=len(raw),
                   constant=sum(r["constant"] for r in rows), counts=dict(Counter(map(audience, rows))),
                   width=width, visible=sum(map(_visible, rows)))
    return Document(raw, shared, rows, summary, report["canonical_sha256"])


def _find(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _protect_public_preview(rows):
    # An operator may preview all rows they supplied. A saved book's public
    # reader must never receive the same fact via a less restrictive row.
    private = [r["text"] for r in rows if not _visible(r)]
    if not private or not any(map(_visible, rows)):
        return
    hidden = PrivateBookFilter("", "", private, preserve_symbols=True)
    if any(hidden.overlaps(value) for r in rows if _visible(r)
           for value in (r["text"], *r["keywords"], *r["aliases"], *r["secondary"])):
        raise ValueError("公开预览与私密条目重合，请核对文件中的可见范围")


def _page(doc, data, *, draft):
    query = _find(_text(data.get("query", ""), 100, empty=True))
    page, detail = data.get("page", 0), data.get("detail")
    if (type(page) is not int or not 0 <= page <= MAX_UPLOAD_ROWS // PAGE_SIZE
            or detail is not None and (type(detail) is not int or not 0 <= detail < PAGE_SIZE)):
        raise ValueError("无效的条目页码")
    start = page * PAGE_SIZE
    count, rows = 0, []
    for row in doc.rows:
        if not draft and not _visible(row):
            continue
        title = row["title"] if draft and row["title"] != row["id"] else ""
        terms = [*row["keywords"], *row["aliases"]]
        if query and not any(query in _find(word) for word in (title, *terms, *row["secondary"], row["text"])):
            continue
        position = count - start
        count += 1
        if not 0 <= position < PAGE_SIZE or detail is not None and position != detail:
            continue
        text = row["text"]
        rows.append(dict(title=title, text=text if detail is not None else text[:360],
                         more=detail is None and len(text) > 360, constant=row["constant"],
                         keywords=terms, secondary=row["secondary"], logic=row["logic"],
                         audience=audience(row), actor=row.get("actor", ""), priority=row["priority"],
                         scope=row.get("scope", "global"), scene=row.get("scene", ""), world=row.get("world", ""),
                         campaign="campaign" in row, sticky=row["sticky"], delay=row["delay"],
                         cooldown=row["cooldown"]))
    return dict(summary=doc.summary, page=page, page_size=PAGE_SIZE, count=count, rows=rows)


def _summary(value):
    # Only a fixed, non-sensitive metadata shape can ever reach the shelf.
    doc = json.loads(value)
    numbers = {"total", "enabled", "disabled", "links", "projection", "unknown", "size",
               "constant", "width", "visible"}
    reasons = {"empty", "disabled", "regex", "macro_or_script", "probability",
               "unsupported_filter", "unsupported_scope"}
    if (not isinstance(doc, dict)
            or set(doc) != numbers | {"skipped", "counts", "format", "shared", "source_sha256"}
            or doc["format"] not in ("object", "array") or type(doc["shared"]) is not bool
            or not isinstance(doc["source_sha256"], str) or not re.fullmatch("[0-9a-f]{64}", doc["source_sha256"])
            or any(type(doc[k]) is not int or not 0 <= doc[k] <= MAX_PROJECTION for k in numbers)
            or not isinstance(doc["counts"], dict) or doc["counts"].keys() - {"public", "character", "gm"}
            or not isinstance(doc["skipped"], dict) or doc["skipped"].keys() - reasons
            or any(type(v) is not int or v < 0 for k in ("counts", "skipped") for v in doc[k].values())
            or doc["enabled"] + doc["disabled"] != doc["total"]
            or sum(doc["counts"].values()) != doc["enabled"] or sum(doc["skipped"].values()) != doc["disabled"]):
        raise ValueError("世界书导入报告损坏，请移除后重新导入")
    return doc


def _item(row):
    key, rev = _ref(dict(id=row["id"], rev=row["rev"]))
    try:
        title = _text(row["title"], 64)
        summary = _summary(row["summary"])
    except (ValueError, TypeError, RecursionError):
        # Keep a broken row removable without exposing its malformed report
        # or making the rest of the shelf unavailable.
        return dict(id=key, rev=rev, title="损坏的世界书 · " + key[:8], active=False, damaged=True)
    return dict(id=key, rev=rev, title=title, active=bool(row["active"]), **summary)


class Shelf:
    """Each local HTTP service owns short-lived upload tickets. Only confirmation persists data."""

    def __init__(self, folder):
        self.path = Path(folder) / ".worldbooks" / "shelf.sqlite3"
        self._lock = threading.RLock()
        self._drafts = OrderedDict()
        self._recent = None
        self._closed = False

    def _ensure_open(self):
        if self._closed:
            raise ValueError("服务正在关闭")

    @contextmanager
    def _open(self, *, write=False, create=False):
        path = self.path
        if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
            raise ValueError("书架路径无效")
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.is_file():
            raise ValueError("世界书不在书架中，请刷新后再试")
        mode = "rwc" if create else "rw" if write else "ro"
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if create:
                db.execute(_SCHEMA)
            yield db

    @staticmethod
    def _row(db, data, *, metadata=False):
        query = ("SELECT active,canonical,summary,length(raw) AS size FROM shelf WHERE id=? AND rev=?"
                 if metadata else "SELECT * FROM shelf WHERE id=? AND rev=?")
        row = db.execute(query, _ref(data)).fetchone()
        if row is None:
            raise ValueError("书架已变化，请刷新后重新选择世界书")
        return row

    def _list(self):
        if not self.path.exists():
            return []
        with self._open() as db:
            # A first write can still be uncommitted or have rolled back.
            if (not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                    and db.execute("PRAGMA page_count").fetchone()[0] == 0):
                return []
            return [_item(r) for r in db.execute("SELECT id,rev,title,active,summary FROM shelf ORDER BY rowid DESC")]

    def _stored(self, row):
        # Each page still reads the current SQLite row. Reuse just one conversion,
        # keyed by exact bytes and policy, including when a second host changes a book.
        with self._lock:
            self._ensure_open()
            doc, shared = self._recent, bool(row["shared"])
            if doc is None or doc.raw != row["raw"] or doc.shared != shared:
                doc = _document(row["raw"], shared)
            if row["canonical"] != doc.canonical or _summary(row["summary"]) != doc.summary:
                raise ValueError("世界书内容或导入版本已变化，请核对原文件后重新导入")
            self._recent = doc
            return doc

    def _prune(self):
        cutoff = time.monotonic() - _LIFETIME
        while self._drafts and next(iter(self._drafts.values()))[0] <= cutoff:
            self._drafts.popitem(last=False)

    def close(self):
        with self._lock:
            self._closed = True
            self._drafts.clear()
            self._recent = None

    def upload(self, raw):
        with self._lock:
            self._ensure_open()
            self._prune()
            doc = _document(raw, False)
            token = uuid.uuid4().hex
            while len(self._drafts) >= 3:
                self._drafts.popitem(last=False)
            self._drafts[token] = (time.monotonic(), doc)
            return dict(token=token, **_page(doc, {}, draft=True))

    def _draft(self, data):
        self._ensure_open()
        token = data["token"]
        self._prune()
        if not isinstance(token, str) or token not in self._drafts:
            raise ValueError("预览已过期，请重新选择原文件")
        return self._drafts[token][1]

    def _import(self, data):
        doc = self._draft(data)
        if data["shared"] is not doc.shared:
            raise ValueError("可见范围已变化，请再次预览")
        if not doc.rows:
            raise ValueError("没有可导入条目，请核对兼容报告")
        title = _text(data["title"], 64)
        _protect_public_preview(doc.rows)
        with self._open(write=True, create=True) as db:
            row = db.execute("SELECT * FROM shelf WHERE canonical=? AND shared=?",
                             (doc.canonical, doc.shared)).fetchone()
            duplicate = row is not None
            if duplicate:
                try:
                    self._stored(row)
                except (TypeError, ValueError, RecursionError):
                    raise ValueError("书架中的同版条目已损坏，请移除旧项后重新导入。已保留当前预览。") from None
            else:
                count, size = db.execute("SELECT count(*),coalesce(sum(length(raw)),0) FROM shelf").fetchone()
                if count >= 128 or size + len(doc.raw) > 256 * 1024 * 1024:
                    raise ValueError("书架最多存放 128 本、共 256 MiB，请先移除不再使用的书")
                key = uuid.uuid4().hex
                db.execute("INSERT INTO shelf VALUES(?,1,?,1,?,?,?,?)", (
                    key, title, doc.shared, doc.canonical, _encoding(doc.summary).decode(), doc.raw))
                row = db.execute("SELECT * FROM shelf WHERE id=?", (key,)).fetchone()
            result = dict(book=_item(row), duplicate=duplicate)
        del self._drafts[data["token"]]
        if not duplicate:
            self._recent = doc
        return result

    def _edit(self, data):
        with self._open(write=True) as db:
            row = self._row(db, data)
            key = row["id"]
            if "title" in data:
                db.execute("UPDATE shelf SET title=?,rev=rev+1 WHERE id=?", (_text(data["title"], 64), key))
            elif type(data.get("active")) is bool:
                db.execute("UPDATE shelf SET active=?,rev=rev+1 WHERE id=?", (data["active"], key))
            elif data.get("remove") is True:
                db.execute("DELETE FROM shelf WHERE id=?", (key,))
                self._recent = None
                return dict(removed=key)
            else:
                raise ValueError("请选择重命名、停用、恢复或移除")
            return dict(book=_item(db.execute("SELECT * FROM shelf WHERE id=?", (key,)).fetchone()))

    def command(self, data):
        self._ensure_open()
        action = data["action"]
        keys = set(data) - {"action"}
        if action == "book_list" and not keys:
            return dict(books=self._list(), max_selected=MAX_SELECTED, max_bytes=MAX_BYTES)
        if (action == "book_edit" and {"id", "rev"} <= keys and len(keys) == 3
                and keys & {"title", "active", "remove"}):
            with self._lock:
                self._ensure_open()
                return self._edit(data)
        if action == "book_preview":
            ref = keys - {"query", "page", "detail"}
            if ref == {"id", "rev"}:
                with self._open() as db:
                    row = self._row(db, data)
                return _page(self._stored(row), data, draft=False)
            if ref in ({"token"}, {"token", "shared"}):
                with self._lock:
                    doc = self._draft(data)
                    if data.get("shared", doc.shared) is not doc.shared:
                        doc = _document(doc.raw, data["shared"])
                    result = _page(doc, data, draft=True)
                    self._drafts[data["token"]] = (self._drafts[data["token"]][0], doc)
                    return result
        with self._lock:
            if action == "book_import" and keys == {"token", "title", "shared"}:
                return self._import(data)
            if action == "book_discard" and keys == {"token"}:
                self._draft(data)
                del self._drafts[data["token"]]
                return dict(discarded=True)
        raise ValueError("无效的书架操作")

    def select(self, selected):
        self._ensure_open()
        if (not isinstance(selected, list) or not 1 <= len(selected) <= MAX_SELECTED or any(
                not isinstance(ref, dict) or set(ref) != {"id", "rev"} for ref in selected)):
            raise ValueError("请在书架中选择 1 至 4 本世界书")
        with self._open() as db:
            # Check aggregate costs before loading BLOBs. The same SQLite read
            # transaction then supplies the exact rows whose headers passed.
            meta = [self._row(db, ref, metadata=True) for ref in selected]
            if len({r["canonical"] for r in meta}) != len(meta):
                raise ValueError("同一份世界书不能重复选择")
            if any(not r["active"] for r in meta):
                raise ValueError("所选世界书已停用，请重新选择")
            if sum(r["size"] for r in meta) > MAX_BYTES:
                raise ValueError("本局选书合计不能超过 32 MiB")
            summaries = [_summary(r["summary"]) for r in meta]
            for field, limit, message in (("links", MAX_UPLOAD_LINKS, "关联超过 50000 个"),
                                          ("enabled", MAX_UPLOAD_ROWS, "有效条目超过 50000 条"),
                                          ("width", 1_000_000, "关键词合计超过 100 万字"),
                                          ("projection", MAX_PROJECTION, "存档投影超过 64 MiB")):
                if sum(s[field] for s in summaries) > limit:
                    raise ValueError("本局选书" + message + "，请减少选书")
            rows = [self._row(db, ref) for ref in selected]
        return Binding(_snapshot(self._stored(row)) for row in rows)


def _snapshot(doc):
    """Keep the approved projection once, excluding filenames, original IDs and inert editor data."""
    ids = {r["id"]: "shelf:" + _sha(_encoding([doc.canonical, r["id"]]))[:32] for r in doc.rows}
    rows = []
    for item in doc.rows:
        row = {k: v for k, v in item.items() if k not in ("uid", "title", "source", "id", "links")}
        row.update(id=ids[item["id"]], links=[ids[key] for key in item["links"] if key in ids])
        rows.append(row)
    body = _encoding(dict(version=1, source_sha256=doc.summary["source_sha256"], shared=doc.shared, entries=rows))
    if len(body) > doc.summary["projection"]:
        raise ValueError("此世界书的存档投影超过预估上界，请按主题拆分")
    return body


class Binding(tuple):
    """A JSON list of hashes with immutable, non-JSON attachments for the current operation.

    The journal and all checkpoints serialize just the manifest. The SQLite file owns
    the bytes, never a process-global path, so a single copied archive is portable.
    """

    def __new__(cls, files):
        files = tuple(files)
        if not 1 <= len(files) <= MAX_SELECTED or any(type(body) is not bytes for body in files):
            raise ValueError("世界书快照数量或格式无效")
        self = super().__new__(cls, map(_sha, files))
        if len(set(self)) != len(self):
            raise ValueError("世界书快照重复")
        self.files = files
        return self

    def __deepcopy__(self, memo):
        return self  # Immutable byte strings. Avoid copying multi-MiB data for every NPC.


def files(state):
    if "shelf" not in state:
        return ()
    binding = state["shelf"]
    if not isinstance(binding, Binding):
        raise ValueError("战役的世界书快照缺失或版本不符")
    return binding.files


def _state(c):
    return c.get("pin" if c.get("ruleset_id") == "pf2e" else "lore", {})


def save(db, c):
    bodies = files(_state(c))
    if bodies:
        db.execute("CREATE TABLE worldbook_snapshots (position INTEGER PRIMARY KEY, body BLOB NOT NULL)")
        db.executemany("INSERT INTO worldbook_snapshots VALUES(?,?)", enumerate(bodies))


def restore(c, *, db=None, source=None):
    """Check the manifest in an already integrity-checked body before loading its attachments."""
    state = _state(c)
    if not isinstance(state, dict) or "shelf" not in state:
        return
    if db is not None:
        try:
            records = db.execute("SELECT position,body FROM worldbook_snapshots ORDER BY position LIMIT 5").fetchall()
        except sqlite3.OperationalError as exc:
            raise ValueError("无法读取战役绑定的世界书快照") from exc
        if any(i != row[0] for i, row in enumerate(records)):
            raise ValueError("世界书快照顺序错误")
        binding = Binding(row[1] for row in records)
    elif source is not None:
        binding = _state(source).get("shelf")
    else:
        binding = None
    if not isinstance(binding, Binding) or list(binding) != state["shelf"]:
        raise ValueError("世界书快照缺失或校验不符")
    state["shelf"] = binding


def labels(state):
    return [f"导入世界书 {i+1}" for i in range(len(files(state)))]


def entries(bodies, world, scene):
    """Build only the selected books in stable order. Never use their metadata as game rules."""
    for i, body in enumerate(bodies):
        doc = json.loads(body)
        if doc["version"] != 1:
            raise VersionConflict("此存档使用其他世界书快照版本")
        label = f"导入世界书 {i+1}"
        for row in doc["entries"]:
            if row.get("world", world) != world or row.get("scene", scene) != scene:
                continue
            row.update(title=label, source=label)
            yield row
