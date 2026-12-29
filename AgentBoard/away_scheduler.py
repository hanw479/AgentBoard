"""Decide one opportunity on a bounded, authorized page. F owns time and claims."""
from datetime import date

import away_contract as ac


_CLOCK = ("now", "day", "day_end", "quiet_until", "rev", "interval", "enabled", "paused")
_WAKE = ("key", "root", "kind", "job", "ref", "room", "parent", "intent", "rev", "actor",
         "due", "expires", "defers", "chain", "valid")
_AP = ("confirmed", "parent")
_VOTES = ("organize", "invitee")
_PAID = _AP + _VOTES


def _time(value):
    return ac.integer(value, 0, ac.MAX_TIME)


def _validate_clock(clock, cursor):
    ac.check(ac.fields(clock, _CLOCK) and ac.fields(cursor, ("at", "last", "rev")))
    ac.check(_time(clock["now"]) and _time(clock["day_end"]) and clock["now"] < clock["day_end"])
    ac.check(clock["quiet_until"] is None or _time(clock["quiet_until"]))
    ac.check(ac.integer(clock["rev"]) and ac.integer(clock["interval"], ac.TICK, 3600))
    ac.check(type(clock["enabled"]) is bool and type(clock["paused"]) is bool)
    ac.check(ac.text(clock["day"], 10))
    try:
        day = date.fromisoformat(clock["day"])
    except ValueError:
        raise ac.Fault() from None
    ac.check(day.isoformat() == clock["day"])
    ac.check(_time(cursor["at"]) and ac.integer(cursor["rev"]))
    ac.check(cursor["last"] is None or ac.text(cursor["last"], 192))


def _validate(wake):
    ac.check(ac.fields(wake, _WAKE))
    kind, rev = wake["kind"], wake["rev"]
    ac.check(kind in ac.KINDS and ac.integer(rev) and type(wake["valid"]) is bool)
    ac.check(_time(wake["due"]) and _time(wake["expires"]))
    ac.check(ac.integer(wake["defers"], 0, ac.MAX_DEFERS) and ac.integer(wake["chain"], 0, ac.MAX_CHAIN))
    if kind in _AP:
        job, ref = wake["job"], wake["ref"]
        ac.check(ac.integer(job) and ac.reference(ref) and ac.integer(wake["room"]))
        ac.check(ac.integer(wake["parent"]) if kind == "parent" else wake["parent"] is None)
        ac.check(wake["actor"] is None and wake["intent"] is None)
        ac.check(wake["key"] == f"ap:{job}" and wake["root"] == f"ap:{ref['memory_id']}:{ref['rev']}")
    else:
        intent = wake["intent"]
        ac.check(ac.integer(intent) and all(wake[k] is None for k in ("job", "room", "ref", "parent")))
        ac.check(ac.member(wake["actor"]) if kind in _VOTES else wake["actor"] is None)
        ac.check(wake["key"] == f"g:{intent}:{rev}:{kind}" and wake["root"] == f"g:{intent}")


def _page(pending):
    ac.check(type(pending) is list and len(pending) <= ac.MAX_BATCH)
    by_key, versions = {}, {}
    for wake in pending:
        _validate(wake)
        previous = by_key.setdefault(wake["key"], wake)
        ac.check(previous == wake, "conflict")
        if wake["intent"] is not None:
            intent = wake["intent"]
            versions[intent] = max(versions.get(intent, 0), wake["rev"])
    # A single D state can have an expiry alarm alongside just one live stage.
    stages = set()
    for key in sorted(by_key):
        wake = by_key[key]
        intent = wake["intent"]
        stale = intent is not None and wake["rev"] < versions[intent]
        if intent is not None and not stale and wake["valid"] and wake["kind"] != "expire":
            ac.check(intent not in stages, "conflict")
            stages.add(intent)
        yield wake, stale


def _closed(wake, at):
    if not wake["valid"]:
        return True
    if wake["kind"] == "expire":
        return False
    return (max(at, wake["due"]) >= wake["expires"] or
            wake["kind"] in _AP and wake["chain"] == ac.MAX_CHAIN)


