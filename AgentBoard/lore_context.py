"""Compile literal lore triggers once. Build one audience's context without mutable session state."""
from collections import ChainMap, Counter
from copy import deepcopy
from dataclasses import dataclass
from heapq import merge
from itertools import product
import json
from time import perf_counter
import unicodedata


class ContextBudgetError(ValueError):
    """Mandatory data did not fit. The caller must increase capacity or split its query."""


def _integer(value, lo=0, hi=2**31 - 1):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError("世界书数值超出允许范围")
    return value


def _flag(value):
    if type(value) is not bool:
        raise ValueError("世界书开关应为布尔值")
    return value


def _text(value, limit=256, *, empty=False):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value or (not empty and not value.strip()):
        raise ValueError("世界书字段缺失或过长")
    value.encode("utf-8")
    return value


def _terms(rows):
    if not isinstance(rows, (tuple, list)) or len(rows) > 128:
        raise ValueError("关键词或关联列表无效")
    return tuple(dict.fromkeys(_text(row).strip() for row in rows))


def _normalize(value, case_sensitive):
    normalized = " ".join(unicodedata.normalize("NFKC", value).split())
    return normalized if case_sensitive else normalized.casefold()


def _word(ch):
    # English terms use word boundaries. Han text and mixed Chinese/English
    # such as "去River Gate看看" do not require spaces on either side.
    if "\u3400" <= ch <= "\u9fff" or "\U00020000" <= ch <= "\U000323af":
        return False
    return ch == "_" or ch.isalnum() or unicodedata.category(ch).startswith("M")


def _whole(text, start, stop):
    return not (start and _word(text[start]) and _word(text[start-1])
                or stop < len(text) and _word(text[stop-1]) and _word(text[stop]))


def _contains(text, term, whole):
    start = text.find(term)
    while start != -1:
        if not whole or _whole(text, start, start + len(term)):
            return True
        start = text.find(term, start + 1)
    return False


_FIELDS = ("world", "campaign", "scene", "actor")
_LOGIC = ("and_any", "not_all", "not_any", "and_all")
_OTHER_ACCESS = {"gmOnly", "gm_only", "private", "is_private", "isPrivate", "secret", "audience",
                 "permissions", "access", "characterFilter", "character_filter", "personaFilter"}


def _access(row):
    """Constraints are conjunctive. A missing identity must never mean 'everyone'."""
    scope = row.get("scope", "global")
    visibility = row.get("visibility", "public")
    if any(row.get(key) for key in _OTHER_ACCESS):
        raise ValueError("需要明确的世界书访问范围")
    if scope not in ("global", "world", "campaign", "scene", "character", "gm"):
        raise ValueError("未知的世界书作用域")
    if visibility not in ("public", "character", "gm"):
        raise ValueError("未知的世界书可见范围")
    values = tuple(_text(row[key]) if key in row else "" for key in _FIELDS)
    gm_only = scope == "gm" or visibility == "gm"
    if (scope in _FIELDS and scope not in row
            or (scope == "character" or visibility == "character") and not values[3]
            or gm_only and values[3]):
        raise ValueError("世界书作用域缺少标识或身份冲突")
    return (*values, gm_only)


@dataclass(frozen=True, slots=True)
class _Entry:
    id: str
    text: str
    title: str
    source: str
    keywords: tuple
    secondary: tuple
    logic: str
    links: tuple
    priority: int
    constant: bool
    sticky: int | str
    cooldown: int
    delay: int
    scan_depth: int
    case_sensitive: bool
    whole_words: bool

    def permits(self, texts):
        if not self.secondary:
            return True
        matches = (any(_contains(text, word, self.whole_words) for text in texts[:self.scan_depth])
                   for word in self.secondary)
        passed = all(matches) if self.logic.endswith("_all") else any(matches)
        return not passed if self.logic.startswith("not_") else passed

    def hit(self, keyword, reason):
        return dict(id=self.id, title=self.title, source=self.source, keyword=keyword,
                    reason=reason, text=self.text, truncated=False)


