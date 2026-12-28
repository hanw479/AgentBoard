"""Fixed public rules, scoped lore and an optional immutable local library for one PF2e encounter."""
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache, wraps
import os
from pathlib import Path
import sqlite3
from threading import local
from typing import NamedTuple

from lore_context import LoreContextBuilder
import lore_shelf
import pf_engine as engine
from pf_library import digest, parse, read, starter
from pf_rules import RuleResolver, VERSION
from trpg_lore import PrivateBookFilter, VersionConflict, _compact

_HARBOR = Path(__file__).with_name("pf_sources") / "harbor.json"
_WORLD = "golarion"
_SCENE = "harbor"
PREMISE = ("格拉里昂 · 阿布萨洛姆港。探险家协会正在物色护船人，最后一场演武设在系满缆绳的浮台上。"
           "擂台守卫已就位。小队先手，三分钟内击退守卫即通过，生命归零的选手退出演武。")
_THREAD = local()
DEFAULT_TOKENS = 16384


class WorldIndex(NamedTuple):
    builder: LoreContextBuilder
    version: str
    fingerprint: str
    links: dict
    hidden: PrivateBookFilter
    private_ids: frozenset
    categories: dict
    uploaded_public: str


class Material(NamedTuple):
    pin: dict
    resolver: RuleResolver
    index: WorldIndex


def _file_key(variable):
    value = os.environ.get(variable)
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise VersionConflict("请恢复本机配置的规则库或世界书文件")
    if any(Path(str(path) + suffix).exists() for suffix in ("-journal", "-wal", "-shm")):
        raise VersionConflict("本机索引仍在写入，请提供完整离线副本")
    stat = path.stat()
    return (path, stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_dev, stat.st_ctime_ns)


def _live_rules(extended):
    """Do not share SQLite connections across workers or expose filenames to a model."""
    key = _file_key("AGENTBOARD_PF_RULES") if extended else None
    if extended and not key:
        raise VersionConflict("该战役绑定了扩展规则库，请恢复相同版本")
    if getattr(_THREAD, "key", False) != key:
        resolver = RuleResolver(key[0]) if key else RuleResolver()
        # A stage may hold the previous connection while a live precommit check
        # observes a new configuration. Keep it alive through that stage.
        previous = getattr(_THREAD, "resolver", None)
        active = getattr(_THREAD, "material", None)
        if previous and (not active or active.resolver is not previous):
            previous.close()
        _THREAD.key, _THREAD.resolver = key, resolver
    return _THREAD.resolver


def rules(extended=False):
    material = getattr(_THREAD, "material", None)
    if material is None:
        return _live_rules(extended)
    if extended != material.pin["extended_rules"]:
        raise VersionConflict("不能在战役步骤内切换规则库")
    return material.resolver


@lru_cache(maxsize=1)
def references():
    """Verify background cross-references separately. They never grant an action."""
    refs = {}
    for remaster in (False, True):
        with RuleResolver(remaster=remaster) as source:
            for item in starter()["entries"]:
                for spec in item["references"]:
                    if spec["edition"] is not remaster:
                        continue
                    row = source.get(spec["stable_id"], spec["kind"])
                    if (row["name"] != spec["name"] or row["version"] != VERSION
                            or row["remaster"] is not remaster):
                        raise VersionConflict("世界书关联项的版本或名称不符")
                    refs[row["stable_id"]] = row
    return refs


def _core(overrides):
    for rec in starter()["entries"]:
        uid = rec["id"]
        name = uid.split(":")[-1]
        expansion = {"absalom": ["golarion:lore:pathfinder-society", "harbor:stone"],
                     "pathfinder-society": ["golarion:lore:absalom"]}
        aliases = {"absalom": ["阿布萨罗姆", "阿布萨隆", "科托斯"],
                   "golarion": ["戈拉里昂"], "inner-sea": ["内海"]}
        if uid in overrides:
            entry = dict(overrides[uid])
        else:
            entry = dict(id=uid, title=rec["title"], keywords=rec["keywords"], text=rec["text"],
                         priority=90, constant=name == "golarion", source=rec["sources"][0],
                         scope="world", visibility="public", world=_WORLD)
        entry.update(links=expansion.get(name, []), aliases=aliases.get(name, []))
        entry.setdefault("scan_depth", 8)
        if name == "absalom":
            entry["sticky"] = 2
        yield entry


