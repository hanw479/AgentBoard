"""Explicit local PF2e import. No network, file path or write command is exposed to a model."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from zipfile import ZipFile, ZIP_DEFLATED

from pf_rules import VERSION, _DATA, _builtin, _common, _encode, _norm, _populate, _sha

_PACKS = json.loads((_DATA / "packs.json").read_text(encoding="utf-8"))
_ROOT = "pf2e-" + VERSION + "/packs/pf2e/"
# Fetched separately from GitHub's Git Trees API at the pinned commit.
_PACK_DIGEST = "f0a1ab4c57585962c674e2ffbb65d880f28eaa0e3ef51138a560b5ba8ca605c8"
_ALIAS_DIGEST = "54c778cf4cef8c20e6e3b2a639f32aafc518daca984efd4382904fdaf1359988"
_MAX_BYTES = 300_000
_MAX_RECORDS = sum(r["files"] for r in _PACKS["packs"].values())


def _eligible(name):
    return (name.split("/", 1)[0] in _PACKS["packs"] and name.endswith(".json")
            and not name.split("/")[-1].startswith("_"))


def _collect(items):
    """Verify paths AND file contents before parsing data or creating a database."""
    if _PACKS["version"] != VERSION or _sha(_encode(_PACKS).encode()) != _PACK_DIGEST:
        raise ValueError("规则包清单校验失败")
    data = {}
    roots = defaultdict(list)
    for name, raw in items:
        if (not _eligible(name) or name in data or len(data) >= _MAX_RECORDS
                or not 0 < len(raw) <= _MAX_BYTES or "\\" in name or ".." in name.split("/")):
            raise ValueError("规则包包含多余或不合规的文件")
        # Git identifies a blob by the hash of its framed, unmodified bytes.
        git_id = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
        roots[name.split("/")[0]].append((name, git_id))
        data[name] = raw
    for pack, expected in _PACKS["packs"].items():
        rows = sorted(roots[pack])
        digest = _sha("".join(f"{path}\t{oid}\n" for path, oid in rows).encode())
        if len(rows) != expected["files"] or digest != expected["sha256"]:
            raise ValueError(f"规则包 {pack} 缺失、内容被修改或版本不匹配")
    return data


def _available(path):
    path = Path(path)
    if path.exists() or path.is_symlink() or not path.parent.is_dir():
        raise ValueError("请选择已有目录中的新文件，禁止覆盖")
    return path


def _publish(temp, path):
    # Files are built in a private sibling directory. Never replace an existing name.
    if os.name == "nt":
        temp.rename(path)
    else:
        os.link(temp, path)


def _github():
    url = "https://codeload.github.com/foundryvtt/pf2e/tar.gz/" + VERSION
    req = Request(url, headers={"User-Agent": "AgentBoard-pinned-PF2e"})
    with urlopen(req, timeout=180) as response, tarfile.open(
            fileobj=response, mode="r|gz", bufsize=262144) as source:
        count = 0
        for member in source:
            if not member.name.startswith(_ROOT) or not member.isfile():
                continue
            name = member.name[len(_ROOT):]
            if _eligible(name):
                if not 0 < member.size <= _MAX_BYTES:
                    raise ValueError("来源条目大小异常")
                yield name, source.extractfile(member).read(_MAX_BYTES + 1)
                count += 1
                if count == _MAX_RECORDS:
                    return


def fetch(path, *, private=False):
    """Explicit operator action. Never extract the archive, assets, scripts or other packs."""
    if private is not True:
        raise ValueError("请确认本地私用数据的使用权限")
    path = _available(path)
    data = _collect(_github())
    with TemporaryDirectory(dir=path.parent) as tmp:
        result = Path(tmp) / "packs.zip"
        with ZipFile(result, "x", compression=ZIP_DEFLATED) as z:
            for name, raw in sorted(data.items()):
                z.writestr(name, raw)
        _publish(result, path)
    return {"version": VERSION, "packs": len(_PACKS["packs"]), "files": len(data)}


def _local(path):
    path = Path(path)
    if path.is_dir():
        for key in _PACKS["packs"]:
            parent = path / key
            for source in parent.rglob("*.json"):
                name = source.relative_to(path).as_posix()
                if _eligible(name):
                    if (source.resolve() != path.resolve() / name or not source.is_file()
                            or not 0 < source.stat().st_size <= _MAX_BYTES):
                        raise ValueError("请使用原始、独立的本地规则文件")
                    yield name, source.read_bytes()
        return
    with ZipFile(path) as z:
        for entry in z.infolist():
            name = entry.filename.removeprefix(_ROOT)
            if _eligible(name):
                if not 0 < entry.file_size <= _MAX_BYTES:
                    raise ValueError("规则源文件大小异常")
                with z.open(entry) as f:
                    yield name, f.read(_MAX_BYTES + 1)


_FACTS = frozenset("""
    area damage defense range target time duration heightening frequency cost reach speed
    boosts flaws hands hp keyAbility perception savingThrows spellcasting trainedSkills
    attacks defenses additionalLanguages languages size vision usage category baseItem group
    bulk price quantity runes hardness proficiency ancestry value
