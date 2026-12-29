"""Attach a pledge to an AP1 ticket, never to a client-supplied room or roster."""
import uuid

import ap_actions
import ap_host
import public_rounds
from ab6_contract import Fault, positive, reference
from ab6_members import page
from db_writes import require_one


def _seats(table):
    return dict(game_type=table.game_type,
                members=[p["agent"] for p in table.players if p["agent"] is not None],
                host=any(p["agent"] is None and not p.get("peer") for p in table.players),
                guests=sum(bool(p.get("peer")) for p in table.players))


def _same(source, selection):
    return (selection["game_type"] == "beacon" and not selection["guests"]
            and selection["host"] == source["host"]
            and sorted(selection["members"]) == sorted(source["members"]))


def _normal(table):
    return (table.status == "ended" and getattr(table, "game_type", None) == "beacon"
            and len(table.ledger) == 3 and all(type(e["success"]) is bool for e in table.ledger)
            and public_rounds._facts(table, shared=True)["automatic"])


def _source(ap, ref, audience):
    if not reference(ref):
        raise Fault()
    fact = ap.resolve(ref, audience)
    if fact["game_type"] != "beacon":
        raise Fault("stale")
    table = ap_host._room(ap.c, fact["room"])
    seats = _seats(table)
    if (seats["guests"] or seats["members"] != fact["witnesses"] or not _normal(table)
            or not ap.restoring and not ap.summary(fact["room"])["automatic"]):
        raise Fault("stale")
    return dict(ref=fact["ref"], room=fact["room"], members=seats["members"], host=seats["host"],
                lit=sum(e["success"] for e in table.ledger))


def _ticket(c, row):
    draft = ap_actions._get(c, row["invite"])
    if (draft["kind"] != "invite" or draft["initiator"] or
            (draft["memory_id"], draft["source_rev"], draft["source_room"]) !=
            (row["memory_id"], row["source_rev"], row["source_room"])):
        raise Fault("storage")
    return draft


def _project(ap, row, audience=(), *, binding=False, ending=False):
    source = _source(ap, dict(memory_id=row["memory_id"], rev=row["source_rev"]), audience)
    draft = _ticket(ap.c, row)
    if (source["room"] != row["source_room"] or not _same(source, ap_actions._draft(draft))):
        raise Fault("storage")
    status, lit, room = row["status"], row["lit"], row["room"]
    if binding or room is not None:
        if (draft["action"] != "invite.consume" or draft["rev"] != row["invite_rev"] + 1
                or not binding and draft["room_id"] != room):
            raise Fault("storage")
    elif draft["action"] == "invite.revoke" or draft["expires"] <= ap.now:
        status = "cancelled"
    elif draft["action"] != "invite.accept" or status != "open":
        raise Fault("storage")
    if room is not None:
        game = ap_host._room(ap.c, room)
        if not _same(source, _seats(game)):
            raise Fault("stale")
        if status in ("fulfilled", "missed"):
            if not _normal(game) or sum(e["success"] for e in game.ledger) != lit:
                raise Fault("stale")
        elif status == "bound" and game.status == "ended" and not ending:
            if not ap.restoring or not _normal(game):
                raise Fault("stale")
        elif status == "cancelled" and (game.status != "ended" or _normal(game)):
            raise Fault("storage")
    return dict(id=row["id"], rev=row["rev"], goal="all_lit", source=source,
                invite=dict(id=row["invite"], rev=row["invite_rev"]), status=status, room=room,
                lit=lit, won=None if lit is None else lit >= 2)


