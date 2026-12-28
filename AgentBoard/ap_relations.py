"""AP1 关系与相册只读投影。只用标准库，宿主持有 SQLite 事务，无自有表。

S5 在同一次读取中绑定三个同步回调。示例使用 types.SimpleNamespace。

    ctx = SimpleNamespace(actor=actor, now=utc_seconds, relation_scope=scope,
                          relation_page=page, resolve=resolve)
    result = handle(c, ctx, {"action": "relation.overview", "payload": {"owner": owner}})

* relation_scope(c, actor) -> {view, members, audience, impressions?}
  members 为已启用工作台 ID 集合。受众 audience 由宿主给定，以元组传递。
  host 为本机房主 ()，card 为房主选定的 (持有者,)，model 为单一接收者
  (本人,)，feed 列出全部接收者。仅 card 和明确准许 impressions=True 的单人
  model 可取本人获准的评价。普通访客和独立战役拒绝访问。
* resolve(ref, audience) -> {ref, room, round, game_type, body, witnesses}
  实时核对 {memory_id,rev}、房主确认、原局公开结算、可信席位和全体受众。
  无权抛 PermissionError，失效返回 None 或抛 LookupError，版本变化抛
  RelationError("conflict")。其他业务拒绝可用 busy、limit、duplicate。
  列表跳过失效或无权的来源，详情需要精确引用，回调内部异常不回传。
* relation_page(c, audience, *, kind, filters, before, limit, private_owner)
  返回 list，未耗尽时取满 limit（含预读一行，最多 51）。先复核来源、版本、
  启用状态、权限、方向和筛选条件，再聚合、排序、分页。before 为 None 或
  下列排序键的元组，严格排除边界。按 kind 分别提供以下紧凑记录。
    pairs  升序 (owner,peer) -> {owner,peer,games:[{game_type,count,ref}],impressions?}
      每种游戏一个有效样本 ref。count 为该方向全部匹配记录去重后的房间数。
      宿主可用分组查询或把有序授权元数据交给 group_pairs。单页 bonds.history
      无法提供这个统计。不要为聚合遍历原局快照。
    events 降序 (at,memory_id) -> {at,ref} 或下述个人评价。at 为记忆创建时间。
      对局用 ref，评价用 memory_ref，各自取 memory_id，一起排序后分页。
    rooms  降序 (at,room,game_type) -> {at,room,game_type,refs:[ref,...]}，
      每局一条，at 为原局创建时间，refs 只列已确认的轮次。可用 group_rooms
      归并同局各轮后取 limit 局。详情按 room 和 game_type 取单局。
      所有时间均为整数 UTC 秒，不用更新时间翻页。
  private_owner 为 None 时不查个人看法。否则只给该持有者的获准结构化评价
  {kind:"impression",owner,peer,at,memory_ref,tags,ref?}。服务要核验原看法
  memory_ref={memory_id,rev}、持有者、同伴和实际受众。tags 为 trust、
  cooperation、competition 的非空子集，值严格为整数 1 或 -1。空标签、旧
  纯文本均略过。仅有确切对局关联时才带 ref，须核验精确版本。失效关联
  不能转成无关联评价。按游戏筛选时排除无关联评价。评价不增加共同局数。
  pairs 的 impressions 为每轴最新两条的并集（最多 6 条，按记忆 ID 去重）。
  仅评价的边只在获准的个人视图提供，games 为空。无权时连边也不计入分页。

S4 通过 ports.request 读取。列表支持 game_type、[since,until)、limit（默认
20，范围 1–50）。概览可按 owner、peer 过滤，时间线需指定双人，card/model
的 owner 可省略。相册按 member 过滤。ID 与工作台成员 ID 精确匹配。下一页
沿用原筛选，把 data.next_cursor 字符串传给 payload.cursor，null 表示结束。
概览显示 shared_games 和 ratings 各轴的 value、at、memory_ref、可选 ref
与 previous。时间线按 kind 区分 event 的公开 body 和 impression 的 tags。

    await ports.request({action:"relation.timeline", payload:{owner,peer}})
    const page = await ports.request({action:"album.list", payload:{member:owner}})
    const item = page.data.items[0]  // 仅在成功且非空时展开
    await ports.request({action:"album.detail", ref:item.ref, payload:{room:item.room}})

用 source 打开公开原局，保持 god=false、roster=false、channel="public"。
修订和遗忘仅在房主原入口 POST /api/bonds。已确认的游戏结算只可遗忘
{action:"forget",agent:owner,id:ref.memory_id,rev:ref.rev}。可编辑的个人看法
用评价的 memory_ref 传 {action:"revise",agent:owner,id:memory_ref.memory_id,
rev:memory_ref.rev,body}。操作后丢弃旧页重新查询，禁止缓存或发布个人印象。
"""
import json
from itertools import groupby