def _private(entry):
    return (entry.get("visibility", "public") != "public" or
            entry.get("scope") in ("character", "gm") or bool(entry.get("actor")))


@lru_cache(maxsize=4)
def _books(key, revision, shelf=None):
    doc = parse(_HARBOR.read_bytes())
    entries, links = [], {}
    categories = {"system:edition": "index"}
    for rec in doc["entries"]:
        item = {k: rec[k] for k in rec if k not in ("category", "rule_ids", "geo")}
        item.update(world=_WORLD)
        item.setdefault("scope", "world")
        item.setdefault("scan_depth", 8)
        if rec["category"] == "scene" and item["scope"] == "world":
            item.update(scope="scene", scene=_SCENE)
        entries.append(item)
        links[rec["id"]] = tuple(rec["rule_ids"])
        categories[rec["id"]] = rec["category"]
    entries.append(dict(id="system:edition", title="规则版本", constant=True, priority=110,
                        text=f"PF2e {engine.RULESET_VERSION} · {VERSION}。只执行本场开放的动作。",
                        source="AgentBoard"))
    extra, additional = "", []
    if key:
        additional, extra = read(key[0])
    overrides = {}
    for entry in additional:
        if not entry["id"].startswith("golarion:lore:"):
            entries.append(entry)
        elif _private(entry):
            # A private variant never displaces or changes the links of the public constant.
            entries.append(dict(entry, id="local:" + entry["id"]))
        else:
            overrides[entry["id"]] = entry
    for entry in _core(overrides):
        slug = entry["id"].split(":")[-1]
        categories[entry["id"]] = {"golarion": "world", "absalom": "city", "world-map": "index",
                                    "rules-layer": "index", "pathfinder-society": "organization"}.get(slug, "region")
        entries.append(entry)
    for entry in additional:
        if entry["id"].startswith("geo:"):
            categories[entry["id"]] = "city" if entry["id"].startswith("geo:cities:") else "location"
    # Uploads are background facts only. They cannot replace an official entry
    # or populate the separately verified rule/evidence links.
    uploaded = list(lore_shelf.entries(shelf.files, _WORLD, _SCENE)) if shelf else []
    entries.extend(uploaded)
    builder = LoreContextBuilder(entries, max_depth=2, max_nodes=32)
    private_ids = frozenset(r["id"] for r in entries if _private(r))
    hidden = PrivateBookFilter(_SCENE, PREMISE, [
        text for r in entries if r["id"] in private_ids
        for text in (r["text"], "" if r["id"].startswith("shelf:") else r.get("title", "")) if text
    ], preserve_symbols=bool(shelf))
    public = ""
    if uploaded:
        def facts(rows):
            for row in rows:
                if row["id"] not in private_ids:
                    yield from (row["text"], *row.get("keywords", ()), *row.get("aliases", ()))
        if any(hidden.overlaps(text) for text in facts(entries)):
            raise ValueError("公开世界书含有私人资料")
        public = "\0".join(map(_compact, facts(uploaded)))
    version = digest([doc, starter(), extra, *(shelf or ())])
    return WorldIndex(builder, doc["version"], version, links, hidden, private_ids, categories, public)


def _live_books(extended, shelf=None):
    key = _file_key("AGENTBOARD_PF_LIBRARY") if extended else None
    if extended and not key:
        raise VersionConflict("该战役绑定了本地世界书，请恢复相同版本")
    revision = _HARBOR.stat().st_mtime_ns
    result = _books(key, revision, shelf)
    if (revision != _HARBOR.stat().st_mtime_ns or
            extended and key != _file_key("AGENTBOARD_PF_LIBRARY")):
        raise VersionConflict("读取期间世界书索引发生变化")
    return result


