"""World Info for new classic adventures. No access to chat, model tools or other games."""
from collections import deque
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
from typing import NamedTuple
import uuid

from lore_context import ContextBudgetError, LoreContextBuilder
from lore_import import import_book
import lore_shelf
import trpg_lore as library

VERSION = 4
EDITION = "classic-worldinfo-1"
ENV = "AGENTBOARD_CLASSIC_LORE"
CAPACITY = 16384
MAX_CONTEXT = 131072
DEFAULT_OUTPUT = 2048
FRAME_RESERVE = 256
LORE_RESERVE = 96
PREVIEW = CAPACITY - DEFAULT_OUTPUT
LOCAL_TITLE = "本机世界书"
_VERIFIED = deque(maxlen=128)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


class Catalog(NamedTuple):
    builder: LoreContextBuilder
    fingerprint: str
    names: dict
    restricted: frozenset
    private: library.PrivateBookFilter
    local_public: str
    hashes: tuple


def _key(path):
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("世界书路径无效")
    stat = path.stat()
    if stat.st_size > 64 * 1024 * 1024:
        raise ValueError("世界书超过 64 MiB")
    return path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_dev, stat.st_ino


def _files(c, local):
    paths = [_key(path) for path, _ in library.bound_files(c)]
    if local:
        file = Path(os.environ.get(ENV, ""))
        if file.suffix.lower() != ".json":
            raise ValueError("请选择已配置的本机世界书")
        paths.append(_key(file))
    return tuple(paths)


def _private(row):
    return (row.get("visibility") != "public" or row.get("scope") in ("gm", "character")
            or bool(row.get("actor")))


def _local_id(identifier):
    # Local UIDs can be meaningful private titles. IDs also appear in timers
    # and public diagnostics, so never project the original value there.
    return "local:" + hashlib.sha256(identifier.encode()).hexdigest()[:32]


@lru_cache(maxsize=2)
def _local_source(file):
    converted = import_book(file[0].read_bytes(), namespace="local")
    rows = converted["entries"]
    return (rows, converted["report"]["source_sha256"],
            frozenset(r["campaign"] for r in rows if "campaign" in r),
            frozenset(r["actor"] for r in rows if "actor" in r))


@lru_cache(maxsize=1)
def _uploaded(shelf, story):
    rows = tuple(lore_shelf.entries(shelf.files, "classic", story))
    return (rows, frozenset(r["campaign"] for r in rows if "campaign" in r),
            frozenset(r["actor"] for r in rows if "actor" in r))


@lru_cache(maxsize=12)
def _uploaded_scope(shelf, story):
    # Keep the compact partition keys as long as the compiled index. Re-reading
    # a third campaign must not reparse every book on each lobby refresh.
    return _uploaded(shelf, story)[1:]