from board import valid_member_id as _member

_GAMES = {"wolf": 1, "beacon": 3, "millions": 6}
_AXES = ("trust", "cooperation", "competition")
_KINDS = {"relation.overview": "pairs", "relation.timeline": "events", "album.list": "rooms"}
_MAX = 2**53 - 1
_MESSAGES = {
    "invalid": "查询参数无效。",
    "forbidden": "当前范围无权查看。",
    "stale": "来源已失效，请刷新。",
    "conflict": "记录版本已变化，请刷新。",
    "busy": "服务正在使用中，请稍后再试。",
    "limit": "查询超出限制。",
    "duplicate": "请求重复。",
    "unavailable": "暂时无法读取，请稍后再试。",
}


class RelationError(Exception):
    """Host adapters may raise a code. No exception text crosses the boundary."""

    def __init__(self, code):
        self.code = code if isinstance(code, str) and code in _MESSAGES else "unavailable"
        super().__init__(self.code)


def _require(ok, code="invalid"):
    if not ok:
        raise RelationError(code)


def _number(n, lower=1):
    return type(n) is int and lower <= n <= _MAX


def _text(value, limit=240):
    if (not isinstance(value, str) or not 0 < len(value) <= limit
            or value != value.strip() or "\x00" in value):
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def _game(value):
    return isinstance(value, str) and value in _GAMES


def _ref(value):
    return (isinstance(value, dict) and set(value) == {"memory_id", "rev"}
            and _number(value["memory_id"]) and _number(value["rev"]))


def group_pairs(rows):
    """Optional S5 reducer for pre-authorized, sorted, compact evidence rows.

    Input fields are owner, peer, game_type, room (ascending in that order)
    and ref. Apply the pair cursor upstream and limit the output, never the
    input. One pass, one pair in memory, one row of lookahead. No reverse
    direction is manufactured. An equivalent host DISTINCT query is fine.
    """
    pair = last = None
    for row in rows:
        owner, peer = row["owner"], row["peer"]
        game, room = row["game_type"], row["room"]
        key = owner, peer, game, room
        _require(_member(owner) and _member(peer) and owner != peer and _game(game)
                 and _number(room) and _ref(row["ref"]) and (last is None or last <= key), "unavailable")
        if key == last:
            continue
        if last is None or key[:2] != last[:2]:
            if last is not None:
                yield pair
            pair = {"owner": owner, "peer": peer, "games": []}
        if last is None or key[:3] != last[:3]:
            pair["games"].append({"game_type": game, "count": 0, "ref": row["ref"].copy()})
        pair["games"][-1]["count"] += 1
        last = key
    if last is not None:
        yield pair


def _valid_key(kind, key):
    if kind == "pairs":
        return len(key) == 2 and all(map(_member, key)) and key[0] != key[1]
    if kind == "rooms":
        return len(key) == 3 and _number(key[0], 0) and _number(key[1]) and _game(key[2])
    return len(key) == 2 and _number(key[0], 0) and _number(key[1])


def _cursor(kind, value):
    if value is None:
        return None
    # A pair cursor embeds two complete directory IDs. The host caps request size.
    _require(isinstance(value, str) and (kind == "pairs" or len(value) <= 4096))
    try:
        key = json.loads(value)
    except (ValueError, RecursionError):
        raise RelationError("invalid") from None
    _require(isinstance(key, list) and _valid_key(kind, key))
    return tuple(key)


def _key(kind, row):
    if kind == "pairs":
        key = row["owner"], row["peer"]
    elif kind == "rooms":
        key = row["at"], row["room"], row["game_type"]
    else:
        ref = row["memory_ref"] if row.get("kind") == "impression" else row["ref"]
        key = row["at"], ref["memory_id"]
    _require(_valid_key(kind, key), "unavailable")
    return key