def _compile(row):
    if not isinstance(row, dict):
        raise ValueError("世界书条目应为对象")
    identifier = _text(row.get("id"))
    if identifier.strip() != identifier:
        raise ValueError("条目编号不能含首尾空格")
    case = _flag(row.get("case_sensitive", False))
    logic = _text(row.get("logic", "and_any")).lower().replace(" ", "_")
    logic = {"and": "and_all", "or": "and_any", "not": "not_any"}.get(logic, logic)
    if logic not in _LOGIC:
        raise ValueError("副关键词逻辑无效")
    sticky = row.get("sticky", 0)
    if sticky != "scene":
        _integer(sticky)
    return _Entry(
        identifier, _text(row.get("text"), 1_000_000),
        _text(row.get("title", identifier), 512, empty=True),
        _text(row.get("source", identifier), 2048, empty=True),
        _terms(row.get("keywords", ())) + _terms(row.get("aliases", ())),
        tuple(_normalize(k, case) for k in _terms(row.get("secondary", ()))), logic,
        _terms(row.get("links", ())), _integer(row.get("priority", 0), -(2**31)),
        _flag(row.get("constant", False)), sticky, _integer(row.get("cooldown", 0)),
        _integer(row.get("delay", 0)), _integer(row.get("scan_depth", 128), 0, 128),
        case, _flag(row.get("whole_words", True)))


class _Bucket:
    """One pre-authorized partition. Shared prefixes do not require a scan of the entire book."""

    def __init__(self):
        self.rows = {}
        self.always = []
        self.tries = {}
        self.depth = 0

    def add(self, row):
        self.rows[row.id] = row
        if row.constant:
            self.always.append(row)
            return
        self.depth = max(self.depth, row.scan_depth)
        for word in sorted(row.keywords):
            node = self.tries.setdefault((row.case_sensitive, row.whole_words), {})
            for ch in _normalize(word, row.case_sensitive):
                node = node.setdefault(ch, {})
            node.setdefault(None, []).append((row, word))

    @staticmethod
    def _postings(entries, partial, age, span):
        # Built in priority/ID order. Stop reading even a very common key once enough hits fit.
        for row, word in entries:
            if age < row.scan_depth:
                yield (-row.priority, partial, age, -span, row.id, word)

    def streams(self, texts):
        for (case, whole), root in self.tries.items():
            seen = set()
            for age, text in enumerate(texts[case][:self.depth]):
                for start in range(len(text)):
                    node = root
                    for pos in range(start, len(text)):
                        node = node.get(text[pos])
                        if node is None:
                            break
                        if None not in node or whole and not _whole(text, start, pos+1):
                            continue
                        partial = start != 0 or pos+1 != len(text)
                        # Keep the newest exact and partial occurrence separately: the exact
                        # one may be older than this entry's scan_depth.
                        marker = (id(node), partial)
                        if marker not in seen:
                            seen.add(marker)
                            yield self._postings(node[None], partial, age, pos-start+1)


def _visible_events(events, keys):
    if not isinstance(events, (tuple, list)):
        raise ValueError("公开记录应按时间先后排列")
    result = []
    for event in reversed(events):
        if isinstance(event, dict):
            if "visibility" not in event:
                raise ValueError("结构化事件必须标明可见范围")
            if _access(event) not in keys:
                continue
            event = event.get("text")
        result.append(_text(event, 64_000, empty=True))
        if len(result) == 128:
            break
    return result  # newest first


def _restore(state, view, turn, rows):
    if state is None or state == {}:
        return {}
    if (not isinstance(state, dict) or set(state) != {"view", "turn", "timers"}
            or not isinstance(state["view"], dict) or not isinstance(state["timers"], dict)):
        raise ValueError("世界书计时存档格式无效")
    saved = state["view"]
    if (set(saved) != set(view) or type(saved["gm"]) is not bool or not isinstance(saved["scene"], str)
            or any(saved[k] != view[k] for k in view if k != "scene")):
        raise ValueError("世界书计时存档不属于当前视角")
    previous = _integer(state["turn"], 0, turn)
    if saved["scene"] != view["scene"]:
        return {}
    timers = {}
    for identifier, start in state["timers"].items():
        row = rows.get(identifier)
        if row is None or row.constant or not (row.sticky or row.cooldown):
            raise ValueError("世界书计时条目不再可用")
        _integer(start, row.delay, previous)
        if row.sticky == "scene" or turn <= start + row.sticky + row.cooldown:
            timers[identifier] = start
    return timers