@lru_cache(maxsize=12)
def _catalog(story, books, reference, local, files, campaign, actors, shelf=None):
    selection = dict(story=story, books=list(books), reference=reference)
    entries, names, private, local_public = [], {}, [], []
    hashes = []
    for path, loaded in library.bound_files(selection):
        raw = path.read_bytes()
        doc = json.loads(raw.decode("utf-8-sig"))
        hashes.append(hashlib.sha256(raw).hexdigest())
        if isinstance(loaded, tuple):  # The opt-in GM reference collection.
            current = tuple(dict(row, volume=book["title"]) for book in doc["books"] for row in book["entries"])
            if doc.get("visibility") != "gm_reference" or current != loaded:
                raise ValueError("古籍已变化")
            continue
        if doc != loaded:
            raise ValueError("剧本资料已变化")
        if doc["visibility"] == "gm_only":
            continue  # Structured hints stay in the GM-only path.
        key = doc["id"]
        converted = import_book(raw, namespace=key)
        for row in converted["entries"]:
            # A supplement provides lore, not another adventure's plot.
            if row["uid"] == "__always__" and key != story:
                continue
            if _private(row):
                raise ValueError("内置公开书不应含私密字段")
            names[row["id"]] = doc["title"]
            entries.append(dict(row, scan_depth=8))
    if local:
        # The file and all its metadata are local administrator choices. Do not
        # turn user-supplied source strings or file paths into outward links.
        rows, fingerprint, _, _ = _local_source(files[-1])
        hashes.append(fingerprint)
        for row in rows:
            if (row.get("world", "classic") != "classic" or row.get("scene", story) != story
                    or row.get("campaign", campaign) != campaign
                    or "actor" in row and row["actor"] not in actors):
                continue
            if _private(row):
                private.append(row["text"])
                # Private titles are stripped from projections. A title that
                # repeats a lookup term is not itself secret evidence.
                triggers = {*row["keywords"], *row["aliases"], *row["secondary"]}
                if (row["title"] != row["id"] and library._normalize(row["title"]).strip()
                        not in {library._normalize(word).strip() for word in triggers}):
                    private.append(row["title"])
            else:
                local_public.extend((row["text"], *row["keywords"], *row["aliases"]))
            key = _local_id(row["id"])
            names[key] = LOCAL_TITLE
            entries.append(dict(row, id=key, links=[_local_id(x) for x in row["links"]],
                                source=LOCAL_TITLE, title=LOCAL_TITLE))
    if shelf:
        for row in _uploaded(shelf, story)[0]:
            if (row.get("campaign", campaign) != campaign
                    or "actor" in row and row["actor"] not in actors):
                continue
            if _private(row):
                private.append(row["text"])
            else:
                local_public.extend((row["text"], *row["keywords"], *row["aliases"]))
            names[row["id"]] = row["title"]
            entries.append(row)
    if _files(selection, local) != files:
        raise ValueError("读取时资料已变化")
    fingerprint = digest([EDITION, selection, local, hashes, *(shelf or ())])
    protected = library.PrivateBookFilter(story, "", private, preserve_symbols=True)
    if local_public:
        library.guard_public(dict(selection, truth="", goals=[]), local_public)
    if private and (any(protected.overlaps(text) for text in local_public)
                    or any(protected.overlaps(text) for row in entries if not row["id"].startswith(("local:", "shelf:"))
                           for text in (row["text"], row["source"], *row["keywords"]))):
        raise ValueError("本机世界书公开条目包含私人资料")
    # Normalize public facts once for the opening conflict check on every read.
    # _compact keeps only letters and digits, so a match cannot span two facts.
    public = "\0".join(map(library._compact, local_public))
    builder = LoreContextBuilder(entries, max_depth=2, max_nodes=32, reuse_private_space=True)
    return Catalog(builder, fingerprint, names,
                   frozenset(row["id"] for row in entries if _private(row)), protected, public, tuple(hashes))


def _bound(c, local, files):
    # Reuse the same index across tables with the same applicable scope.
    # Don't keep a campaign identifier or model names in the normal cache key.
    campaigns, names = frozenset(), frozenset()
    if local:
        _, _, campaigns, names = _local_source(files[-1])
    shelf = c["lore"].get("shelf")
    if "shelf" in c["lore"]:
        lore_shelf.files(c["lore"])
        ids, seats = _uploaded_scope(shelf, c["story"])
        campaigns, names = campaigns | ids, names | seats
    lineage = c["lore"]["lineage"]
    campaign = lineage if lineage in campaigns else ""
    actors = names.intersection(f"p{i+1}" for i in range(len(c["seats"])))
    return _catalog(c["story"], tuple(c["books"]), c["reference"], local, files, campaign, actors, shelf)


def _load(c, local, *, fresh=False):
    try:
        files = _files(c, local)
        catalog = _bound(c, local, files)
        if fresh:
            # Timestamps alone cannot detect an in-place same-size edit on Windows.
            actual = tuple(hashlib.sha256(path.read_bytes()).hexdigest() for path, *_ in files)
            if actual != catalog.hashes:
                _catalog.cache_clear()
                _local_source.cache_clear()
                catalog = _bound(c, local, files)
                if actual != catalog.hashes:
                    raise ValueError("读取时资料已变化")
        return catalog
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError):
        raise library.VersionConflict("经典世界书不可用，请核对资料和版本") from None


