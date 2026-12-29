"""AB6-R1 Beacon pledges. F owns source authorization, receipts and transactions."""
from ab6_contract import Fault, fail, ok, positive, reference, validated


def _require(condition, code="invalid"):
    if not condition:
        raise Fault(code)


def _fields(value, keys):
    return type(value) is dict and value.keys() == keys


def _text(value, limit=None):
    if not isinstance(value, str) or not value or "\0" in value or (limit and len(value) > limit):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _member(value):
    # Same exact identity rules as board.valid_member_id. No display-name matching.
    return _text(value) and value != "我" and value == value.strip()


def _roster(members, host):
    return (type(host) is bool and type(members) is list and 2 <= len(members) <= 6 - host
            and all(map(_member, members)) and len(set(members)) == len(members))


def _ticket(value):
    return _fields(value, {"id", "rev"}) and positive(value["id"]) and positive(value["rev"])


def _lights(value):
    return type(value) is int and 0 <= value <= 3


def _origin(value):
    return (_fields(value, {"ref", "room", "members", "host", "lit"})
            and reference(value["ref"]) and positive(value["room"]) and _lights(value["lit"])
            and _roster(value["members"], value["host"]))


def _pledge(value):
    if not (_fields(value, {"id", "rev", "goal", "source", "invite", "status", "room", "lit", "won"})
            and positive(value["id"]) and positive(value["rev"]) and value["goal"] == "all_lit"
            and _origin(value["source"]) and _ticket(value["invite"])):
        return False
    room, status, lit = value["room"], value["status"], value["lit"]
    if room is not None and not (positive(room) and room > value["source"]["room"]):
        return False
    if status in ("fulfilled", "missed"):
        return (room is not None and _lights(lit) and value["won"] is (lit >= 2)
                and (status == "fulfilled") == (lit == 3))
    # An early stop may keep its room, but can never carry a score.
    return (lit is None and value["won"] is None and
            (status == "cancelled" or status == ("open" if room is None else "bound")))


def _same_team(source, data):
    return (_roster(data["members"], data["host"]) and data["host"] is source["host"]
            and set(data["members"]) == set(source["members"]))


def _beacon(source, data):
    return (data["game_type"] == "beacon" and positive(data["room"])
            and data["room"] > source["room"] and type(data["guests"]) is int
            and data["guests"] == 0 and _same_team(source, data))


def bind(ctx, pledge, game):
    """Pure check on F's freshly inserted room and the pre-consumption AP1 ticket."""
    return (_pledge(pledge) and pledge["status"] == "open"
            and _fields(game, {"room", "game_type", "members", "host", "guests", "invite"})
            and _ticket(game["invite"]) and game["invite"] == pledge["invite"]
            and _beacon(pledge["source"], game))


def settle(ctx, pledge, outcome):
    """Only a verified three-round ending produces a result. F applies it once by revision."""
    if not (_pledge(pledge) and pledge["status"] == "bound"
            and _fields(outcome, {"room", "game_type", "members", "host", "guests",
                                  "ended", "normal", "authorized", "ledger"})
            and outcome["room"] == pledge["room"] and _beacon(pledge["source"], outcome)
            and outcome["ended"] is True and outcome["normal"] is True and outcome["authorized"] is True):
        return None
    ledger = outcome["ledger"]
    if not (type(ledger) is list and len(ledger) == 3 and
            all(_fields(row, {"success"}) and type(row["success"]) is bool for row in ledger)):
        return None
    lit = sum(row["success"] for row in ledger)
    return dict(status="fulfilled" if lit == 3 else "missed", lit=lit, won=lit >= 2)


def _view(ctx, member=None):
    _require(ctx.actor == "我" and ctx.card_owner is None and
             ctx.audience == (() if member is None else (member,)), "forbidden")


def _known(ctx, member):
    _require(_member(member))
    _require(any(m["id"] == member and m["enabled"] is True for m in ctx.directory()), "forbidden")