def _size(value):
    # A conservative allowance for byte-based tokenizers. This does not measure billed tokens.
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())


def _history(events, allowance):
    result = []
    for text in events:
        cost = _size(text) + bool(result)
        if cost > allowance:
            break  # Only complete recent events; don't fabricate a partial quoted action.
        result.append(text)
        allowance -= cost
    return result[::-1]


def _fit(hit, allowance, *, complete):
    """Never send a fragment that could bypass protection of a private source."""
    if _size(hit) <= allowance:
        return hit
    if complete:
        return None
    text = hit["text"]
    hit.update(text="…", truncated=True)
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        hit["text"] = text[:mid] + "…"
        if _size(hit) <= allowance:
            low = mid
        else:
            high = mid - 1
    if low:
        hit["text"] = text[:low] + "…"
        return hit


class LoreContextBuilder:
    """Immutable catalog. Pass separate view-local state on each call, never a shared session cache."""

    def __init__(self, entries, *, max_depth=1, max_nodes=32, reuse_private_space=False):
        self.max_depth = _integer(max_depth, 0, 2)
        self.max_nodes = _integer(max_nodes, 1, 512)
        self._reuse_private_space = _flag(reuse_private_space)
        self._buckets = {}
        self._private = set()
        seen = set()
        catalog = []
        for item in entries:
            row = _compile(item)
            access = _access(item)
            if set(item) & {"disable", "disabled"}:
                raise ValueError("请先转换带访问或禁用标记的外部条目")
            if row.id in seen:
                raise ValueError("世界书条目编号重复")
            seen.add(row.id)
            if _flag(item.get("enabled", True)):
                if access[3] or access[4]:  # Actor or GM, including explicit visibility on global rows.
                    self._private.add(row.id)
                catalog.append((row, access))
        catalog.sort(key=lambda pair: (-pair[0].priority, pair[0].id))
        for row, access in catalog:
            if access not in self._buckets:
                self._buckets[access] = _Bucket()
            self._buckets[access].add(row)

    def build(self, events, *, world="", campaign="", scene="", actor="", gm=False, turn=0,
              state=None, rules=(), character=None, context_tokens=8192, reserve=1024, max_hits=8,
              include_events=True, include_constants=True):
        """Use projected evidence and character data, plus oldest-to-newest public or scoped events."""
        started = perf_counter()
        view = dict(world=world, campaign=campaign, scene=scene, actor=actor, gm=_flag(gm))
        if gm and actor:
            raise ValueError("主持人与角色视角不能叠加")
        for field in _FIELDS:
            _text(view[field], empty=True)
        _integer(turn)
        _integer(context_tokens, 1)
        _integer(reserve)
        _integer(max_hits, 1, 512)
        _flag(include_events)
        _flag(include_constants)
        if not isinstance(rules, (list, tuple)) or character is not None and not isinstance(character, dict):
            raise ValueError("规则证据或角色状态格式无效")
        # At most 16 label combinations. No matching, scoring or diagnostics on forbidden partitions.
        keys = list(product(*[(v, "") if v else ("",) for v in (world, campaign, scene, actor)],
                            (True, False) if gm else (False,)))
        for value in [*rules, character or {}]:
            if not isinstance(value, (dict, str)):
                raise ValueError("规则证据格式无效")
            if isinstance(value, dict) and ("visibility" in value or value.get("scope") in ("gm", "character")):
                if _access(value) not in keys:
                    raise ValueError("必要上下文包含当前视角不可见的资料")
        buckets = [self._buckets[k] for k in keys if k in self._buckets]
        rows = ChainMap(*(b.rows for b in buckets))
        timers = _restore(state, view, turn, rows)
        history = _visible_events(events, keys)
        texts = [[_normalize(s, case) for s in history] for case in (False, True)]
        # A caller with its own structured event schema can reserve that payload
        # once, keeping the visible texts solely as triggers.
        if not include_events:
            history = []
        filtered = Counter()
        always = [row for b in buckets for row in b.always] if include_constants else []
        required = {row.id: "constant" for row in always if turn >= row.delay}
        delayed = len(always) - len(required)
        if delayed:
            filtered["delay"] += delayed
        for key, start in timers.items():
            if rows[key].sticky == "scene" or turn <= start + rows[key].sticky:
                required[key] = "sticky"
        if len(required) > min(max_hits, self.max_nodes):
            raise ContextBudgetError("常驻和保留条目超出数量上限，请增大检索容量")
        mandatory = sorted(required, key=lambda k: (required[k], -rows[k].priority, k))
        hits = [rows[k].hit("", required[k]) for k in mandatory]
        data = dict(hits=hits, rules=deepcopy(list(rules)), character=deepcopy(character), events=[])
        spare = context_tokens - reserve - _size(data)
        if spare < 0:
            raise ContextBudgetError("必要规则、角色状态或常驻资料超出上下文预算，请分次查询或增加容量")

        def allowed(row):
            if row.id in timers:
                filtered["cooldown"] += 1
            elif turn < row.delay:
                filtered["delay"] += 1
            elif not row.permits(texts[row.case_sensitive]):
                filtered["secondary"] += 1
            else:
                return True
            return False

        # Reserve up to 40% of discretionary space for complete, recent public events.
        earmark = _size(_history(history, 2 * spare // 5)) - 2
        visited = set(mandatory)
        examined = set(mandatory)
        by_rank = merge(*(stream for bucket in buckets for stream in bucket.streams(texts)))
        frontier = (rank[-2:] for rank in by_rank)
        for depth in range(self.max_depth + 1):
            included = mandatory.copy() if not depth else []
            for key, keyword in frontier:
                if key in examined:
                    continue
                if len(visited) >= self.max_nodes or len(hits) >= max_hits:
                    filtered["limit"] += 1
                    break
                examined.add(key)
                row = rows[key]
                if not allowed(row):
                    continue
                visited.add(key)
                restricted = key in self._private
                hit = _fit(row.hit(keyword, "link" if depth else "keyword"), spare - earmark - bool(hits),
                           complete=row.sticky or row.cooldown or restricted and self._reuse_private_space)
                if not hit:
                    filtered["budget"] += 1
                    continue
                spare -= _size(hit) + bool(hits)
                if restricted and hit["truncated"]:
                    # Older PF2e ledgers consumed this space. Reassigning it to a
                    # later sticky entry would change the timers on replay.
                    filtered["budget"] += 1
                    continue
                hits.append(hit)
                included.append(key)
                if row.sticky or row.cooldown:
                    timers[key] = turn
            if (depth == self.max_depth or not included or len(visited) >= self.max_nodes
                    or len(hits) >= max_hits):
                break
            # Only follow declared visible IDs. Text (including a newly included entry) is never rescanned.
            linked = {k for origin in included for k in rows[origin].links if k not in examined and k in rows
                      and (include_constants or not rows[k].constant)}
            frontier = [(k, "") for k in sorted(linked, key=lambda k: (-rows[k].priority, k))]

        data["events"] = _history(history, spare)
        if len(history) != len(data["events"]):
            filtered["history_budget"] += len(history) - len(data["events"])
        costs = dict(lore=_size(hits), rules=_size(data["rules"]), character=_size(data["character"]),
                     events=_size(data["events"]))
        used = _size(data)
        tokens = dict(costs, wrapper=used-sum(costs.values()), used=used, context=context_tokens,
                      reserve=reserve, remaining=context_tokens-reserve-used)
        data["state"] = dict(view=view, turn=turn, timers=timers)
        data["diagnostics"] = dict(nodes=len(visited), filtered=dict(filtered), tokens=tokens,
                                   estimator="compact-json-utf8-bytes",
                                   elapsed_ms=round((perf_counter() - started) * 1000, 4))
        return data
