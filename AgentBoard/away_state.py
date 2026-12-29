"""Member-local clock and disposable projections of host-authorized feedback.

Only the clock changes base. Rebuild for each scoring audience, even when
the previous projection belonged to the same member. Nothing here attests a
source, records consent, or supplies model input.
"""
from types import MappingProxyType

import away_contract as ac


_HOUR = 3600
_WINDOW = 6 * _HOUR
_REFUSAL = _HOUR // 2
_LIMIT = 64

# Target during inactivity and seconds per point. All periods divide an hour
# and even the furthest valid starting point reaches its target within a day.
_DRIFT = (
    ("energy", 90, 300),
    ("social_need", 85, 900),
    ("curiosity", 60, 1200),
    ("boredom", 80, 600),
    ("competitive_drive", 50, 1200),
    ("mood", 0, 450),
)

# Columns follow _DRIFT. A reply costs the writer energy, not its recipient.
# A delivered invitation stimulates curiosity only. A seat requires opened.
_CHANGES = MappingProxyType({
    "confirmed": (  0,   0,  6,  -3,  2,   2),
    "post":      ( -6, -12,  0,  -8,  0,   4),
    "reply":     ( -4,  -9,  2,  -6,  0,   3),
    "invited":   (  0,   0,  6,   0,  0,   0),
    "accepted":  ( -1,   0,  0,   0,  0,   2),
    "opened":    (-16, -14,  4, -18,  6,   4),
    "won":       (-12,  -6,  2, -10, -4,  12),
    "missed":    (-12,  -6,  2, -10, 14, -12),
    "fulfilled": (-12,  -6,  2, -10, -8,  16),
})
_RECEIVED = (0, -6, 4, -4, 0, 6)


def initial(member, *, now):
    """Use when the host has no row for this exact member ID."""
    ac.check(ac.member(member) and ac.integer(now, 0, ac.MAX_TIME))
    return dict(member=member, at=now, base=dict(ac.BASELINE), values=dict(ac.BASELINE),
                effects=[], remainder=0, ignore_through=None)


def _minimum(field):
    return -100 if field == "mood" else 0


def _check_event(event):
    ac.check(ac.fields(event, ("key", "kind", "at", "expires", "ref", "room", "intent", "audience", "actor")))
    ac.check(ac.text(event["key"], 192) and event["kind"] in ac.FEEDBACK
             and ac.member(event["actor"]) and ac.unique(event["audience"], ac.member, 1, 16))
    start = event["at"]
    ac.check(ac.integer(start, 0, ac.MAX_TIME)
             and ac.integer(event["expires"], start + 1, min(ac.MAX_TIME, start + 7 * ac.DAY)))
    if event["intent"] is None:
        ac.check(ac.reference(event["ref"]) and ac.integer(event["room"]))
    else:
        ac.check(ac.integer(event["intent"]) and event["ref"] is None and event["room"] is None)


def _checked_previous(state):
    ac.check(ac.fields(state, ("member", "at", "base", "values", "effects"),
                       ("remainder", "ignore_through", "decline_dedup")))
    ac.check(ac.member(state["member"]) and ac.integer(state["at"], 0, ac.MAX_TIME))
    cutoff = state.get("ignore_through")
    ac.check(cutoff is None or ac.integer(cutoff, 0, state["at"]))
    seconds = state.get("remainder", 0)
    ac.check(seconds is None or ac.integer(seconds, 0, _HOUR - 1))
    for row in (state["base"], state["values"]):
        ac.check(ac.fields(row, ac.BASELINE)
                 and all(ac.integer(v, _minimum(k), 100) for k, v in row.items()))
    ac.check(type(state["effects"]) is list and len(state["effects"]) <= _LIMIT)
    previous = list(state["effects"])
    dedup = state.get("decline_dedup", {})
    ac.check(type(dedup) is dict and len(dedup) <= _LIMIT)
    for key, entry in dedup.items():
        ac.check(ac.fields(entry, ("at", "expires", "ref", "room", "intent", "audience")))
        previous.append(dict(entry, key=key, actor=state["member"], kind="declined"))
    for event in previous:
        _check_event(event)
    return previous


def _clock(state, now, enabled):
    """A null remainder stops the clock. The resume watermark excludes old deliveries."""
    at = max(now, state["at"])
    base = dict(state["base"])
    carry = state.get("remainder", 0)
    if not enabled:
        return at, base, None, at
    if carry is None:
        # T has no subsecond order. An old delivery can share the resume second.
        return at, base, 0, at

    elapsed = at - state["at"]
    active = min(elapsed, ac.DAY)
    for field, target, period in _DRIFT:
        steps = (carry % period + active) // period
        gap = target - base[field]
        base[field] += max(-steps, min(steps, gap))
    return at, base, (carry + elapsed) % _HOUR, state.get("ignore_through")


def _live_feedback(event, at):
    """Visible evidence can establish scope or revision even for a bystander."""
    kind = event["kind"]
    age = at - event["at"]
    if kind == "declined":
        # The short refusal can end before the newer AP1 revision stops
        # excluding stale receipts. This never prolongs the cooldown.
        revised = event["ref"] is not None and event["ref"]["rev"] > 1
        return age < (_WINDOW if revised else _REFUSAL)
    if kind not in _CHANGES or age >= _WINDOW:
        return False
    return event["intent"] is None or kind not in ("confirmed", "post", "reply")


