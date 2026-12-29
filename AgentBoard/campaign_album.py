"""AB6 owner-only album. The host owns the archive projection and the transaction."""
import re

from ab6_contract import Fault, fail, ok, positive, reference, validated


_SNAPSHOT = frozenset({"archive_id", "rev", "stamp", "ruleset", "won", "witnesses", "at"})
_EVENT = _SNAPSHOT | {"body"}


def _text(value):
    if not isinstance(value, str) or not value or "\0" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _member(value):
    return _text(value) and value != "我" and value == value.strip()


def _hex(value, length):
    return (isinstance(value, str) and len(value) == length
            and re.fullmatch("[0-9a-f]+", value) is not None)


def _people(ids):
    return (isinstance(ids, (list, tuple)) and all(map(_member, ids))
            and len(set(ids)) == len(ids))


def normalize(snapshot):
    """Only the two structured outcome fields contribute text to shared_history."""
    if not isinstance(snapshot, dict) or snapshot.keys() != _SNAPSHOT:
        raise Fault()
    ids = snapshot["witnesses"]
    if not (_hex(snapshot["archive_id"], 32) and positive(snapshot["rev"])
            and _hex(snapshot["stamp"], 64) and snapshot["ruleset"] in ("classic", "pf2e")
            and type(snapshot["won"]) is bool and isinstance(ids, list)
            and 2 <= len(ids) <= 12 and _people(ids)
            and type(snapshot["at"]) is int and 0 <= snapshot["at"] < 2**53):
        raise Fault()
    system = "经典跑团" if snapshot["ruleset"] == "classic" else "PF2e"
    result = "成功" if snapshot["won"] else "未成功"
    return dict(snapshot, witnesses=ids.copy(), body=f"{system} · 冒险{result}。")


def verify(event, snapshot, audience):
    """Compare an Event (without its memory ref) against a fresh trusted projection."""
    if not isinstance(event, dict) or event.keys() != _EVENT or not _people(audience):
        return False
    try:
        expected = normalize(snapshot)
    except Fault:
        return False
    # Python equality alone conflates True, 1 and 1.0 in stored evidence.
    return (all(type(event[k]) is type(v) and event[k] == v for k, v in expected.items())
            and all(member in expected["witnesses"] for member in audience))


def _owner(ctx):
    if (ctx.actor != "我" or not _people(ctx.audience)
            or ctx.card_owner is not None and ctx.audience != (ctx.card_owner,)):
        raise Fault("forbidden")


def _directory(ctx):
    # Eligibility for a new model call is separate from a historical witness.
    active = set()
    for entry in ctx.directory():
        if (not isinstance(entry, dict) or not _member(entry.get("id"))
                or entry.get("enabled") is not True or entry["id"] in active):
            raise Fault("stale")
        active.add(entry["id"])
    return active


def _visible(event, active, audience):
    ids = event["witnesses"]
    if not active.issuperset(ids) or not all(m in ids for m in audience):
        raise Fault("stale")


def _preview(ctx, archive_id):
    event = normalize(ctx.campaign(archive_id))
    if event["archive_id"] != archive_id:
        raise Fault("stale")
    _visible(event, _directory(ctx), ctx.audience)
    return event


def _saved(ctx, value, active, member=None, expected=None):
    if (not isinstance(value, dict) or value.keys() != _EVENT | {"ref"}
            or not reference(value["ref"]) or not _hex(value["archive_id"], 32)):
        raise Fault("stale")
    event = {k: value[k] for k in _EVENT}
    if (expected is not None and event != expected
            or not verify(event, ctx.campaign(event["archive_id"]), ctx.audience)):
        raise Fault("stale")
    _visible(event, active, () if member is None else (member,))
    return dict(event, witnesses=event["witnesses"].copy(), ref=value["ref"].copy())


def _cursor(value):
    return _text(value) and len(value) <= 2048