def books(extended=False):
    material = getattr(_THREAD, "material", None)
    if material is None:
        return _live_books(extended)
    if extended != material.pin["extended_world"]:
        raise VersionConflict("不能在战役步骤内切换世界书")
    return material.index


def _live(extended_rules, extended_world, shelf=None):
    try:
        resolver = _live_rules(extended_rules)
        if shelf is not None and not isinstance(shelf, lore_shelf.Binding):
            raise VersionConflict("缺少锁定的世界书快照")
        index = _live_books(extended_world, shelf)
        references()
        for uid in {uid for group in index.links.values() for uid in group}:
            resolver.get(uid)
        pin = dict(ruleset_id=engine.RULESET_ID, ruleset_version=engine.RULESET_VERSION,
                   rules_version=VERSION, dataset_fingerprint=resolver.fingerprint,
                   worldbook_id=_WORLD, worldbook_version=index.version, worldbook_hash=index.fingerprint,
                   extended_rules=extended_rules, extended_world=extended_world)
        if shelf:
            pin["shelf"] = shelf
        return Material(pin, resolver, index)
    except VersionConflict:
        raise
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, sqlite3.Error) as exc:
        raise VersionConflict("PF2e 规则或世界书校验失败，请核对指定版本") from exc


def lock(extended_rules=False, extended_world=False, *, shelf=None):
    return _live(extended_rules, extended_world, shelf).pin


def verify(pin):
    """Always check the current configuration, even if the caller is using a snapshot."""
    if not isinstance(pin, dict) or any(type(pin.get(k)) is not bool for k in ("extended_rules", "extended_world")):
        raise VersionConflict("战役缺少完整版本标记")
    material = _live(pin["extended_rules"], pin["extended_world"], pin.get("shelf"))
    if pin != material.pin:
        raise VersionConflict("规则版本、数据集或世界书指纹不符，请恢复原版本")
    return material


@contextmanager
def using(pin):
    """A worker owns a read-only resolver and an immutable index until its stage finishes."""
    active = getattr(_THREAD, "material", None)
    if active is not None:
        if active.pin != pin:
            raise VersionConflict("当前步骤不能跨版本访问资料")
        yield
        return
    material = verify(pin)
    _THREAD.material = material
    try:
        yield
    finally:
        del _THREAD.material
        if material.resolver is not _THREAD.resolver:
            material.resolver.close()


def pinned(fn):
    @wraps(fn)
    def call(c, *args, **kwargs):
        with using(c.get("pin")):
            return fn(c, *args, **kwargs)
    return call


def overview():
    return dict(id=engine.RULESET_ID, title="PF2e · 港湾试炼", builds=engine.build_options(),
                choices=deepcopy(engine.OPTIONS), versions=lock(), max_rounds=engine.MAX_ROUNDS,
                local_rules=bool(os.environ.get("AGENTBOARD_PF_RULES")),
                local_world=bool(os.environ.get("AGENTBOARD_PF_LIBRARY")))


def evidence(resolver, ids):
    """Only normalized, pinned mechanical fields. No imported descriptions, macros or scripts."""
    result = []
    for uid in dict.fromkeys(ids):
        row = resolver.get(uid)
        if row["version"] != VERSION or row["remaster"] is not True:
            raise VersionConflict("行动需要其他版本的规则")
        result.append({k: row[k] for k in ("stable_id", "name", "kind", "action_cost", "level",
                                           "publication", "hash", "version", "source", "mechanics",
                                           "prerequisites", "traits", "license", "remaster")})
    return result


def context(c, viewer="public", *, character=None, required=(), tokens=DEFAULT_TOKENS,
            reserve=2048, settled=None, preview=False):
    """The same adapter can be a seat, the opposing NPC and the narrator, never the same view."""
    builder = books(c["pin"]["extended_world"]).builder
    history = [c["premise"]] if len(c["history"]) < 8 else []
    for item in c["history"][-128:]:
        history.append((item["event"]["text"] + "\n" if "event" in item else "") + item["text"])
    if settled:
        history.append(settled["text"])
    turn = settled["sequence"] if settled else c["combat"]["sequence"]
    state = c["public_before"] if preview and viewer == "public" else c["timers"].get(viewer)
    return builder.build(history, world=_WORLD, campaign=c["lineage"], scene=_SCENE,
                         actor="" if viewer in ("public", "gm", "narrator") else viewer, gm=viewer == "gm",
                         turn=turn, state=state, rules=list(required), character=character,
                         context_tokens=tokens, reserve=reserve, max_hits=10)