""".split())


def _actions(system):
    mode = system.get("actionType", {}).get("value")
    cost = system.get("actions", {}).get("value")
    timing = system.get("time", {}).get("value")
    if mode == "action" and type(cost) is int and cost in (1, 2, 3):
        return mode, [cost]
    if timing in ("1", "2", "3"):
        return "action", [int(timing)]
    if timing in ("1 to 3", "1 or 2", "2 or 3", "1 or 3"):
        return "action", [1, 2, 3] if timing == "1 to 3" else [int(timing[0]), int(timing[-1])]
    if mode == "free" or timing == "free":
        return "free", [0]
    if mode in ("passive", "reaction") or timing == "reaction":
        return mode or timing, []
    return ("timed" if timing else None), []


def _projection(path, raw):
    """Keep Foundry rule elements inert. No expression, macro or HTML is interpreted."""
    row = json.loads(raw)
    system = row["system"]
    details = system.get("details", {})
    pub = system.get("publication") or details.get("publication", {})
    if pub.get("license") not in ("ORC", "OGL") or type(pub.get("remaster")) is not bool:
        raise ValueError("缺少原始许可或规则代际信息")
    pack = path.split("/")[0]
    kind = {"class-features": "classfeature", "ancestry-features": "ancestryfeature"}.get(pack, row["type"])
    traits = system.get("traits", {})
    facts = {k: system[k] for k in _FACTS & system.keys()}
    if kind == "npc":
        for stat in ("ac", "hp", "speed"):
            if stat in system.get("attributes", {}):
                facts[stat] = system["attributes"][stat]
    lvl = (system.get("level") or details.get("level") or {}).get("value")
    mode, costs = _actions(system)
    reqs = system.get("prerequisites", {}).get("value", [])
    unsupported = set(system) - _FACTS - {"publication", "level", "prerequisites", "traits", "actions", "actionType"}
    if mode == "timed":
        unsupported.add("time")
    if type(lvl) is not int and lvl is not None:
        unsupported.add("level")
        lvl = None
    return dict(path="packs/pf2e/" + path, original_id=row["_id"], kind=kind, name=row["name"],
                hash=hashlib.sha256(raw).hexdigest(), publication=pub["title"], license=pub["license"],
                remaster=pub["remaster"], level=lvl, rarity=traits.get("rarity"),
                category=system.get("category") if isinstance(system.get("category"), str) else None,
                traits=traits.get("value", []), traditions=traits.get("traditions", []),
                action_type=mode, action_cost=costs, prerequisites=[r["value"] for r in reqs],
                mechanics=facts, unsupported=sorted(unsupported), aliases=[], links=[])

# A reference is inert data. Never evaluate Foundry flags, predicates, inline rolls or macros.
_REF = re.compile(r'Compendium\.pf2e\.([a-z0-9-]+)\.Item\.([^"\\\]\[{}]{1,100})')
_GROUP = {"spells-srd": "spells", "feats-srd": "feats", "actionspf2e": "actions",
          "conditionitems": "conditions", "equipment-srd": "equipment",
          "classfeatures": "class-features", "ancestryfeatures": "ancestry-features"}


def _aliases():
    aliases = json.loads((_DATA / "aliases.json").read_text(encoding="utf-8"))
    if _sha(_encode(aliases).encode()) != _ALIAS_DIGEST:
        raise ValueError("扩展检索别名清单与锁定版本不一致")
    return aliases


def _records(data, report):
    core = {r["path"]: r for r in _builtin() if r["path"]}
    aliases = _aliases()
    labels, ids, rows = defaultdict(set), {}, {}
    for path, raw in sorted(data.items()):
        pin = core.get("packs/pf2e/" + path)
        if pin and pin["hash"] != _sha(raw):
            raise ValueError("小型规则清单来源摘要不一致")
        record = pin or _common(_projection(path, raw))
        if not record["publication"]:
            report["missing_publication"] += 1
            continue
        if pin is None and record["stable_id"] in aliases:
            record["aliases"] = aliases.pop(record["stable_id"])
            report["extra_labels"] += len(record["aliases"])
            report["extra_labelled_records"] += 1
        group = path.split("/")[0], record["remaster"]
        labels[group, _norm(record["name"])].add(record["stable_id"])
        ids[group, record["original_id"]] = record["stable_id"]
        rows[path] = record

    if aliases:
        raise ValueError("扩展别名存在无效的稳定编号")
    for path, record in rows.items():
        if record["path"] not in core:
            missing = False
            targets = set()
            for code, target in _REF.findall(data[path].decode("utf-8")):
                group = _GROUP.get(code, code), record["remaster"]
                match = ids.get((group, target))
                if not match:
                    candidates = labels.get((group, _norm(target)), ())
                    if len(candidates) == 1:
                        match = next(iter(candidates))
                if match:
                    if match != record["stable_id"]:
                        targets.add(match)
                else:
                    missing = True
            record["links"] = sorted(targets)[:64]
            if missing or len(targets) > 64:
                record["unsupported"].append("unresolved_links")
                report["with_unresolved_links"] += 1
        report["remaster" if record["remaster"] else "legacy"] += 1
        report[record["license"]] += 1
        yield record, data[path]
    for r in _builtin():
        if r["kind"] == "definition":
            report["definitions"] += 1
            yield r, None


def build(source, destination, *, private=False):
    """Output contains private source documents. No public-export command is provided."""
    if private is not True:
        raise ValueError("请确认本地私用数据的使用权限")
    destination = _available(destination)
    data = _collect(_local(source))
    report = Counter(files=len(data))
    with TemporaryDirectory(dir=destination.parent) as tmp:
        db_path = Path(tmp) / "rules.sqlite3"
        with closing(sqlite3.connect(db_path)) as db:
            _populate(db, _records(data, report))
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute(
                    "PRAGMA foreign_key_check").fetchone():
                raise ValueError("规则索引校验失败")
            metadata = dict(db.execute("SELECT k,v FROM metadata"))
        _publish(db_path, destination)
    return dict(report, version=VERSION, remaster_fingerprint=metadata["remaster"],
                legacy_fingerprint=metadata["legacy"], disclosure="local-only")


def main():
    parser = argparse.ArgumentParser(description="导入固定版本的 PF2e 本地静态规则。请先核实数据权限。")
    commands = parser.add_subparsers(dest="command", required=True)
    for verb in ("fetch", "build"):
        command = commands.add_parser(verb)
        command.add_argument("--private", action="store_true", required=True,
                             help="确认你有权将选定的规则源文件用于本机私用，不能据此公开发布")
        if verb == "build":
            command.add_argument("source", type=Path, help="原始 packs/pf2e 目录或本命令生成的规则 ZIP")
        command.add_argument("destination", type=Path, help="新的文件路径")
    args = parser.parse_args()
    result = fetch(args.destination, private=args.private) if args.command == "fetch" else build(
        args.source, args.destination, private=args.private)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
