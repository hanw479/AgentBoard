"""Read-only, edition-scoped PF2e rule evidence. No model, memory or execution hooks."""
from contextlib import closing
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from time import perf_counter
import unicodedata

VERSION = "ad8e25406dea8447ffe2503ec869919a17e3f736"
_SOURCE = "https://github.com/foundryvtt/pf2e/blob/" + VERSION + "/"
_DATA = Path(__file__).with_name("pf_data")
_SCHEMA = "1"
_ITEMS = ("weapon", "armor", "equipment", "consumable", "ammo", "shield", "treasure",
          "backpack", "kit", "book", "container")
_ID = re.compile(r"pf2e:[a-z][a-z0-9-]{0,63}:[A-Za-z0-9-]{1,64}")
_HAN = re.compile(r"[\u3400-\u9fff]+|[^\W_]+", re.UNICODE)
_SQL = """
CREATE TABLE metadata(k TEXT PRIMARY KEY,v TEXT NOT NULL);
CREATE TABLE rules(
 id INTEGER PRIMARY KEY, stable_id TEXT NOT NULL,kind TEXT NOT NULL,version TEXT NOT NULL,
 remaster INTEGER NOT NULL CHECK(remaster IN (0,1)),name TEXT NOT NULL,category TEXT,level INTEGER,
 rank INTEGER,rarity TEXT,spell_class TEXT,body TEXT NOT NULL,
 UNIQUE(stable_id,kind,version)
);
CREATE INDEX by_class ON rules(remaster,kind,level,name);
CREATE INDEX by_rank ON rules(remaster,kind,rank,spell_class,name);
CREATE TABLE terms(term TEXT NOT NULL,id INTEGER NOT NULL REFERENCES rules,PRIMARY KEY(term,id)) WITHOUT ROWID;
CREATE TABLE tags(field TEXT NOT NULL,value TEXT NOT NULL,id INTEGER NOT NULL REFERENCES rules,
 PRIMARY KEY(field,value,id)) WITHOUT ROWID;
CREATE TABLE documents(id INTEGER PRIMARY KEY REFERENCES rules,raw BLOB NOT NULL);
CREATE VIRTUAL TABLE keywords USING fts5(name,aliases,facets,requirements);
CREATE VIRTUAL TABLE fragments USING fts5(label,tokenize='trigram');
"""


class RuleAmbiguity(ValueError):
    def __init__(self, rows):
        self.candidates = [{k: r[k] for k in ("stable_id", "kind", "name", "version")} for r in rows]
        super().__init__("存在同名规则，请明确类型和稳定编号")


class RuleVersionError(ValueError):
    """Do not fall back to a different data set or printing."""


def _encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _norm(text):
    if not isinstance(text, str) or len(text) > 256 or "\x00" in text:
        raise ValueError("规则检索文本无效")
    normalized = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    normalized.encode("utf-8")
    return normalized


def _tokens(text):
    # Split scripts before tokenization. Chinese bigrams retain order within a short term.
    words = []
    for token in _HAN.findall(re.sub(r"([\u3400-\u9fff]+)", r" \1 ", text)):
        if "\u3400" <= token[0] <= "\u9fff" and len(token) > 1:
            words.extend(token[i:i + 2] for i in range(len(token) - 1))
        else:
            words.append(token)
    return list(dict.fromkeys(words))


def _common(record):
    """Add the same provenance and identity fields to a core or imported projection."""
    path = record["path"]
    pack = path.split("/")[2]
    return dict(record, stable_id="pf2e:" + pack + ":" + record["original_id"],
                source=_SOURCE + path, version=VERSION, hash_scope="source_file",
                rank=record["level"] if record["kind"] == "spell" else None)


def _definition(row):
    key, page, name, aliases, mechanics = row
    return dict(stable_id="pf2e:definitions:" + key, name=name, aliases=aliases, kind="definition",
                original_id=page, version=VERSION, path=None, source="https://2e.aonprd.com/Rules.aspx?ID=" + page,
                hash=_sha(_encode(row).encode()), hash_scope="mechanical_summary",
                publication="Pathfinder Player Core", license="ORC", remaster=True,
                rarity=None, level=None, rank=None, category=None, traits=[], traditions=[],
                action_cost=[], action_type=None, links=[], prerequisites=[], mechanics=mechanics, unsupported=[])


@lru_cache(maxsize=1)
def _builtin():
    obj = json.loads((_DATA / "core.json").read_text(encoding="utf-8"))
    if obj["version"] != VERSION or _sha(_encode(obj).encode()) != _CORE_DIGEST:
        raise RuleVersionError("内置规则清单与锁定版本不一致")
    return [_common(row) for row in obj["rules"]] + [_definition(row) for row in obj["definitions"]]


