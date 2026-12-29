"""Read-only member pages in the local owner's public AB6 snapshot."""
from ab6_contract import Fault, fail, ok, positive, reference, validated


def _text(value, limit=None):
    if not isinstance(value, str) or not value or "\0" in value or (limit and len(value) > limit):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _member_id(value):
    # Keep board.valid_member_id semantics without importing the workspace.
    return _text(value) and value == value.strip() and value != "我"


def _read(port, *args):
    """Isolate adapter failures without treating invalid requests as port failures."""
    try:
        return port(*args)
    except Fault:
        raise
    except PermissionError:
        raise Fault("forbidden") from None
    except Exception:
        raise Fault("unavailable") from None


def _directory(ctx):
    rows = _read(ctx.directory)
    if not isinstance(rows, list):
        raise Fault("unavailable")
    members = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("enabled") is not True:
            continue
        key, name, avatar = row.get("id"), row.get("name"), row.get("avatar")
        if (not _member_id(key) or key in members or not _text(name, 300)
                or type(row.get("eligible")) is not bool
                or not (avatar == "" or _text(avatar, 128))):
            raise Fault("unavailable")
        members[key] = dict(id=key, name=name, avatar=avatar, enabled=True, eligible=row["eligible"])
    return members


def _event(row):
    at = row.get("at")
    if (not reference(row.get("ref")) or not _text(row.get("body"), 240)
            or type(at) is not int or not 0 <= at < 2**53):
        raise Fault("unavailable")
    return dict(ref=row["ref"].copy(), body=row["body"], at=at)


def _post(row, member):
    if row.get("author") != member:
        return None
    if not positive(row.get("id")):
        raise Fault("unavailable")
    return dict(_event(row), id=row["id"], author=member)


def _game(row):
    if not positive(row.get("room")) or row.get("game_type") not in ("wolf", "millions", "beacon"):
        raise Fault("unavailable")
    return dict(_event(row), room=row["room"], game_type=row["game_type"])


def _pledge(row):
    status, room = row.get("status"), row.get("room")
    # A also returns final outcomes. Only unfinished challenges belong here.
    if status in ("fulfilled", "missed", "cancelled"):
        return None
    pending = status == "open" and room is None or status == "bound" and positive(room)
    if (not pending or not positive(row.get("id"))
            or row.get("lit") is not None or row.get("won") is not None):
        raise Fault("unavailable")
    return dict(id=row["id"], status=status, room=room, lit=None, won=None)


def _campaign(row):
    if row.get("ruleset") not in ("classic", "pf2e") or type(row.get("won")) is not bool:
        raise Fault("unavailable")
    return dict(_event(row), ruleset=row["ruleset"], won=row["won"])


def _companion(row, member, members):
    peer = row.get("peer")
    if not _member_id(peer) or peer == member or peer not in members:
        return None
    if not positive(row.get("shared_games")):
        raise Fault("unavailable")
    return dict(peer=peer, shared_games=row["shared_games"])


def _section(read, project, limit, key):
    # Each optional port may fail independently. Never retry with a broader audience.
    try:
        rows = _read(read, limit)
    except Fault:
        return None
    if not isinstance(rows, list):
        return None
    result, seen = [], set()
    for row in rows[:limit]:
        if not isinstance(row, dict):
            return None
        try:
            item = project(row)
        except Fault:
            return None
        if item is None:
            continue
        # A wider record might be a private impression, reply or raw game.
        # Never reinterpret its body as an already authorized public summary.
        if row.keys() != item.keys():
            return None
        identity = item["ref"]["memory_id"] if key == "ref" else item[key]
        if identity not in seen:
            seen.add(identity)
            result.append(item)
    return result


def handle(ctx, request):
    try:
        command = validated(request)
        action, payload = command["action"], command["payload"]
        if action == "member_home.directory" and not payload:
            member = None
        elif (action == "member_home.get" and payload.keys() == {"member"}
              and _member_id(payload["member"])):
            member = payload["member"]
        else:
            raise Fault()
        audiences = ((),) if member is None else ((), (member,))
        if ctx.actor != "我" or ctx.card_owner is not None or ctx.audience not in audiences:
            raise Fault("forbidden")
        members = _directory(ctx)
    except Fault as error:
        return fail(error.code)

    if member is None:
        return ok(dict(members=list(members.values())))
    if member not in members:
        return fail("forbidden")

    def summary(domain, project, key):
        return _section(lambda limit: ctx.summary(domain, member, limit=limit), project, 3, key)

    return ok(dict(
        member=members[member],
        activity=_section(lambda limit: ctx.activity(member, limit=limit),
                          lambda row: _post(row, member), 5, "id"),
        games=_section(lambda limit: ctx.games(member, limit=limit), _game, 5, "room"),
        pledges=summary("pledges", _pledge, "id"),
        campaigns=summary("campaign_album", _campaign, "ref"),
        relationships=summary("relationship_story", lambda row: _companion(row, member, members), "peer"),
    ))