class Pledges:
    def __init__(self, ap, audience=(), command=None):
        self.ap, self.c, self.audience, self.command = ap, ap.c, audience, command
        self.changed = None

    def pledge_source(self, ref):
        try:
            return _source(self.ap, ref, self.audience)
        except ValueError:
            raise Fault("stale") from None

    def pledge_options(self, member=None, cursor=None, limit=10):
        def sources(before):
            seen = set()
            for memory, rev, room in self.c.execute("""SELECT m.id,m.rev,m.origin_id FROM bond_memories m
                    JOIN wolf_rooms r ON r.id=m.origin_id WHERE m.source='game' AND m.kind='event'
                    AND r.game_type='beacon' AND m.origin_id<? ORDER BY m.origin_id DESC,m.id DESC""",
                                                   before or (2**53,)):
                if room in seen:
                    continue
                try:
                    item = self.pledge_source(dict(memory_id=memory, rev=rev))
                except Fault:
                    continue
                seen.add(room)
                if member is None or member in item["members"]:
                    yield item
        return page(sources, lambda s: (s["room"],), cursor, limit, "pledge_options", member)

    def pledge(self, id):
        if not positive(id):
            raise Fault()
        row = self.c.execute("SELECT * FROM ab6_pledges WHERE id=?", (id,)).fetchone()
        if row is None:
            raise Fault("stale")
        try:
            return _project(self.ap, row, self.audience)
        except ValueError:
            raise Fault("stale") from None

    def pledges(self, member=None, cursor=None, limit=10):
        def items(before):
            for row in self.c.execute("SELECT * FROM ab6_pledges WHERE id<? ORDER BY id DESC", before or (2**53,)):
                try:
                    item = _project(self.ap, row, self.audience)
                except ValueError:
                    continue
                if member is None or member in item["source"]["members"]:
                    yield item
        return page(items, lambda p: (p["id"],), cursor, limit, "pledges", member)

    def _action(self, action, **kwargs):
        if action in ap_actions.WRITES:
            # Private AP1 operation numbers cannot collide with AB6 request IDs.
            kwargs["request_id"] = "ab6:" + uuid.uuid4().hex
        result = ap_actions.handle(self.c, self.ap, dict(action=action, **kwargs))
        if not result["ok"]:
            code = result["error"]["code"]
            if code in ("expired", "invalid_source", "revoked", "missing", "not_accepted"):
                code = "stale"
            elif code in ap_actions.RETRYABLE:
                code = "busy"
            raise Fault(code)
        return result["data"]

    def create_pledge(self, ref):
        if (not self.command or self.command["action"] != "pledges.create"
                or self.command["payload"] != {"ref": ref} or self.changed is not None):
            raise Fault("forbidden")
        source = self.pledge_source(ref)
        old = self.c.execute("""SELECT * FROM ab6_pledges WHERE source_room=?
                             AND status IN ('open','bound')""", (source["room"],)).fetchone()
        if old:
            if old["status"] != "open" or self.pledge(old["id"])["status"] != "cancelled":
                raise Fault("duplicate")
            revoke(self.c, old["invite"])
        proposal = self._action("invite.propose", ref=ref)
        accepted = self._action("invite.accept", expected_rev=proposal["rev"], payload={"id": proposal["id"]})
        self.changed = require_one(self.c.execute("""INSERT INTO ab6_pledges
            (rev,memory_id,source_rev,source_room,invite,invite_rev,status) VALUES(1,?,?,?,?,?,'open')""",
            (ref["memory_id"], ref["rev"], source["room"], accepted["id"], accepted["rev"]))).lastrowid
        return self.pledge(self.changed)

    def cancel_pledge(self, id, expected_rev):
        if (not self.command or self.command["action"] != "pledges.cancel" or self.changed is not None
                or self.command["payload"] != {"id": id} or expected_rev != self.command["expected_rev"]):
            raise Fault("forbidden")
        item = self.pledge(id)
        if item["rev"] != expected_rev or item["status"] != "open":
            raise Fault("conflict")
        ticket = item["invite"]
        self._action("invite.revoke", expected_rev=ticket["rev"], payload={"id": ticket["id"]})
        revoke(self.c, ticket["id"])
        self.changed = id
        return self.pledge(id)

    def prefill_pledge(self, id):
        item = self.pledge(id)
        if item["status"] != "open":
            raise Fault("stale")
        ticket = item["invite"]
        draft = self._action("invite.prefill", expected_rev=ticket["rev"], payload={"id": ticket["id"]})
        if not _same(item["source"], draft["config"]):
            raise Fault("stale")
        return dict(id=id, invite=ticket, members=item["source"]["members"], host=item["source"]["host"])


def revoke(c, invite):
    if c.execute("SELECT 1 FROM ab6_pledges WHERE invite=? AND status='open'", (invite,)).fetchone():
        require_one(c.execute("UPDATE ab6_pledges SET status='cancelled',rev=rev+1 WHERE invite=? AND status='open'",
                              (invite,)))


def bind(ap, module, ctx, row, ticket, room):
    """The host has consumed the ticket on this connection, but has not committed the INSERT."""
    if module is None:
        raise Fault("unavailable")
    item = _project(ap, row, binding=True)
    table = ap_host._room(ap.c, room)
    game = dict(_seats(table), room=room, invite=ticket)
    if (table.status != "playing" or item["status"] != "open" or item["invite"] != ticket
            or _ticket(ap.c, row)["room_id"] != room or not _same(item["source"], game)
            or module.bind(ctx, item, game) is not True):
        raise Fault("selection_changed")
    require_one(ap.c.execute("""UPDATE ab6_pledges SET room=?,rev=rev+1,status='bound'
                              WHERE id=? AND rev=? AND status='open'""", (room, item["id"], item["rev"])))


def settle(ap, module, ctx, row):
    room = row["room"]
    game = ap_host._room(ap.c, room)
    if game.status != "ended":
        return
    status, lit = "cancelled", None
    try:
        item = _project(ap, row, ending=True)
    except ValueError:
        item = None  # The real game can still finish if its previous source became unavailable.
    if _normal(game):
        # No component, lost permission, or missing evidence must never turn
        # a normal finish into an early stop. Recheck the binding at restart.
        if not item or not module or not ap.summary(room)["automatic"]:
            return
        outcome = dict(_seats(game), room=room, ended=True, normal=True, authorized=True,
                       ledger=[dict(success=entry["success"]) for entry in game.ledger])
        result = module.settle(ctx, item, outcome)
        lit = sum(e["success"] for e in game.ledger)
        status = "fulfilled" if lit == 3 else "missed"
        if (not isinstance(result, dict) or type(result.get("lit")) is not int or type(result.get("won")) is not bool
                or result != dict(status=status, lit=lit, won=lit >= game.goal)):
            raise Fault("storage")
    require_one(ap.c.execute("""UPDATE ab6_pledges SET rev=rev+1,status=?,lit=?
                              WHERE id=? AND rev=? AND status='bound'""", (status, lit, row["id"], row["rev"])))


def validate_pledges(c, profiles, damaged):
    ap = ap_host.Context(c, profiles, restoring=True, damaged=damaged)
    for row in c.execute("SELECT * FROM ab6_pledges"):
        if not all(positive(row[k]) for k in ("id", "memory_id", "source_room", "invite")):
            raise Fault("storage")
        if row["source_room"] in damaged or row["room"] in damaged:
            continue  # Already quarantined by the workspace backup report.
        _project(ap, row)
