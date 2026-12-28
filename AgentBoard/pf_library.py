"""Compile optional private worldbooks into a local index. The server never accepts a path."""
import argparse
from contextlib import closing
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import sqlite3

import pf_geo


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _unique(items):
    data = dict(items)
    if len(data) != len(items):
        raise ValueError("世界书 JSON 含重复字段")
    return data


def parse(raw):
    def invalid(value):
        raise ValueError("不接受非有限数值")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique, parse_constant=invalid)


@lru_cache(maxsize=1)
def starter():
    return parse(Path(__file__).with_name("pf_sources").joinpath("golarion.json").read_bytes())


def _binding(doc, source_hash):
    """Only the pinned, verified starter may replace built-in IDs. Other JSON stays namespaced."""
    known = starter()
    ext = doc.get("extensions", {})
    if not isinstance(ext, dict) or not isinstance(ext.get("agentboard", {}), dict):
        raise ValueError("世界书扩展格式无效")
    meta = ext.get("agentboard", {})
    if not meta:
        return {}
    if (not isinstance(meta.get("rules_source"), dict) or not isinstance(meta.get("geography_source"), dict)
            or meta.get("world_id") != known["world_id"] or meta.get("ruleset") != "PF2e"
            or meta.get("rules_source", {}).get("commit") != known["rules_source"]
            or meta.get("geography_source", {}).get("commit") != known["geography_source"]):
        raise ValueError("世界或规则版本冲突，请使用匹配的索引")
    if known["sha256"] != source_hash:
        raise ValueError("此 AgentBoard 规则绑定文件尚未核验，不能覆盖已固定的规则引用")
    out = {}
    for number, item in doc["entries"].items():
        extra = item["extensions"]["agentboard"]
        expected = known["entries"][int(number)]
        if (extra["scope"] != "campaign_sharing" or extra["stable_id"] != expected["id"]
                or digest(item) != expected["source_hash"]):
            raise ValueError("世界书条目与已核验来源不符")
        out["local:" + number] = expected
    return out


def import_worldbook(path, *, public=False):
    """Keep unknown fields inert. Explicit public permission cannot upgrade private scopes."""
    from lore_import import import_book
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("世界书需要本地普通 JSON 文件，最大 64 MiB")
    raw = path.read_bytes()
    doc = parse(raw)
    if not isinstance(doc, dict):
        raise ValueError("世界书顶层应为对象")
    source_hash = hashlib.sha256(raw).hexdigest()
    bindings = _binding(doc, source_hash)
    converted = import_book(doc, namespace="local", visibility="public" if public else None)
    rows = []
    for entry in converted["entries"]:
        if entry.get("world", "") not in ("", "golarion"):
            raise ValueError("不能在格拉里昂战役中装入其他世界")
        data = dict(entry, world="golarion", source="本地世界书 · " + source_hash[:12])
        if bindings:
            bound = bindings[entry["id"]]
            data["id"] = bound["id"]
            data["source"] = bound["sources"][0]
        rows.append(dict(id=data["id"], entry=data, original_id=entry["id"].split(":", 1)[-1],
                         category="lore", hash=digest(entry), version=source_hash,
                         origin="local", license="user-supplied / private only"))
    rule_ids = {r["stable_id"] for b in bindings.values() for r in b["references"]}
    return rows, {"sha256": source_hash, "report": converted["report"], "bindings": len(rule_ids)}, raw


def build(path, *, book=None, public=False, geo=None, download=False):
    """Publish only a complete, uniquely named index. SQLite is not part of the repository."""
    from lore_context import LoreContextBuilder
    if not book and not geo:
        raise ValueError("请指定世界书或地理数据")
    rows, imported, raw = import_worldbook(book, public=public) if book else ([], {}, None)
    if geo:
        rows.extend(pf_geo.records(geo, download=download))
    if not 1 <= len(rows) <= 50000:
        raise ValueError("需要 1 到 50000 条可用记录")
    LoreContextBuilder([row["entry"] for row in rows])
    manifest = dict(schema=1, world="golarion", access="private", book=imported,
                    mapping=pf_geo.REVISION if geo else None, count=len(rows),
                    fingerprint=digest(rows))
    target = Path(path)
    if target.suffix not in (".sqlite3", ".sqlite") or target.is_symlink():
        raise ValueError("输出请使用新的 .sqlite3 文件")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    target.touch(mode=0o600, exist_ok=False)
    try:
        with closing(sqlite3.connect(target)) as db, db:
            db.executescript("""
                CREATE TABLE manifest(body TEXT NOT NULL, original_book BLOB);
                CREATE TABLE world(id TEXT PRIMARY KEY, category TEXT NOT NULL, data TEXT NOT NULL);
                CREATE INDEX world_kind ON world(category);
            """)
            db.executemany("INSERT INTO world VALUES(?,?,?)",
                           ((row["id"], row["category"], canonical(row)) for row in rows))
            db.execute("INSERT INTO manifest VALUES (?,?)", (canonical(manifest), raw))
        return manifest
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def read(path):
    path = Path(path)
    if (not path.is_absolute() or not path.is_file() or path.is_symlink()
            or any(Path(str(path) + suffix).exists() for suffix in ("-journal", "-wal", "-shm"))):
        raise ValueError("本地世界书不可用")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        meta, = db.execute("SELECT body,original_book FROM manifest LIMIT 2").fetchall()
        data = json.loads(meta[0], object_pairs_hook=_unique)
        if (data["world"] != "golarion" or type(data["schema"]) is not int or data["schema"] != 1
                or data["access"] != "private" or data["mapping"] not in (None, pf_geo.REVISION)
                or type(data["count"]) is not int or not 1 <= data["count"] <= 50_000):
            raise ValueError("世界书清单不兼容")
        if ((meta[1] is None) != (not data["book"]) or
                meta[1] is not None and hashlib.sha256(meta[1]).hexdigest() != data["book"]["sha256"]):
            raise ValueError("世界书原始资料校验失败")
        rows = []
        for uid, kind, body in db.execute("SELECT id,category,data FROM world ORDER BY rowid LIMIT 50001"):
            row = json.loads(body, object_pairs_hook=_unique)
            if uid != row["id"] or uid != row["entry"]["id"] or kind != row["category"]:
                raise ValueError("世界书条目标识不符")
            rows.append(row)
    if len(rows) != data["count"] or digest(rows) != data["fingerprint"]:
        raise ValueError("世界书校验失败")
    return [row["entry"] for row in rows], data["fingerprint"]


def main():
    parser = argparse.ArgumentParser(description="个人授权的本机世界书索引，原文件和索引均不得公开发布")
    parser.add_argument("--out", required=True)
    parser.add_argument("--worldbook", help="本机 JSON 文件，可使用 Golarion_PF2e_Worldbook.json")
    parser.add_argument("--public", action="store_true", help="允许未指定可见性的条目作为公开背景发给玩家")
    parser.add_argument("--geo", help="装有 cities.geojson 和 locations.geojson 的目录")
    parser.add_argument("--download", action="store_true", help="仅从指定版本下载缺少的两个地理文件")
    parser.add_argument("--private", action="store_true", required=True, help="确认有权在本机使用此资料")
    args = parser.parse_args()
    if args.public and not args.worldbook or args.download and not args.geo:
        parser.error("--public 需要 --worldbook，--download 需要 --geo")
    print(canonical(build(args.out, book=args.worldbook, public=args.public, geo=args.geo,
                          download=args.download)))


if __name__ == "__main__":
    main()