def public_lore(c, result):
    index = books(c["pin"]["extended_world"])
    if any(hit["id"] in index.private_ids for hit in result["hits"]):
        raise ValueError("不能公开私有命中")
    cross = {r["id"]: r["references"] for r in starter()["entries"]}
    labels = {"constant": "常驻", "link": "关联", "sticky": "延续"}
    return [dict(id=h["id"], category=index.categories.get(h["id"], "lore"),
                 book=h["title"] or "世界书", keyword=h["keyword"] or labels.get(h["reason"], "情景"), text=h["text"],
                 source=h["source"], reason=h["reason"], truncated=h["truncated"],
                 references=deepcopy(cross.get(h["id"], [])), rule_ids=list(index.links.get(h["id"], ())))
            for h in result["hits"]]


def labels(c, ids):
    resolver = rules(c["pin"]["extended_rules"])
    result = {}
    for uid in sorted(set(ids)):
        row = resolver.get(uid)
        result[uid] = next(iter(row["aliases"]), row["name"])
    return result


@pinned
def browse(c, query):
    """A human's one-off public search never changes a campaign timer or enters a model prompt."""
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 100 or len(query) > 100:
        raise ValueError("请输入 1 至 100 字的公开设定关键词")
    found = books(c["pin"]["extended_world"]).builder.build(
        [query], world=_WORLD, campaign=c["lineage"], scene=_SCENE,
        turn=c["combat"]["sequence"], context_tokens=DEFAULT_TOKENS, reserve=2048, max_hits=10,
        include_constants="shelf" not in c["pin"])
    hits = [r for r in public_lore(c, found) if r["reason"] != "constant"]
    return dict(worldbook=hits, diagnostics=found["diagnostics"],
                rule_names=labels(c, (uid for r in hits for uid in r["rule_ids"])))


@pinned
def lookup(c, query, kind=None, *, reference=False, filters=None):
    """Read-only exact and ranked lookup in this campaign's dataset. No prompts or chat memory."""
    allowed = {"level", "rank", "rarity", "trait", "tradition", "category", "spell_class"}
    if filters is None:
        filters = {}
    if (not isinstance(filters, dict) or set(filters) - allowed or any(v is None for v in filters.values())
            or type(reference) is not bool or not isinstance(query, str) or len(query) > 100 or
            (not query.strip() and not filters and not kind) or
            kind is not None and (not isinstance(kind, str) or not 1 <= len(kind) <= 32)):
        raise ValueError("请输入有效的规则名、编号或筛选条件")
    resolver = rules(c["pin"]["extended_rules"])
    query = query.strip()
    if reference is True:
        # Only a pinned, exact cross-reference can opt into an older edition.
        if filters or query not in references() or (kind and references()[query]["kind"] != kind):
            raise ValueError("未知的世界书关联编号")
        rows = [references()[query]]
    elif query.startswith("pf2e:"):
        if filters:
            raise ValueError("按稳定编号读取时不能附加属性筛选")
        rows = [resolver.get(query, kind)]
    else:
        rows = resolver.search(query, kind=kind, limit=8, **filters)
    fields = ("stable_id", "kind", "name", "aliases", "version", "source", "publication", "hash", "license",
              "original_id", "hash_scope", "action_type", "level", "traits", "prerequisites", "action_cost",
              "rarity", "traditions", "remaster",
              "links", "mechanics", "unsupported")
    return dict(results=[{k: deepcopy(r[k]) for k in fields} for r in rows], version=VERSION,
                reference=reference, mode="reference" if reference else resolver.diagnostics["mode"])