def verify(c, *, fresh=False):
    local = c["lore"]["local"]
    if (type(local) is not bool or c["version"] != VERSION or c["ruleset_id"] != "classic"
            or c["ruleset_version"] != "classic-1" or c["worldbook_version"] != EDITION):
        raise library.VersionConflict("经典战役需要其他版本的动态世界书")
    catalog = _load(c, local, fresh=fresh)
    if not fresh and catalog.fingerprint != c["dataset_fingerprint"]:
        catalog = _load(c, local, fresh=True)
    if catalog.fingerprint != c["dataset_fingerprint"]:
        raise library.VersionConflict("经典战役世界书指纹不符，请恢复原资料")
    return catalog


def external(c):
    return c["lore"]["local"] or "shelf" in c["lore"]


def initialize(c, local=False, *, shelf=None):
    """Start the new timeline here. An imported checkpoint keeps all earlier events intact."""
    if type(local) is not bool or not (local or shelf or library.active(c)):
        raise ValueError("经典动态战役需要有效的世界书选项")
    lore = dict(lineage=uuid.uuid4().hex, local=local, offset=len(c["cards"]) + len(c["history"]),
                limits=[], timers={})
    if shelf:
        lore["shelf"] = shelf
    catalog = _load(dict(c, lore=lore), local, fresh=True)
    current = dict(c, version=VERSION, ruleset_id="classic", ruleset_version="classic-1",
                   worldbook_version=EDITION, dataset_fingerprint=catalog.fingerprint, lore=lore)
    guard(current, [c["title"], c["premise"], *(c["hero"].values() if c["hero"] else ())], catalog)
    _check_views(current, catalog, c["turn"])
    if shelf:
        _check_views(current, catalog, c["rounds"] * len(c["seats"]))
    return current


def guard(c, texts, catalog=None):
    if c.get("version") != VERSION:
        return
    # Every possible outcome must remain a valid event before a die is used.
    texts = [t for t in texts if isinstance(t, str)]
    if any("\x00" in text for text in texts):
        raise ValueError("世界书事件含无效字符")
    if not external(c):
        return
    book = catalog or verify(c)
    if any(book.private.overlaps(t) for t in texts):
        raise ValueError("回复包含主持或其他席位的私密资料")


def guard_opening(c, truth, goals):
    if c.get("version") == VERSION and external(c):
        catalog = verify(c)
        guard(c, [truth, *goals], catalog)
        if any(word and word in catalog.local_public for word in map(library._compact, [truth, *goals])):
            raise ValueError("私人设定与公开世界书重合，请重新生成")


def _events(c):
    # Oldest to newest, unmodified. Only committed, public text participates.
    if c["history"]:
        return [row["text"] for row in c["history"][-128:]]
    return [c["premise"], *(" ".join(row[k] for k in ("name", "job", "trait", "bond"))
                            for row in c["cards"])]


def _build(c, catalog, viewer, limit=PREVIEW, *, query=None, turn=None):
    if type(limit) is not int or not 1 <= limit <= MAX_CONTEXT:
        raise ContextBudgetError("没有足够的世界书预算")
    state = c["lore"]
    return catalog.builder.build(
        _events(c) if query is None else [query], world="classic", scene=c["story"],
        campaign=state["lineage"], actor=viewer if viewer.startswith("p") and viewer != "public" else "",
        gm=viewer == "gm", turn=c["turn"] if turn is None else turn,
        state=state["timers"].get(viewer) if query is None else None,
        context_tokens=limit, reserve=0, max_hits=10, include_events=False, include_constants=query is None)