def _page(ctx, *, options, member=None, cursor=None, limit=10):
    # Both ports reauthorize and filter BEFORE paging in F's current snapshot.
    read = ctx.pledge_options if options else ctx.pledges
    page = read(member=member, cursor=cursor, limit=limit)
    _require(_fields(page, {"items", "next_cursor"}) and type(page["items"]) is list
             and len(page["items"]) <= limit, "unavailable")
    token = page["next_cursor"]
    _require(token is None or (_text(token, 2048) and token != cursor and page["items"]), "unavailable")
    last = None
    for item in page["items"]:
        _require(_origin(item) if options else _pledge(item), "stale")
        source = item if options else item["source"]
        _require(member is None or member in source["members"], "forbidden")
        key = item["room" if options else "id"]
        _require(last is None or key < last, "unavailable")
        last = key
    return page


def public_summary(ctx, member, limit=3):
    """D receives only the member's unfinished pledges, never an unshared result."""
    _require(positive(limit) and limit <= 20)
    _view(ctx, member)
    _known(ctx, member)
    result = []
    cursor = None
    previous = None
    while True:
        page = _page(ctx, options=False, member=member, cursor=cursor, limit=20)
        for item in page["items"]:
            _require(previous is None or item["id"] < previous, "unavailable")
            previous = item["id"]
            if item["status"] in ("open", "bound"):
                result.append({key: item[key] for key in ("id", "status", "room", "lit", "won")})
                if len(result) == limit:
                    return result
        cursor = page["next_cursor"]
        if cursor is None:
            return result


def _dispatch(ctx, request):
    _view(ctx)
    action, payload = request["action"], request["payload"]
    if action in ("pledges.options", "pledges.list"):
        _require(payload.keys() <= {"member", "cursor", "limit"})
        limit = payload.get("limit", 10)
        _require(positive(limit) and limit <= 20)
        _require("cursor" not in payload or _text(payload["cursor"], 2048))
        if "member" in payload:
            _known(ctx, payload["member"])
        return _page(ctx, options=action == "pledges.options", **payload)

    if action == "pledges.create":
        _require(payload.keys() == {"ref"} and reference(payload["ref"]))
        ref = payload["ref"]
        source = ctx.pledge_source(ref)
        _require(_origin(source) and source["ref"] == ref, "stale")
        created = ctx.create_pledge(ref)
        _require(_pledge(created) and created["source"] == source, "stale")
        return created

    _require(action in ("pledges.cancel", "pledges.prefill"))
    _require(payload.keys() == {"id"} and positive(payload["id"]))
    key = payload["id"]
    current = ctx.pledge(key)
    _require(_pledge(current) and current["id"] == key, "stale")
    source = current["source"]
    if action == "pledges.cancel":
        rev = request["expected_rev"]
        _require(rev == current["rev"], "conflict")
        _require(current["status"] == "open", "not_ready")
        cancelled = ctx.cancel_pledge(key, rev)
        _require(_pledge(cancelled) and cancelled["status"] == "cancelled"
                 and cancelled["id"] == key and cancelled["rev"] == rev + 1
                 and cancelled["source"] == source and cancelled["room"] is None
                 and cancelled["invite"]["id"] == current["invite"]["id"], "stale")
        return cancelled

    _require(current["status"] == "open", "not_ready")
    plan = ctx.prefill_pledge(key)
    _require(_fields(plan, {"id", "invite", "members", "host"}) and positive(plan["id"])
             and plan["id"] == key and _ticket(plan["invite"]) and plan["invite"] == current["invite"], "stale")
    _require(_same_team(source, plan), "selection_changed")
    return plan


def handle(ctx, request):
    """F checks the workspace request receipt before dispatch and rolls back any failed reply."""
    try:
        return ok(_dispatch(ctx, validated(request)))
    except Fault as error:
        return fail(error.code)
    except PermissionError:
        return fail("forbidden")
    except TimeoutError:
        return fail("timeout")
    except Exception:
        # The host boundary never exposes an adapter's raw exception to a client.
        return fail("unavailable")