def group_rooms(rows):
    """Group verified {at,room,game_type,ref} rows in descending room order.

    Seek before grouping and limit the resulting groups, as for group_pairs.
    Each current memory can appear in a join more than once, at one revision.
    """
    last = None
    for key, group in groupby(rows, lambda row: _key("rooms", row)):
        _require(last is None or key < last, "unavailable")
        last = key
        at, room, game = key
        refs = {}
        for row in group:
            ref = row["ref"]
            _require(_ref(ref), "unavailable")
            _require(refs.setdefault(ref["memory_id"], ref.copy()) == ref, "stale")
            _require(len(refs) <= _GAMES[game], "unavailable")
        yield {"at": at, "room": room, "game_type": game, "refs": list(refs.values())}


def _source(room):
    return {"room": room, "god": False, "roster": False, "channel": "public"}


class _Reader:
    def __init__(self, c, ctx):
        self.c, self.ctx = c, ctx
        _require(getattr(ctx, "actor", None) is not None, "forbidden")
        scope = ctx.relation_scope(c, ctx.actor)
        _require(isinstance(scope, dict), "forbidden")
        view, members, audience = scope.get("view"), scope.get("members"), scope.get("audience")
        _require(isinstance(members, (list, tuple, set, frozenset)) and all(map(_member, members))
                 and isinstance(audience, (list, tuple)) and all(map(_member, audience)), "forbidden")
        self.members = frozenset(members)
        self.audience = tuple(audience)
        _require(len(set(audience)) == len(audience) and set(audience) <= self.members, "forbidden")
        self.owner = self.private = None
        if view in ("card", "model"):
            _require(len(audience) == 1, "forbidden")
            self.owner = audience[0]
            if view == "card" or scope.get("impressions") is True:
                self.private = self.owner
        else:
            _require((view == "host" and not audience)
                     or (view == "feed" and 1 <= len(audience) <= 12), "forbidden")
        # Deduplicate public reads only within this one caller-owned transaction.
        self.facts = {}

    def _resolve(self, ref):
        _require(_ref(ref), "stale")
        key = ref["memory_id"], ref["rev"]
        if key in self.facts:
            return self.facts[key]
        try:
            fact = self.ctx.resolve(ref.copy(), self.audience)
        except PermissionError:
            raise RelationError("forbidden") from None
        except (LookupError, ValueError):
            raise RelationError("stale") from None
        _require(isinstance(fact, dict) and _ref(fact.get("ref"))
                 and fact["ref"]["memory_id"] == ref["memory_id"], "stale")
        witnesses = fact.get("witnesses")
        _require(isinstance(witnesses, (list, tuple)) and 2 <= len(witnesses) <= 12
                 and all(map(_member, witnesses)) and len(set(witnesses)) == len(witnesses), "stale")
        _require(set(self.audience) <= set(witnesses) <= self.members, "forbidden")
        _require(fact["ref"]["rev"] == ref["rev"], "conflict")
        game, room, number = fact.get("game_type"), fact.get("room"), fact.get("round")
        _require(_game(game) and _number(room) and _number(number) and number <= _GAMES[game]
                 and fact.get("source", "game") == "game" and fact.get("kind", "event") == "event"
                 and fact.get("owner", "") == fact.get("peer", "") == ""
                 and fact.get("writer", "user") == "user"
                 and fact.get("confirmed", True) is True and _text(fact.get("body")), "stale")
        result = {"ref": ref.copy(), "game_type": game, "room": room, "round": number,
                  "body": fact["body"], "witnesses": list(witnesses)}
        self.facts[key] = result
        return result

    def _visible(self, ref, members, game):
        try:
            fact = self._resolve(ref)
        except RelationError as exc:
            if exc.code in ("stale", "forbidden", "conflict"):
                return None
            raise
        if (game is None or fact["game_type"] == game) and set(members) <= set(fact["witnesses"]):
            return fact
        return None

    def _impression(self, row, owner, peer, filters, *, games=None):
        # Only the authorized service can supply a current impression. Do not
        # manufacture a table association from the holder's games or its text.
        if (self.private != owner or not isinstance(row, dict) or row.get("kind") != "impression"
                or (row.get("owner"), row.get("peer")) != (owner, peer)
                or not _ref(row.get("memory_ref")) or not _number(row.get("at"), 0)
                or not filters.get("since", 0) <= row["at"] < filters.get("until", _MAX + 1)):
            return None
        tags = row.get("tags")
        if (not isinstance(tags, dict) or not tags or not tags.keys() <= set(_AXES)
                or any(type(v) is not int or v not in (-1, 1) for v in tags.values())):
            return None
        item = {"kind": "impression", "at": row["at"], "memory_ref": row["memory_ref"].copy(),
                "tags": tags.copy()}
        if "ref" in row:
            fact = self._visible(row["ref"], (owner, peer), filters.get("game_type"))
            if (not fact or fact["ref"]["memory_id"] == item["memory_ref"]["memory_id"]
                    or (games is not None and fact["game_type"] not in games)):
                return None
            item["ref"] = fact["ref"]
        elif "game_type" in filters:
            return None
        return item

    def _ratings(self, row, owner, peer, filters, games):
        result = {k: {"value": "尚不了解"} for k in _AXES}
        if self.private != owner:
            return result
        notes = row.get("impressions", [])
        _require(isinstance(notes, (list, tuple)) and len(notes) <= 2 * len(_AXES), "unavailable")
        unique = {}
        for raw in notes:
            note = self._impression(raw, owner, peer, filters, games=games)
            if note:
                # Only one current revision can exist. Never treat two versions
                # of the same original as a change between live observations.
                key = note["memory_ref"]["memory_id"]
                unique[key] = note if key not in unique else None
        records = {k: [] for k in _AXES}
        for note in unique.values():
            if note:
                origin = {k: note[k] for k in ("at", "memory_ref", "ref") if k in note}
                for axis, value in note["tags"].items():
                    records[axis].append({"value": value, **origin})
        for axis, values in records.items():
            if not values:
                continue
            values.sort(key=lambda r: (r["at"], r["memory_ref"]["memory_id"]), reverse=True)
            current = result[axis] = values[0]
            if len(values) >= 2 and values[1]["value"] != current["value"]:
                current["previous"] = values[1]
        return result

    def _pair(self, row, filters):
        owner, peer = row["owner"], row["peer"]
        if (owner not in self.members or peer not in self.members
                or owner != filters.get("owner", owner) or peer != filters.get("peer", peer)):
            return None
        groups = row["games"]
        _require(isinstance(groups, (list, tuple)) and len(groups) <= len(_GAMES), "unavailable")
        counts = {}
        for group in groups:
            game = group["game_type"]
            _require(_game(game) and game not in counts and _number(group["count"]), "unavailable")
            if (game != filters.get("game_type", game)
                    or not self._visible(group["ref"], (owner, peer), game)):
                # Do not expose a partial or unverified total.
                return None
            counts[game] = group["count"]
        ratings = self._ratings(row, owner, peer, filters, counts)
        if not counts and not any("memory_ref" in v for v in ratings.values()):
            return None
        total = sum(counts.values())
        _require(_number(total, 0), "unavailable")
        return {"owner": owner, "peer": peer, "shared_games": total, "ratings": ratings}

    def _event(self, row, filters):
        owner, peer = filters["owner"], filters["peer"]
        if row.get("kind") == "impression":
            return self._impression(row, owner, peer, filters)
        if row.get("kind", "event") != "event":
            return None
        fact = self._visible(row["ref"], (owner, peer), filters.get("game_type"))
        if not fact:
            return None
        item = {k: fact[k] for k in ("ref", "room", "round", "game_type", "body")}
        item.update(kind="event", at=row["at"], source=_source(fact["room"]))
        return item

    def _room(self, row, filters, *, anchor=None):
        game, room = row["game_type"], row["room"]
        if game != filters.get("game_type", game) or room != filters.get("room", room):
            return None
        members = (filters["member"],) if "member" in filters else ()
        refs = row["refs"]
        _require(isinstance(refs, (list, tuple)) and len(refs) <= _GAMES[game], "unavailable")
        rounds, witnesses = {}, None
        for ref in refs:
            fact = self._visible(ref, members, game)
            if not fact or fact["room"] != room:
                continue
            if witnesses is not None and witnesses != fact["witnesses"]:
                return None
            witnesses = fact["witnesses"]
            number = fact["round"]
            if number in rounds and rounds[number]["ref"] != ref:
                return None
            rounds[number] = {"ref": fact["ref"], "round": number, "body": fact["body"]}
        if not rounds:
            return None
        item = {"game_type": game, "room": room, "at": row["at"], "witnesses": witnesses}
        if anchor is None:
            item.update(ref=rounds[min(rounds)]["ref"], round_count=len(rounds))
        else:
            _require(rounds.get(anchor["round"], {}).get("ref") == anchor["ref"], "stale")
            item.update(rounds=[rounds[n] for n in sorted(rounds)], source=_source(room))
        return item

    def _page(self, kind, filters, before, limit):
        rows = self.ctx.relation_page(self.c, self.audience, kind=kind, filters=filters.copy(),
                                      before=before, limit=limit,
                                      private_owner=None if kind == "rooms" else self.private)
        _require(isinstance(rows, (list, tuple)) and len(rows) <= limit, "unavailable")
        return rows

    def detail(self, request, payload):
        ref = request.get("ref")
        _require(_ref(ref) and payload.keys() <= {"game_type", "room", "round"})
        _require("game_type" not in payload or _game(payload["game_type"]))
        _require(all(_number(payload[k]) for k in ("room", "round") if k in payload))
        if "expected_rev" in request:
            _require(_number(request["expected_rev"]))
            _require(request["expected_rev"] == ref["rev"], "conflict")
        anchor = self._resolve(ref)
        _require(all(anchor[k] == v for k, v in payload.items()), "stale")
        filters = {"game_type": anchor["game_type"], "room": anchor["room"]}
        rows = self._page("rooms", filters, None, 1)
        _require(rows, "stale")
        _key("rooms", rows[0])
        detail = self._room(rows[0], filters, anchor=anchor)
        _require(detail, "stale")
        return detail

    def listing(self, kind, payload):
        filters = payload.copy()
        limit = filters.pop("limit", 20)
        _require(type(limit) is int)
        _require(1 <= limit <= 50, "limit")
        before = _cursor(kind, filters.pop("cursor", None))
        fields = {"member"} if kind == "rooms" else {"owner", "peer"}
        _require(filters.keys() <= fields | {"game_type", "since", "until"})
        for field in fields & filters.keys():
            _require(_member(filters[field]))
            _require(filters[field] in self.members, "forbidden")
        if kind != "rooms":
            if self.owner is not None:
                _require(filters.setdefault("owner", self.owner) == self.owner, "forbidden")
            _require(kind != "events" or fields <= filters.keys())
            _require("owner" not in filters or filters["owner"] != filters.get("peer"))
        _require("game_type" not in filters or _game(filters["game_type"]))
        _require(all(_number(filters[k], 0) for k in ("since", "until") if k in filters))
        since, until = filters.get("since", 0), filters.get("until", _MAX + 1)
        _require(since < until)
        project = {"pairs": self._pair, "events": self._event, "rooms": self._room}[kind]
        items, last = [], None
        # A compliant provider needs one batch. Refill after individual stale
        # sources without exposing their positions or allowing unbounded scans.
        for _ in range(4):
            take = limit + 1 - len(items)
            rows = self._page(kind, filters, before, take)
            for row in rows:
                key = _key(kind, row)
                _require(before is None or (key > before if kind == "pairs" else key < before),
                         "unavailable")
                before = key
                if kind != "pairs" and not since <= key[0] < until:
                    continue
                item = project(row, filters)
                if item is None:
                    continue
                if len(items) == limit:
                    cursor = json.dumps(last, ensure_ascii=False, separators=(",", ":"))
                    return {"items": items, "next_cursor": cursor}
                items.append(item)
                last = key
            if len(rows) < take:
                return {"items": items, "next_cursor": None}
        raise RelationError("stale")


def handle(c, ctx, request):
    """Project an authorized AP1 read. Never begin, write, commit or close."""
    try:
        _require(isinstance(request, dict))
        action = request.get("action")
        _require(isinstance(action, str) and (action in _KINDS or action == "album.detail"))
        fields = {"action", "payload", "request_id"}
        if action == "album.detail":
            fields.update(("ref", "expected_rev"))
        _require(request.keys() <= fields)
        _require("request_id" not in request or _text(request["request_id"]))
        payload = request.get("payload", {})
        _require(isinstance(payload, dict))
        reader = _Reader(c, ctx)
        if action == "album.detail":
            data = reader.detail(request, payload)
        else:
            data = reader.listing(_KINDS[action], payload)
        return {"ok": True, "data": data}
    except RelationError as exc:
        code = exc.code
    except PermissionError:
        code = "forbidden"
    except Exception:  # noqa: BLE001 - AP1 must not expose host exceptions.
        code = "unavailable"
    return {"ok": False, "error": {"code": code, "message": _MESSAGES[code]}}
