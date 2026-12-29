"""Read-only relationship projections over one host-authorized AB6 snapshot."""
from ab6_contract import Fault, fail, ok, positive, reference, validated


_AXES = ("trust", "cooperation", "competition")
_PAIR = {"owner", "peer"}
_LABEL = {"kind", "owner", "peer", "at", "memory_ref", "tags"}
_EVENT = {"kind", "at", "ref", "room", "game_type", "round", "body"}


def _require(condition, code="invalid"):
    if not condition:
        raise Fault(code)


def _text(value, limit=None):
    if not isinstance(value, str) or not value or "\x00" in value or (limit is not None and len(value) > limit):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _member(value):
    return _text(value) and value != "我" and value == value.strip()


def _nonnegative(value):
    return type(value) is int and 0 <= value < 2**53


def _holder(ctx, owner, peer):
    # A local actor alone has no card rights. A malformed scope cannot fall
    # back to host, whose public audience might be wider.
    card = ctx.card_owner
    _require((card is None and ctx.audience == ())
             or (_member(card) and ctx.audience == (card,)), "forbidden")
    enabled = {row["id"] for row in ctx.directory() if row.get("enabled") is True and _member(row.get("id"))}
    _require({owner, peer} <= enabled and (card is None or card in enabled), "forbidden")
    return card


def _label(row, owner, peer):
    if (not isinstance(row, dict) or row.keys() not in (_LABEL, _LABEL | {"ref"})
            or row["kind"] != "impression" or not _nonnegative(row["at"])
            or (row["owner"], row["peer"]) != (owner, peer)
            or not reference(row["memory_ref"])):
        return False
    if "ref" in row and (not reference(row["ref"])
                         or row["ref"]["memory_id"] == row["memory_ref"]["memory_id"]):
        return False
    tags = row["tags"]
    return (isinstance(tags, dict) and bool(tags) and tags.keys() <= set(_AXES)
            and all(type(v) is int and v in (-1, 1) for v in tags.values()))


def _event(row):
    return (isinstance(row, dict) and row.keys() == _EVENT and row["kind"] == "event"
            and _nonnegative(row["at"]) and reference(row["ref"])
            and positive(row["room"]) and positive(row["round"])
            and row["game_type"] in ("wolf", "millions", "beacon") and _text(row["body"], 240))


def _ordered(rows):
    """The host verifies live revisions. Conflicting versions have no safe winner."""
    unique = {}
    for row in rows:
        key = (row.get("memory_ref") or row["ref"])["memory_id"]
        if key in unique and unique[key] != row:
            unique[key] = None
        else:
            unique[key] = row
    valid = [(row["at"], key, row) for key, row in unique.items() if row is not None]
    return [row for _, _, row in sorted(valid, reverse=True)]


def _point(note, axis):
    result = dict(value=note["tags"][axis], at=note["at"], memory_ref=note["memory_ref"].copy())
    if "ref" in note:
        result["ref"] = note["ref"].copy()
    return result


def _direction(ctx, owner, peer, card):
    data = ctx.relationship(owner, peer)
    _require(isinstance(data, dict) and data.keys() == {"shared_games", "impressions"}
             and _nonnegative(data["shared_games"]), "unavailable")
    count = data["shared_games"]
    ratings = dict.fromkeys(_AXES)
    if card == owner:
        rows = data["impressions"]
        _require(isinstance(rows, list) and len(rows) <= 2 * len(_AXES), "unavailable")
        notes = _ordered(r for r in rows if _label(r, owner, peer) and (count or "ref" not in r))
        for axis in _AXES:
            latest = [n for n in notes if axis in n["tags"]][:2]
            if not latest:
                continue
            current = ratings[axis] = _point(latest[0], axis)
            if len(latest) == 2 and latest[1]["tags"][axis] != current["value"]:
                current["previous"] = _point(latest[1], axis)
    return dict(owner=owner, peer=peer, shared_games=count, private=card == owner, ratings=ratings)


def _timeline(ctx, owner, peer, card, cursor, limit):
    page = ctx.timeline(owner, peer, cursor=cursor, limit=limit)
    _require(isinstance(page, dict) and page.keys() == {"items", "next_cursor"}
             and isinstance(page["items"], list) and len(page["items"]) <= limit, "unavailable")
    rows = page["items"]
    items = _ordered(r for r in rows if _event(r) or (card == owner and _label(r, owner, peer)))
    # Only F can issue a cursor after authorization. Reject a suspect cut
    # instead of exposing it or pretending the remaining history is empty.
    after = page["next_cursor"]
    if cursor is not None or after is not None:
        _require(items == rows, "stale")
    if after is not None:
        _require(items and _text(after, 2048) and after != cursor, "stale")
    return dict(items=items, next_cursor=after)


def handle(ctx, request):
    try:
        _require(getattr(ctx, "actor", None) == "我", "forbidden")
        command = validated(request)
        action, data = command["action"], command["payload"]
        _require(action in ("relationship_story.pair", "relationship_story.timeline"))
        owner, peer = data.get("owner"), data.get("peer")
        _require(_member(owner) and _member(peer) and owner != peer)
        if action == "relationship_story.pair":
            _require(data.keys() == _PAIR)
            card = _holder(ctx, owner, peer)
            return ok(dict(forward=_direction(ctx, owner, peer, card),
                           reverse=_direction(ctx, peer, owner, card)))
        _require(data.keys() <= _PAIR | {"limit", "cursor"})
        limit = data.get("limit", 10)
        _require(positive(limit) and limit <= 20)
        _require("cursor" not in data or _text(data["cursor"], 2048))
        return ok(_timeline(ctx, owner, peer, _holder(ctx, owner, peer), data.get("cursor"), limit))
    except Fault as exc:
        return fail(exc.code)
    except PermissionError:
        return fail("forbidden")
    except Exception:  # Adapter exceptions must not cross the public read boundary.
        return fail("unavailable")


def public_summary(ctx, member, limit=3):
    """D can only receive public co-play counts, even when a card has labels."""
    _require(getattr(ctx, "actor", None) == "我", "forbidden")
    _require(_member(member) and positive(limit) and limit <= 20)
    _require(ctx.card_owner is None and ctx.audience == (member,), "forbidden")
    try:
        rows = ctx.companions(member, limit=limit)
    except Fault:
        raise
    except PermissionError:
        raise Fault("forbidden") from None
    except Exception:
        raise Fault("unavailable") from None
    _require(isinstance(rows, list) and len(rows) <= limit, "unavailable")
    by_peer = {}
    for row in rows:
        _require(isinstance(row, dict) and _member(row.get("peer")) and row["peer"] != member
                 and row["peer"] not in by_peer and positive(row.get("shared_games")), "unavailable")
        by_peer[row["peer"]] = row["shared_games"]
    return [dict(peer=peer, shared_games=by_peer[peer])
            for peer in sorted(by_peer, key=lambda peer: (-by_peer[peer], peer))]