def _entry(catalog, hit):
    tags = {"constant": "常驻", "sticky": "延续", "link": "关联"}
    return dict(book=catalog.names[hit["id"]], keyword=hit["keyword"] or tags.get(hit["reason"], "情景"),
                text=hit["text"])


def _public(catalog, result):
    hits = result["hits"]
    if any(h["id"] in catalog.restricted for h in hits):
        raise ValueError("不能公开受限条目")
    details = [{k: h[k] for k in ("id", "source", "reason", "truncated")} for h in hits]
    # Keep elapsed time out of the stable campaign view shared by the two hosts.
    diag = result["diagnostics"]
    return dict(worldbook=[_entry(catalog, h) for h in hits],
                lore=dict(version=EDITION, hits=details, tokens=diag["tokens"],
                          filtered=diag["filtered"], nodes=diag["nodes"]))


def preview(c):
    catalog = verify(c)
    return _public(catalog, _build(c, catalog, "public"))


def personal(c):
    if not external(c) or None not in c["seats"]:
        return []
    catalog = verify(c)
    viewer = "p" + str(c["seats"].index(None) + 1)
    return [_entry(catalog, h) for h in _build(c, catalog, viewer)["hits"]
            if h["id"] in catalog.restricted]


def browse(c, query):
    if not isinstance(query, str) or not query.strip() or len(query) > 100:
        raise ValueError("请输入 1 至 100 字的公开设定关键词")
    catalog = verify(c)
    result = _build(c, catalog, "public", query=query.strip())
    return dict(_public(catalog, result), diagnostics=result["diagnostics"], turn=c["turn"])


def _viewer(task, seat):
    if task == "ended":
        return "public"
    if task in ("act", "human"):
        return f"p{seat}"
    # Cards are public, even when the GM is asked to make a human's character.
    return "cards" if task == "character" else "gm"


def _selection(c, catalog, viewer, limit):
    actual = _build(c, catalog, viewer, limit)
    timers = {viewer: actual["state"], "public": _build(c, catalog, "public")["state"]}
    return actual["hits"], timers


def inject(c, task, seat, payload, limit):
    """Return the exact timers for this input, without changing a live campaign."""
    catalog = verify(c, fresh=True)
    viewer = _viewer(task, seat)
    hits, timers = _selection(c, catalog, viewer, limit)
    public, private = [], []
    for hit in hits:
        # The core setting already occupies the mandatory premise field.
        if hit["id"] == c["story"] + ":__always__" and hit["text"] == c["premise"]:
            continue
        dest = private if hit["id"] in catalog.restricted else public
        dest.append(_entry(catalog, hit))
    if public:
        payload["worldbook"] = public
    if private:
        if viewer == "gm":
            payload.setdefault("narrator", {})["lore"] = private
        else:
            payload["personal_lore"] = private
    return limit, timers


def _check_views(c, catalog, turn):
    _build(c, catalog, "public", turn=turn)
    # AI seats may have larger private entries than the human preview can hold.
    # Even the largest model still needs room for the response and request envelope.
    ceiling = MAX_CONTEXT - DEFAULT_OUTPUT - FRAME_RESERVE - LORE_RESERVE
    for viewer, seat in [("gm", c["gm"]), *((f"p{i+1}", who) for i, who in enumerate(c["seats"]))]:
        capacity = PREVIEW if seat is None or c["mode"] == "demo" else ceiling
        _build(c, catalog, viewer, capacity, turn=turn)


def preflight(c, task, capture):
    """Delayed constants must fit before a judge can consume a die."""
    if task == "judge":
        catalog = verify(c)
        # This action may itself have activated a sticky entry. Include it in
        # next turn's mandatory set before allowing the host to roll the die.
        timers = {**c["lore"]["timers"], **capture[1]}
        next_view = dict(c, lore=dict(c["lore"], timers=timers))
        _check_views(next_view, catalog, c["turn"] + 1)


def record(c, capture):
    """Only called on a successful draft, in the same transaction as its event."""
    limit, timers = capture
    c["lore"]["limits"].append(limit)
    c["lore"]["timers"].update(timers)
    # A view must be readable after writing, including on a second host.
    preview(c)
    personal(c)


