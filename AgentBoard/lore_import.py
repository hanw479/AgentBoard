"""Convert local AgentBoard or World Info JSON into inert, namespaced lore data only."""
import argparse
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

from lore_context import _LOGIC, _OTHER_ACCESS, _access, _compile, _flag, _integer, _terms, _text

_MAX_BYTES = 64 * 1024 * 1024
MAX_UPLOAD_ROWS = 50_000
MAX_UPLOAD_LINKS = 50_000
MAX_PROJECTION = 64 * 1024 * 1024
_SCOPE = {"world", "campaign", "scene", "actor", "scope", "visibility"}
_CONTROL = _SCOPE | {"constant", "sticky", "cooldown", "delay", "enabled", "disable", "disabled",
                     "caseSensitive", "matchWholeWords", "scanDepth", "selectiveLogic",
                     "selective", "probability", "useProbability"}
_KNOWN = _CONTROL | {"id", "uid", "keywords", "keys", "key", "aliases", "text", "content",
                     "priority", "order", "insertion_order", "title", "name", "comment",
                     "secondary", "keysecondary", "secondary_keys", "logic", "links",
                     "source", "source_url", "case_sensitive", "whole_words", "scan_depth"}
_VISIBILITY = ("public", "character", "gm")
_BLOCKED = (_OTHER_ACCESS - {"characterFilter"}) | {"triggers", "delayUntilRecursion"}


def _unique(items):
    pairs = dict(items)
    if len(pairs) != len(items):
        raise ValueError("世界书存在重复 JSON 字段")
    return pairs


def _json(data):
    original = None
    if isinstance(data, (str, bytes)):
        raw = data if isinstance(data, bytes) else data.encode()
        if len(raw) > _MAX_BYTES:
            raise ValueError("世界书超过 64 MiB")
        original = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    # Also check for unpaired surrogates and nonfinite numbers in inert fields.
    raw = json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    if len(raw) > _MAX_BYTES or not isinstance(data, dict):
        raise ValueError("世界书应为不超过 64 MiB 的 JSON 对象")
    return (data if original else deepcopy(data)), original, hashlib.sha256(raw).hexdigest()


def _one(row, *keys, default=None):
    found = [row[k] for k in keys if k in row]
    if not found:
        return default
    if len(found) > 1:
        raise ValueError("世界书含义相同的字段不能重复指定")
    return found[0]


def _controls(item):
    extra = item.get("extensions", {})
    if not isinstance(extra, dict):
        raise ValueError("世界书扩展字段无效")
    if _CONTROL & extra.keys() & item.keys():
        raise ValueError("世界书扩展与条目重复指定控制字段")
    values = {k: extra[k] for k in _CONTROL if k in extra}
    values.update(item)
    return values


def _blocked(row, *, upload=False):
    """Don't silently drop access filters or broaden unsupported activation conditions."""
    ext = row.get("extensions", {})
    for data in (row, ext, ext.get("agentboard", {})):
        if not isinstance(data, dict):
            raise ValueError("世界书扩展字段无效")
        if (any(data.get(k) for k in _BLOCKED)
                or upload and any(data.get(k) for k in ("vectorized", "use_regex", "useRegex"))):
            return "unsupported_filter"
        target = data.get("characterFilter")
        if target and (not isinstance(target, dict)
                       or set(target) - {"names", "tags", "isExclude"} or any(target.values())):
            return "unsupported_filter"
    agent = ext.get("agentboard", {})
    if (set(agent) & (_SCOPE - {"scope"})
            or agent.get("scope", "campaign_sharing") != "campaign_sharing"):
        return "unsupported_scope"
    enabled = _flag(row.get("enabled", True))
    disabled = _flag(row.get("disable", False))
    if _flag(row.get("disabled", False)) or not enabled or disabled:
        return "disabled"
    if _flag(row.get("useProbability", True)) and _integer(row.get("probability", 100), 0, 100) != 100:
        return "probability"


def _identifier(uid, namespace):
    if type(uid) is int:
        _integer(uid, 0, 2**53 - 1)
    else:
        _text(uid)
    if str(uid).strip() != str(uid):
        raise ValueError("世界书原始编号格式无效")
    return _text(f"{namespace}:{uid}")


def _terms_in(value):
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",") if part.strip()]
    return list(_terms(value))


def _uses_pattern(row):
    # Commas may occur inside a regex; check the original field, before splitting.
    for field in ("keywords", "keys", "key", "secondary", "keysecondary", "secondary_keys", "aliases"):
        terms = row.get(field, [])
        for value in [terms] if isinstance(terms, str) else terms:
            if re.search(r"(?:^|,)\s*/.+?/[a-z]*\s*(?:,|$)", value):
                return True
    return False