def _order(wake):
    return wake["due"], wake["room"] is None, wake["room"] or wake["intent"], wake["job"] or 0, wake["key"]


def _choose(candidates, last):
    """Alternate AP and gathering. Cap each round so new IDs cannot postpone the wrap."""
    heads = {"ap": {}, "g": {}}
    for wake in sorted(candidates, key=_order):
        group = "ap" if wake["room"] is not None else "g"
        heads[group].setdefault(wake["room"] or wake["intent"], wake)

    # The opaque K stores both scans even when the last successful row has left the page.
    previous, scans = None, {"ap": (0, 0), "g": (0, 0)}
    parts = last.split("/") if last else []
    if len(parts) == 5 and parts[0] in scans and all(
            s.isascii() and s.isdecimal() and ac.integer(int(s), 0) for s in parts[1:]):
        previous = parts[0]
        scans["ap"] = int(parts[1]), int(parts[2])
        scans["g"] = int(parts[3]), int(parts[4])

    groups = [g for g in heads if heads[g]]
    if len(groups) == 2 and previous:
        groups.remove(previous)
    group = min(groups, key=lambda g: _order(next(iter(heads[g].values()))))
    scopes = heads[group]
    position, upper = scans[group]
    if not position:
        chosen, upper = next(iter(scopes)), max(scopes)
    else:
        chosen = min((i for i in scopes if position < i <= upper), default=None)
        if chosen is None:
            upper = max(scopes)
            chosen = min((i for i in scopes if i != position), default=position)
    scans[group] = chosen, upper
    token = "/".join(map(str, (group, *scans["ap"], *scans["g"])))
    return scopes[chosen]["key"], token


def plan_tick(clock, cursor, pending):
    """Plan one step, without granting eligibility or changing an unselected due row."""
    _validate_clock(clock, cursor)
    now = clock["now"]
    at = max(now, cursor["at"])
    last = cursor["last"] if cursor["rev"] == clock["rev"] else None
    dropped, deferred, candidates = [], [], []
    timers = []
    for wake, stale in _page(pending):
        key, kind = wake["key"], wake["kind"]
        if stale or not clock["enabled"] or _closed(wake, at):
            dropped.append(key)
            continue
        if clock["paused"]:
            continue
        if at > now:
            timers.append(at)
            continue

        due = wake["due"]
        if kind == "expire":
            due = max(due, wake["expires"])
        if kind in _PAID:
            quiet = clock["quiet_until"]
            if quiet is not None and due <= now < quiet:
                if quiet >= wake["expires"]:
                    dropped.append(key)
                    continue
                # This is a host time constraint, not one of C's three decisions.
                deferred.append(dict(key=key, due=quiet))
                due = quiet
            timers.append(clock["day_end"])
        if due > now:
            timers.append(due)
        else:
            candidates.append(wake)
            if kind != "expire":
                timers.append(wake["expires"])

    ready = []
    if candidates:
        key, last = _choose(candidates, last)
        ready.append(key)
    # The host re-enters on real progress. Otherwise even a busy ready row backs off.
    if timers or candidates:
        timers.append(min(ac.MAX_TIME, now + clock["interval"]))
    return dict(ready=ready, deferred=deferred, dropped=dropped, next_at=min(timers, default=None),
                cursor=dict(at=at, last=last, rev=clock["rev"]))


def resolve_wake(wake, outcome, *, now):
    """Only an explicit, bounded defer may retain the original unpaid opportunity."""
    _validate(wake)
    ac.check(_time(now) and ac.fields(outcome, ("kind", "due")))
    kind, due = outcome["kind"], outcome["due"]
    ac.check(kind in ("defer", "dispatch", "drop", "settled"))
    if kind != "defer":
        ac.check(due is None)
        return None
    ac.check(_time(due) and due > now)
    if (_closed(wake, now) or wake["defers"] >= ac.MAX_DEFERS or due >= wake["expires"]
            or wake["kind"] == "expire"):
        return None
    return dict(wake, due=due, defers=wake["defers"]+1, ref=wake["ref"] and wake["ref"].copy())