def _fingerprint(db, remaster):
    digest = hashlib.sha256(f"{VERSION}/{_SCHEMA}/{int(remaster)}\n".encode())
    for (body,) in db.execute("""SELECT body FROM rules WHERE remaster=?
                                  ORDER BY stable_id,kind,version""", (remaster,)):
        digest.update(body.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _populate(db, records):
    """Build an isolated static catalog. Only the offline importer passes source bytes."""
    db.executescript(_SQL)
    db.execute("PRAGMA foreign_keys=ON")
    with db:
        for r, raw in records:
            kind, traits = r["kind"], r["traits"]
            if not _ID.fullmatch(r["stable_id"]) or r["version"] != VERSION or type(r["remaster"]) is not bool:
                raise ValueError("规则标识或版本错误")
            subtype = None
            if kind == "spell":
                subtype = "cantrip" if "cantrip" in traits else "focus" if "focus" in traits else "spell"
            rid = db.execute("""INSERT INTO rules(stable_id,kind,version,remaster,name,category,level,rank,
                                                rarity,spell_class,body) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                             (r["stable_id"], kind, VERSION, r["remaster"], r["name"], r["category"],
                              r["level"], r["rank"], r["rarity"], subtype, _encode(r))).lastrowid
            if raw is not None:
                db.execute("INSERT INTO documents VALUES(?,?)", (rid, raw))
            labels = sorted({_norm(t) for t in [r["name"], *r["aliases"]]})
            db.executemany("INSERT INTO terms VALUES(?,?)", ((term, rid) for term in labels))
            db.executemany("INSERT INTO tags VALUES(?,?,?)",
                           ((field, v, rid) for field, values in (("trait", traits), ("tradition", r["traditions"]))
                            for v in sorted(set(values))))
            # No third-party prose, macros, paths or arbitrary SQL in the text indexes.
            facets = " ".join([kind, r["category"] or "", *traits, *r["traditions"]])
            db.execute("INSERT INTO keywords(rowid,name,aliases,facets,requirements) VALUES(?,?,?,?,?)",
                       (rid, " ".join(_tokens(_norm(r["name"]))),
                        " ".join(_tokens(" ".join(_norm(s) for s in r["aliases"]))),
                        facets, " ".join(r["prerequisites"])))
            db.execute("INSERT INTO fragments(rowid,label) VALUES(?,?)", (rid, "\n".join(labels)))
        db.executemany("INSERT INTO metadata VALUES(?,?)",
                       [("schema", _SCHEMA), ("version", VERSION),
                        ("remaster", _fingerprint(db, True)), ("legacy", _fingerprint(db, False))])
        # Tell SQLite that an ID/term query is far more selective than the edition flag.
        db.execute("ANALYZE")


@lru_cache(maxsize=1)
def _template():
    db = sqlite3.connect(":memory:", check_same_thread=False)
    _populate(db, ((row, None) for row in _builtin()))
    db.execute("PRAGMA query_only=ON")
    return db


_CORE_DIGEST = "e36c47e3617c576ac9f76c3503c9c06df95d2ac3fbf81d8b9547a1e1858ed792"


def _verify(db, remaster):
    meta = dict(db.execute("SELECT k,v FROM metadata"))
    if meta.get("version") != VERSION or meta.get("schema") != _SCHEMA:
        raise RuleVersionError("规则索引版本不匹配")
    expected = meta["remaster" if remaster else "legacy"]
    if expected != _fingerprint(db, remaster):
        raise RuleVersionError("规则索引内容与指纹不符")
    for item in _builtin():
        if item["remaster"] == remaster:
            row = db.execute("SELECT body FROM rules WHERE stable_id=? AND kind=? AND version=? AND remaster=?",
                             (item["stable_id"], item["kind"], VERSION, remaster)).fetchone()
            if not row or row[0] != _encode(item):
                raise RuleVersionError("扩展索引缺少已核验的核心规则或内容不一致")
    return expected


def _file_key(path):
    # immutable=1 is only safe for complete, standalone catalogs, never a live writer's DB.
    if any(Path(str(path) + suffix).exists() for suffix in ("-journal", "-wal", "-shm")):
        raise RuleVersionError("扩展索引仍有事务附属文件，请先完成离线导入")
    stat = path.stat()
    return path, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _reader(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    return db


@lru_cache(maxsize=16)
def _verified(file_key, remaster):
    # Cache only verification results, never a cross-thread connection or campaign data.
    with closing(_reader(file_key[0])) as db:
        return _verify(db, remaster), db.execute(
            "SELECT count(*) FROM rules WHERE remaster=?", (remaster,)).fetchone()[0]


class RuleResolver:
    """Read a single printing. A path, if supplied, must come from local server configuration."""

    def __init__(self, path=None, *, version=VERSION, remaster=True, fingerprint=None):
        if version != VERSION or type(remaster) is not bool:
            raise RuleVersionError("不支持的规则版本或代际")
        self.remaster = remaster
        self.version = version
        self.diagnostics = {}
        try:
            if path is None:
                self._db = sqlite3.connect(":memory:")
                _template().backup(self._db)
                self._db.execute("PRAGMA trusted_schema=OFF")
                self._db.execute("PRAGMA query_only=ON")
                self.fingerprint = self._db.execute("SELECT v FROM metadata WHERE k=?",
                                                   ("remaster" if remaster else "legacy",)).fetchone()[0]
                self.count = self._db.execute(
                    "SELECT count(*) FROM rules WHERE remaster=?", (remaster,)).fetchone()[0]
            else:
                path = Path(path).resolve(strict=True)
                key = _file_key(path)
                self.fingerprint, self.count = _verified(key, remaster)
                self._db = _reader(path)
                if key != _file_key(path):
                    raise RuleVersionError("打开期间规则索引发生变化")
            if fingerprint is not None and fingerprint != self.fingerprint:
                raise RuleVersionError("规则数据集指纹不匹配，请使用创建战役时的索引")
        except (sqlite3.Error, ValueError, KeyError, OSError) as exc:
            self.close()
            if isinstance(exc, RuleVersionError):
                raise
            raise RuleVersionError("无法打开或验证规则索引") from None

    def close(self):
        if getattr(self, "_db", None) is not None:
            self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _query(self, *, lookup, kind=None, version=None, level=None, rank=None, rarity=None,
               category=None, trait=None, tradition=None, spell_class=None):
        if version is not None and version != VERSION:
            raise RuleVersionError("规则版本不匹配")
        conditions = ["r.version=?", "r.remaster=?"]
        args = [VERSION, self.remaster]

        def by_tag(field, value):
            # A point lookup should probe a single candidate's tags. Browsing a broad
            # filter instead benefits from scanning the tag's posting list just once.
            if lookup:
                conditions.append("EXISTS(SELECT 1 FROM tags WHERE field=? AND value=? AND id=r.id)")
            else:
                conditions.append("r.id IN (SELECT id FROM tags WHERE field=? AND value=?)")
            args.extend((field, value))

        if kind == "monster":
            kind = "npc"
        elif kind == "archetype":
            kind = "feat"
            by_tag("trait", "archetype")
        for col, value in (("kind", kind), ("rarity", rarity), ("category", category), ("spell_class", spell_class)):
            if value is None:
                continue
            if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", value):
                raise ValueError("筛选条件应为规则类型或标签")
            if col == "kind" and value == "item":
                conditions.append("r.kind IN (" + ",".join("?" for _ in _ITEMS) + ")")
                args.extend(_ITEMS)
            else:
                conditions.append("r." + col + "=?")
                args.append(value)
        for col, value in (("level", level), ("rank", rank)):
            if value is None:
                continue
            if type(value) is not int or not (-1 <= value <= 30 if col == "level" else 1 <= value <= 10):
                raise ValueError("等级或环级超出范围")
            conditions.append("r." + col + "=?")
            args.append(value)
        for field, value in (("trait", trait), ("tradition", tradition)):
            if value is not None:
                if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", value):
                    raise ValueError("规则标签无效")
                by_tag(field, value)
        return " AND ".join(conditions), args

    def _select(self, query, kind, limit, *, exact=False, offset=0, **filters):
        start = perf_counter()
        text = _norm(query)
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 100_000:
            raise ValueError("规则查询条数应在 1 至 100 之间")
        where, params = self._query(lookup=bool(text), kind=kind, **filters)

        def read(condition, *values, join="", order=""):
            sql = ("SELECT r.stable_id,r.kind,r.body FROM rules r " + join + " WHERE " + where + " AND " + condition
                   + " ORDER BY " + order + "r.name,r.kind,r.stable_id LIMIT ? OFFSET ?")
            records = []
            for sid, row_kind, body in self._db.execute(sql, (*params, *values, limit, offset)):
                item = json.loads(body)
                if (item["version"] != VERSION or item["remaster"] is not self.remaster
                        or item["stable_id"] != sid or item["kind"] != row_kind):
                    raise RuleVersionError("索引记录编号、类型或版本不符")
                records.append(item)
            return records

        mode = "exact"
        if query.startswith("pf2e:"):
            rows = read("r.stable_id=?", query) if _ID.fullmatch(query) else []
            if any(r["stable_id"] != query for r in rows):
                raise RuleVersionError("规则编号与索引不符")
        elif not text:
            mode = "filters"
            rows = read("1") if not exact and (kind or any(v is not None for v in filters.values())) else []
        else:
            rows = read("r.id IN (SELECT id FROM terms WHERE term=?)", text)
            if any(text not in {_norm(t) for t in (r["name"], *r["aliases"])} for r in rows):
                raise RuleVersionError("规则名称与索引不符")
            if not rows and self._db.execute("SELECT 1 FROM terms WHERE term=? LIMIT 1", (text,)).fetchone():
                # An exact name filtered out by edition, type or attributes must never
                # fall through to a different rule merely mentioning it.
                mode = "excluded"
            elif not rows and not exact:
                words = _tokens(text)
                if words:
                    if len(words) > 24:
                        raise ValueError("模糊检索最多支持 24 个词项，请缩短问题或改用稳定编号")
                    # Only generated, literal tokens enter FTS syntax. Search is never a ruling.
                    mode = "bm25"
                    match = " AND ".join('"' + t + '"' for t in words)
                    rows = read("keywords MATCH ?", match, join="JOIN keywords ON keywords.rowid=r.id",
                                order="bm25(keywords,10.0,8.0,2.0,1.0),")
                    if not rows and len(text) >= 3:
                        mode = "substring"
                        rows = read("fragments MATCH ?", '"' + text.replace('"', '""') + '"',
                                    join="JOIN fragments ON fragments.rowid=r.id")
                    if not rows and len(text) < 3:
                        mode = "short-substring"
                        rows = read("r.id IN (SELECT id FROM terms WHERE instr(term, ?)>0)", text)
        self.diagnostics = dict(mode=mode, elapsed_ms=round((perf_counter() - start) * 1000, 4),
                                ids=[r["stable_id"] for r in rows], count=len(rows), remaster=self.remaster,
                                sources=[r["source"] for r in rows],
                                version=VERSION, fingerprint=self.fingerprint)
        return rows

    def search(self, query="", kind=None, *, limit=10, offset=0, level=None, rank=None, rarity=None,
               category=None, trait=None, tradition=None, spell_class=None, version=None):
        return self._select(query, kind, limit, offset=offset, level=level, rank=rank, rarity=rarity, category=category,
                            trait=trait, tradition=tradition, spell_class=spell_class, version=version)

    def resolve(self, name_or_id, kind=None, *, version=None):
        """Only exact names, labels and stable IDs can resolve. Never guess a search result."""
        rows = self._select(name_or_id, kind, 20, exact=True, version=version)
        if not rows:
            if isinstance(name_or_id, str) and _ID.fullmatch(name_or_id):
                old = self._db.execute("SELECT 1 FROM rules WHERE stable_id=? AND remaster!=?",
                                       (name_or_id, self.remaster)).fetchone()
                if old:
                    raise RuleVersionError("规则代际不符，请明确选择重制版或旧版")
            elif self.diagnostics["mode"] == "excluded" and not self._db.execute(
                    "SELECT 1 FROM terms t JOIN rules r ON r.id=t.id WHERE t.term=? AND r.remaster=? LIMIT 1",
                    (_norm(name_or_id), self.remaster)).fetchone():
                raise RuleVersionError("该名称仅在另一规则代际中存在")
            raise ValueError("未找到该版本和类型下的精确规则")
        if len(rows) != 1:
            raise RuleAmbiguity(rows)
        return rows[0]

    def get(self, stable_id, kind=None, *, version=None):
        if not isinstance(stable_id, str) or not _ID.fullmatch(stable_id):
            raise ValueError("需要完整的规则稳定编号")
        return self.resolve(stable_id, kind, version=version)

    def list_spells_by_rank_and_tradition(self, rank, tradition, *, limit=100, offset=0):
        if type(rank) is not int or tradition not in ("arcane", "divine", "occult", "primal"):
            raise ValueError("请选择明确的环级和法术传承")
        return self.search("", "spell", rank=rank, tradition=tradition, spell_class="spell",
                           limit=limit, offset=offset)

    def resolve_feat(self, name_or_id):
        return self.resolve(name_or_id, "feat")

    def get_prerequisites(self, name_or_id, kind=None):
        return self.resolve(name_or_id, kind)["prerequisites"]

    def get_action_cost(self, name_or_id, kind=None):
        return self.resolve(name_or_id, kind)["action_cost"]

    def get_item(self, name_or_id):
        return self.resolve(name_or_id, "item")

    def get_condition(self, name_or_id):
        return self.resolve(name_or_id, "condition")

    def dependencies(self, stable_id, *, depth=1, limit=20):
        if type(depth) is not int or not 1 <= depth <= 2 or type(limit) is not int or not 1 <= limit <= 64:
            raise ValueError("依赖查询超过深度或节点上限")
        result, seen, layer = [], {stable_id}, [self.get(stable_id)]
        for _ in range(depth):
            group = []
            for row in layer:
                for target in row["links"]:
                    if target not in seen:
                        seen.add(target)
                        group.append(self.get(target))
                        if len(result) + len(group) >= limit:
                            return result + group
            result.extend(group)
            layer = group
        return result