def _constraints(book, item, visibility):
    scope = {k: book[k] for k in _SCOPE if k in book}
    for k in _SCOPE & item.keys():
        if k in scope and item[k] != scope[k] and not (k == "visibility" and scope[k] == "public"):
            raise ValueError("条目不能更改所属世界书的访问限制")
        scope[k] = item[k]
    # Unmarked external books are local GM notes until the operator opts in to sharing.
    if "visibility" not in scope:
        scope["visibility"] = visibility or ("character" if "actor" in scope else "gm")
    if visibility and visibility != "public":
        if scope["visibility"] not in ("public", visibility):
            raise ValueError("导入范围与资料可见范围冲突")
        scope["visibility"] = visibility
    _access(scope)
    return scope


def _convert(row, identifier, uid, scope, namespace, source):
    primary = _terms_in(_one(row, "keywords", "keys", "key", default=[]))
    secondary = _terms_in(_one(row, "secondary", "keysecondary", "secondary_keys", default=[]))
    aliases = _terms_in(row.get("aliases", []))
    logic = _one(row, "logic", "selectiveLogic", default=0)
    if type(logic) is int:
        logic = _LOGIC[_integer(logic, 0, 3)]
    if not _flag(row.get("selective", True)):
        secondary = []
    case = _one(row, "caseSensitive", "case_sensitive")
    whole = _one(row, "matchWholeWords", "whole_words")
    depth = _one(row, "scanDepth", "scan_depth")
    links = row.get("links", [])
    if not isinstance(links, list):
        raise ValueError("世界书关联必须是条目编号列表")
    body = _text(_one(row, "text", "content"), 1_000_000)
    title = _one(row, "title", "name", "comment", default=identifier)
    timing = {k: 0 if row.get(k) is None else row[k] for k in ("sticky", "cooldown", "delay")}
    record = dict(scope, id=identifier, uid=uid, title=title, text=body,
                  source=_one(row, "source", "source_url", default=source),
                  keywords=primary, aliases=aliases, secondary=secondary, logic=logic,
                  links=[_identifier(k, namespace) for k in links],
                  priority=_one(row, "priority", "order", "insertion_order", default=0),
                  case_sensitive=False if case is None else case,
                  whole_words=True if whole is None else whole,
                  scan_depth=128 if depth is None else depth,
                  constant=row.get("constant", False), **timing)
    _compile(record)
    reason = None
    if _uses_pattern(row):
        reason = "regex"
    if any("{{" in s or "<script" in s.casefold()
           for s in [identifier, title, body, record["source"], *primary, *aliases, *secondary]):
        reason = "macro_or_script"
    return record, reason


def _upload_controls(item):
    """Normalize optional editor fields only on the versioned upload path."""
    def fields(data):
        if not isinstance(data, dict):
            raise ValueError("世界书扩展字段无效")
        data = dict(data)
        for alias, key in (("character_filter", "characterFilter"),
                           ("delay_until_recursion", "delayUntilRecursion"),
                           ("use_probability", "useProbability"),
                           ("selective_logic", "selectiveLogic")):
            if alias in data:
                if key in data:
                    raise ValueError("世界书重复指定控制字段")
                data[key] = data.pop(alias)
        return data

    row = fields(item)
    ext = fields(row.get("extensions", {}))
    if "agentboard" in ext:
        ext["agentboard"] = fields(ext["agentboard"])
    row["extensions"] = ext
    for field in ("key", "keys", "keywords", "keysecondary", "secondary_keys", "secondary", "aliases"):
        if field in row and row[field] is None:
            row[field] = []
        if isinstance(row.get(field), list):
            row[field] = [v for v in row[field] if not isinstance(v, str) or v.strip()]
    # Character-book exports sometimes contain both a name and an editor comment.
    label = next((row[k] for k in ("title", "name", "comment") if row.get(k)), None)
    for key in ("title", "name", "comment"):
        row.pop(key, None)
    if label is not None:
        row["title"] = label
    return _controls(row)