def _visible(events, member, latest, at, cutoff):
    return [e for e in events if member in e["audience"] and e["actor"] in e["audience"]
            and e["at"] <= latest and at < e["expires"] and (cutoff is None or e["at"] > cutoff)]


def _deliver(cached, event, at):
    """A replay or stale receipt cannot switch the member to another audience."""
    for old in cached:
        if old["key"] == event["key"]:
            ac.check(old == event, "conflict")
            return cached
    if not _live_feedback(event, at):
        return cached
    ref = event["ref"]
    if ref is not None:
        for old in cached:
            prior = old["ref"]
            if (prior and prior["memory_id"] == ref["memory_id"] and prior["rev"] > ref["rev"]
                    and _live_feedback(old, at)):
                return cached
    # An admitted new delivery must not carry any evidence unavailable to
    # even one new recipient, including scoped refusal metadata.
    audience = set(event["audience"])
    shared = [e for e in cached if audience.issubset(e["audience"])]
    return [*shared, event]


def _collect(member, events, at):
    """Only visible evidence can take a key or supersede a revision."""
    by_key = {}
    for event in events:
        ac.check(by_key.setdefault(event["key"], event) == event, "conflict")

    eligible = []
    revisions = {}
    for event in by_key.values():
        if not _live_feedback(event, at):
            continue
        ref = event["ref"]
        if ref is not None:
            mid = ref["memory_id"]
            revisions[mid] = max(revisions.get(mid, 0), ref["rev"])
        # F routes received replies and invitations to the actual recipient only.
        if member == event["actor"] or event["kind"] in ("reply", "invited"):
            eligible.append(event)

    # Late delivery of an older revision cannot stack with a newer one.
    return [e for e in eligible if e["ref"] is None
            or e["ref"]["rev"] == revisions[e["ref"]["memory_id"]]]


def _scope(event):
    ref = event["ref"]
    origin = (event["room"], ref["memory_id"], ref["rev"]) if ref else event["intent"]
    return origin, tuple(event["audience"])


def _select(events, at):
    # Keep cooldowns ahead of their suppressed invitations, but never let
    # either evict an unrelated active effect. D alone owns the actual votes.
    ordered = sorted(events, key=lambda e: (e["at"], e["key"]))
    refusals = [e for e in ordered if e["kind"] == "declined"]
    cooling = [e for e in refusals if at - e["at"] < _REFUSAL]
    declined = {_scope(e) for e in cooling}
    suppressed, active = [], []
    for event in ordered:
        if event["kind"] == "invited" and _scope(event) in declined:
            suppressed.append(event)
        elif event["kind"] != "declined":
            active.append(event)
    retained = (suppressed + cooling + active)[-_LIMIT:]
    effects = [dict(e, ref=dict(e["ref"]) if e["ref"] else None, audience=list(e["audience"]))
               for e in retained]
    # A full projection may have no space for the refusal that prevents a
    # delayed invite from being counted. Keep only its scoped deduplication data.
    retained_keys = {e["key"] for e in retained}
    dedup = {e["key"]: dict(at=e["at"], expires=e["expires"], room=e["room"], intent=e["intent"],
                            ref=dict(e["ref"]) if e["ref"] else None, audience=list(e["audience"]))
             for e in refusals[-_LIMIT:] if e["key"] not in retained_keys}
    return effects, active[-_LIMIT:], dedup


def _project(member, base, active, at):
    total = [0] * len(_DRIFT)
    for event in active:
        received = event["kind"] == "reply" and event["actor"] != member
        changes = _RECEIVED if received else _CHANGES[event["kind"]]
        remaining = _WINDOW - (at - event["at"])
        for i, delta in enumerate(changes):
            total[i] += delta * remaining

    # Sum signed fractions, round a half away from zero once, then clamp.
    values = {}
    for (field, _, _), amount in zip(_DRIFT, total, strict=True):
        points = (abs(amount) + _WINDOW // 2) // _WINDOW
        value = base[field] + (points if amount >= 0 else -points)
        values[field] = max(_minimum(field), min(100, value))
    return values


def _update(state, events, now, enabled, *, reuse):
    previous = _checked_previous(state)
    ac.check(ac.integer(now, 0, ac.MAX_TIME) and type(enabled) is bool and type(events) is list)
    for event in events:
        _check_event(event)
    member = state["member"]
    at, base, remainder, cutoff = _clock(state, now, enabled)
    current = _visible(events, member, now, at, cutoff) if enabled else []
    if enabled and reuse:
        # A tick may age prior deliveries but cannot promote a future cached event.
        cached = _visible(previous, member, state["at"], at, cutoff)
        current = _deliver(cached, current[0], at) if current else cached
    effects, active, dedup = _select(_collect(member, current, at), at)
    result = dict(member=member, at=at, base=base, values=_project(member, base, active, at),
                  effects=effects, remainder=remainder, ignore_through=cutoff)
    if dedup:
        result["decline_dedup"] = dedup
    return result


def advance(state, *, now, enabled=True):
    """Age the existing projection on the same grant, or stop its clock."""
    return _update(state, [], now, enabled, reuse=True)


def reduce_event(state, event, *, now):
    """Add one committed delivery to an unchanged scope. A receipt cannot enable a member."""
    ac.check(type(state) is dict)
    return _update(state, [event], now, state.get("remainder", 0) is not None, reuse=True)


def rebuild(state, events, *, now, enabled=True):
    """Replace all evidence with F's complete, freshly authorized set for this audience."""
    return _update(state, events, now, enabled, reuse=False)