def _page(ctx, payload, *, saved):
    allowed = {"limit", "cursor", "member"} if saved else {"limit", "cursor"}
    limit, cursor, member = payload.get("limit", 10), payload.get("cursor"), payload.get("member")
    if (not payload.keys() <= allowed or not positive(limit) or limit > 20
            or "cursor" in payload and not _cursor(cursor)
            or "member" in payload and not _member(member)):
        raise Fault()
    active = _directory(ctx)
    if member is not None and member not in active:
        raise Fault("forbidden")
    page = (ctx.campaign_events(member=member, cursor=cursor, limit=limit) if saved
            else ctx.campaign_candidates(cursor=cursor, limit=limit))
    if (not isinstance(page, dict) or page.keys() != {"items", "next_cursor"}
            or not isinstance(page["items"], list) or len(page["items"]) > limit):
        raise Fault("stale")
    following = page["next_cursor"]
    if following is not None and (not _cursor(following) or not page["items"] or following == cursor):
        raise Fault("stale")

    # F filters before pagination. A race invalidates the whole page and its cursor.
    items, archives = [], set()
    previous = None
    for row in page["items"]:
        if saved:
            item = _saved(ctx, row, active, member)
            key = item["ref"]["memory_id"]
        else:
            item = normalize(row)
            _visible(item, active, ctx.audience)
            del item["body"]
            key = item["at"], item["archive_id"]
        if item["archive_id"] in archives or previous is not None and key >= previous:
            raise Fault("stale")
        previous = key
        archives.add(item["archive_id"])
        items.append(item)
    return dict(items=items, next_cursor=following)


def public_summary(ctx, member, limit=3):
    """D receives only current, confirmed endings, without archive IDs or rosters."""
    result = handle(ctx, {"action": "campaign_album.list", "payload": {"member": member, "limit": limit}})
    if not result["ok"]:
        raise Fault(result["error"]["code"])
    fields = ("ref", "body", "at", "ruleset", "won")
    return [{k: row[k] for k in fields} for row in result["data"]["items"]]


def _forget(ctx, payload, rev):
    if payload.keys() != {"ref"} or not reference(payload["ref"]):
        raise Fault()
    ref = payload["ref"]
    if rev != ref["rev"] or not positive(rev + 1):
        raise Fault("conflict")
    # Deletion remains possible when the independent archive is unavailable.
    receipt = ctx.forget_campaign(ref.copy())
    if (not isinstance(receipt, dict) or receipt.keys() != {"id", "rev", "deleted"}
            or not positive(receipt["id"]) or receipt["id"] != ref["memory_id"]
            or not positive(receipt["rev"]) or receipt["rev"] != rev + 1 or receipt["deleted"] is not True):
        raise Fault("storage")
    return receipt.copy()


def _dispatch(ctx, request):
    action, payload = request["action"], request["payload"]
    _owner(ctx)
    if action in ("campaign_album.candidates", "campaign_album.list"):
        return _page(ctx, payload, saved=action == "campaign_album.list")
    if action == "campaign_album.forget":
        return _forget(ctx, payload, request["expected_rev"])
    archive_id = payload.get("archive_id")
    if not _hex(archive_id, 32):
        raise Fault()
    if action == "campaign_album.preview" and payload.keys() == {"archive_id"}:
        return _preview(ctx, archive_id)
    if (action != "campaign_album.confirm" or payload.keys() != {"archive_id", "stamp"}
            or not _hex(payload["stamp"], 64)):
        raise Fault()
    event = _preview(ctx, archive_id)
    if request["expected_rev"] != event["rev"] or payload["stamp"] != event["stamp"]:
        raise Fault("conflict")
    result = ctx.confirm_campaign(dict(event, witnesses=event["witnesses"].copy()))
    return _saved(ctx, result, _directory(ctx), expected=event)


def handle(ctx, request):
    """F binds idempotency to the validated command and rolls back any non-ok result."""
    try:
        return ok(_dispatch(ctx, validated(request)))
    except Fault as error:
        return fail(error.code)
    except Exception:
        # Archive/adapter exceptions can contain paths or private campaign text.
        return fail("unavailable")