def verify_transition(c, previous):
    """Check one activation against the independently verified current row."""
    old = previous["lore"]
    new = c["lore"]
    fixed = ("story", "books", "reference", "title", "seats", "mode", "gm", "seed", "hero",
             "rounds", "premise", "sentence_from", "dataset_fingerprint")
    if (set(c) != set(previous) or any(c[key] != previous[key] for key in fixed)
            or previous["goals"] and (c["truth"], c["goals"]) != (previous["truth"], previous["goals"])):
        raise ValueError("本次推进不能改写开局资料")
    if len(previous["cards"]) < len(previous["seats"]):
        viewer = "cards"
        intact = c["cards"] and c["cards"][:-1] == previous["cards"] and c["history"] == previous["history"]
    else:
        if not c["history"]:
            raise ValueError("缺少本次世界书记录")
        event = c["history"][-1]
        viewer = _viewer(event["kind"], event["seat"])
        intact = c["history"][:-1] == previous["history"] and c["cards"] == previous["cards"]
        for seat, done in enumerate(previous["achieved"], 1):
            if c["achieved"][seat-1] != done and (done or event["kind"] != "outcome" or event["seat"] != seat):
                raise ValueError("不能改写其他步骤的秘密任务进度")
    if not intact or len(new["limits"]) != len(old["limits"]) + 1:
        raise ValueError("本次推进不能改写已经保存的历史")
    catalog = verify(c)
    if viewer == "cards":
        guard(c, c["cards"][-1].values(), catalog)
    else:
        reason = event.get("reason", "")
        guard(c, (event["text"], reason, reason + event["text"]), catalog)
    _, timers = _selection(previous, catalog, viewer, new["limits"][-1])
    expected = dict(old, limits=[*old["limits"], new["limits"][-1]], timers={**old["timers"], **timers})
    if digest(expected) != digest(new):
        raise ValueError("本次世界书计时与原进度不符")
    preview(c)
    personal(c)
    stamp = digest(c)
    verify(c, fresh=True)
    _VERIFIED.append(stamp)


def validate(c):
    """Rebuild each actor's timers from the published prefix and its saved effective budget."""
    catalog = verify(c, fresh=True)
    state = c["lore"]
    offset, limits = state["offset"], state["limits"]
    n = len(c["cards"])
    total = n + len(c["history"])
    if (set(state) - {"shelf"} != {"lineage", "local", "offset", "limits", "timers"}
            or not re.fullmatch(r"[a-f0-9]{32}", state["lineage"])
            or type(offset) is not int or not 0 <= offset <= total
            or not isinstance(limits, list) or len(limits) != total - offset
            or type(c["sentence_from"]) is not int or not 0 <= c["sentence_from"] <= max(0, offset-n)
            or not (external(c) or library.active(c)) or external(c) and offset):
        raise ValueError("经典世界书进度不完整")
    stamp = digest(c)
    if stamp in _VERIFIED:
        return
    guard(c, [c["title"], c["premise"], *(c["hero"].values() if c["hero"] else ()),
              *(value for row in c["cards"] for value in row.values()),
              *(row["text"] for row in c["history"])], catalog)
    shadow = dict(state, timers={})
    for position, limit in enumerate(limits, offset):
        if position < n:
            viewer = "cards"
        else:
            event = c["history"][position-n]
            viewer = _viewer(event["kind"], event["seat"])
        end = max(0, position-n)
        prefix = dict(c, lore=shadow, cards=c["cards"][:position], history=c["history"][:end],
                      turn=max(0, end-1) // 2)
        _, timers = _selection(prefix, catalog, viewer, limit)
        shadow["timers"].update(timers)
    if digest(shadow) != digest(state):
        raise ValueError("世界书计时与已提交记录不符")
    preview(c)
    personal(c)
    _VERIFIED.append(stamp)