def _upload_cost(book, doc, rows, controls):
    """Bound expansion *before* converting IDs or copying inherited scope fields."""
    count = len(rows) + int("always" in doc)
    if count > MAX_UPLOAD_ROWS:
        raise ValueError("单本世界书最多 50000 条，请按主题拆分")
    items = rows.values() if isinstance(rows, dict) else rows
    links = sum(len(item["links"]) for item in items if isinstance(item, dict)
                and isinstance(item.get("links"), list))
    if links > MAX_UPLOAD_LINKS:
        raise ValueError("单本世界书最多 50000 个关联，请减少重复链接")
    size = len(book) if isinstance(book, bytes) else len(json.dumps(book, ensure_ascii=False).encode())
    scope = {k: controls[k] for k in _SCOPE if k in controls}
    inherited = len(json.dumps(scope, ensure_ascii=False).encode())
    # A stored ID is 38 ASCII bytes plus framing. Allow for all defaulted
    # fields per row and a canonicalized list separator for each trigger.
    commas = sum(item[k].count(",") for item in items if isinstance(item, dict)
                 for k in ("keywords", "keys", "key", "secondary", "keysecondary", "secondary_keys", "aliases")
                 if isinstance(item.get(k), str))
    cost = size + count * (512 + inherited) + 42 * links + 3 * commas
    if cost > MAX_PROJECTION:
        raise ValueError("单本世界书的存档投影超过 64 MiB，请按主题拆分")
    return dict(links=links, projection=cost)


def import_book(book, *, namespace, visibility=None, upload=False):
    """Return entries, an operator-only compatibility report and inert original metadata.

    No network requests or filesystem I/O. IDs in links are always relative to this book.
    The caller binds any campaign-specific identifiers after conversion.
    """
    if not isinstance(namespace, str) or not re.fullmatch("[A-Za-z0-9_.-]{1,80}", namespace):
        raise ValueError("请指定独立的世界书命名空间")
    if visibility is not None and visibility not in _VISIBILITY:
        raise ValueError("导入可见范围无效")
    try:
        doc, original, digest = _json(book)
        rows = doc.pop("entries", None)
        if not isinstance(rows, (dict, list)) or len(rows) > 100_000:
            raise ValueError("entries 必须是数组或对象，且不超过 100000 条")
        read_controls = _upload_controls if upload else _controls
        controls = read_controls(doc)
        _access({k: controls[k] for k in _SCOPE & controls.keys()})
        cost = _upload_cost(book, doc, rows, controls) if upload else {}
        disabled = _blocked(controls, upload=upload)
        source = _text(doc.get("title") or doc.get("name") or namespace, 512)
        inert = {"book": doc, "entries": {}}
        unsupported = set(doc) - _CONTROL - {"id", "title", "name", "always"}
        skipped = Counter()
        enabled = []
        sequence = list(rows.items() if isinstance(rows, dict) else enumerate(rows))
        if "always" in doc:
            sequence.append(("__always__", {"text": doc["always"], "title": "" if upload else source,
                                             "constant": True}))
        for fallback, item in sequence:
            if not isinstance(item, dict):
                raise ValueError("世界书条目应为对象")
            row = read_controls(item)
            uid = _one(row, "uid", "id", default=fallback)
            identifier = _identifier(uid, namespace)
            if identifier in inert["entries"]:
                raise ValueError("世界书条目编号重复")
            constraints = _constraints(controls, row, visibility)
            blocked = _blocked(row, upload=upload)
            content = _one(row, "text", "content")
            if upload and (blocked or disabled or content is None or isinstance(content, str) and not content.strip()):
                reason = blocked or "empty"
            else:
                record, reason = _convert(row, identifier, uid, constraints, namespace, source)
                reason = reason or blocked
            unknown = {k: v for k, v in item.items() if k not in _KNOWN}
            unsupported.update(unknown)
            if disabled or reason:
                skipped[disabled or reason] += 1
                inert["entries"][identifier] = item
            else:
                inert["entries"][identifier] = unknown
                enabled.append(record)
        report = dict(format="object" if isinstance(rows, dict) else "array",
                      hash_basis="raw-bytes" if original else "canonical-json",
                      source_sha256=original or digest, canonical_sha256=digest,
                      total=len(sequence), enabled=len(enabled), disabled=sum(skipped.values()),
                      skipped=dict(skipped), unsupported=sorted(unsupported), **cost)
        return dict(entries=enabled, report=report, inert=inert)
    except (AttributeError, TypeError, RecursionError) as exc:
        raise ValueError("世界书字段格式无效") from exc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="仅在本机检查世界书。控制台只显示兼容报告。")
    parser.add_argument("book", type=Path)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--visibility", choices=("public", "gm"))
    parser.add_argument("--output", type=Path, help="新建本地转换文件，含私密条目和惰性原数据")
    args = parser.parse_args()
    with args.book.open("rb") as handle:
        payload = handle.read(_MAX_BYTES + 1)
    result = import_book(payload, namespace=args.namespace, visibility=args.visibility)
    if args.output:
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False)
    print(json.dumps(result["report"], ensure_ascii=False))
