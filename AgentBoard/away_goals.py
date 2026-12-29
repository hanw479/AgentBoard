"""Private Beacon and gathering intentions over current, host-authorized AB6-R2 evidence.

The host owns source checks, AP1 admission and receipts. A signal is only a
preference for an existing opportunity, never an invitation or permission.
"""
import json
import re
from copy import deepcopy
from hashlib import sha256

import away_contract as ac

_LIFETIME = 7 * ac.DAY
_MAX_ATTEMPTS = 3
_ACTIVE = ("bound", "open", "invited", "personal")
_TERMINAL = ("fulfilled", "missed", "abandoned", "expired")
_STOP = ("declined", "abandon", "cancel")
_GOAL = ("member", "origin", "phase", "attempts", "expires", "next_at", "invite", "pledge",
         "created", "at", "room", "reason", "seen")
_EVENT = ("key", "kind", "at", "invite", "pledge", "room", "result")
_RESULT = ("members", "host", "guests", "normal", "authorized", "ledger")
_GATHERING_LIVE = ("organizing", "inviting", "ready")


def _time(value):
    return ac.integer(value, 0, ac.MAX_TIME)


def _ticket(value):
    return ac.fields(value, ("id", "rev")) and ac.integer(value["id"]) and ac.integer(value["rev"])


def _origin(value):
    ac.check(ac.fields(value, ("ref", "room", "members", "host", "lit"))
             and ac.reference(value["ref"]) and ac.integer(value["room"])
             and type(value["host"]) is bool and ac.integer(value["lit"], 0, 3)
             and ac.unique(value["members"], ac.member, 2, 6 - int(value["host"])))
    ref = value["ref"]
    return (value["room"], ref["memory_id"], ref["rev"], frozenset(value["members"]),
            value["host"], value["lit"])


def _priority(member, origin):
    # One stable draw per witness and room. A new round, seat order or model
    # must not reroll it. Near misses make a renewed challenge more attractive.
    seed = f"{origin['room']}:{member}".encode()
    interest = sha256(seed).digest()[0] * 100 // 255
    drive = (origin["lit"] + 1) * 25
    return (interest + drive) // 2


def propose(member, origin, *, now):
    """Evaluate a newly confirmed, normal, guest-free Beacon game once."""
    ac.check(ac.member(member) and _time(now))
    _origin(origin)
    if (member not in origin["members"] or origin["lit"] == 3 or now == ac.MAX_TIME
            or _priority(member, origin) < 50):
        return None
    return {"member": member, "origin": deepcopy(origin), "phase": "personal", "attempts": 0,
            "created": now, "at": now, "expires": min(now + _LIFETIME, ac.MAX_TIME), "next_at": now,
            "invite": None, "pledge": None, "room": None, "reason": None, "seen": {}}


def _follow_up(goal, cooldown=0):
    n = goal["attempts"]
    if n == _MAX_ATTEMPTS:
        return None
    # No invitation yet. Wait one hour after a real try, two after the second.
    due = max(goal["at"] + n * 3600, cooldown)
    return due if due < goal["expires"] else None


def _check_goal(goal):
    ac.check(ac.fields(goal, _GOAL) and ac.member(goal["member"]))
    source = goal["origin"]
    identity = _origin(source)
    phase, due = goal["phase"], goal["next_at"]
    ac.check(goal["member"] in source["members"] and source["lit"] < 3
             and phase in _ACTIVE + _TERMINAL and ac.integer(goal["attempts"], 0, _MAX_ATTEMPTS)
             and _time(goal["created"]) and _time(goal["at"]) and _time(goal["expires"])
             and goal["created"] <= goal["at"] < goal["expires"] <= goal["created"] + _LIFETIME)
    if due is not None:
        earliest = _follow_up(goal)
        ac.check(phase == "personal" and _time(due) and earliest is not None
                 and earliest <= due < goal["expires"])
    invite, pledge, room = goal["invite"], goal["pledge"], goal["room"]
    ac.check((invite is None or _ticket(invite))
             and (pledge is None or invite is not None and _ticket(pledge))
             and (room is None or pledge is not None and ac.integer(room, source["room"] + 1)))
    if phase not in ("abandoned", "expired"):
        ac.check((invite is not None) == (phase != "personal")
                 and (pledge is not None) == (phase not in ("personal", "invited"))
                 and (room is not None) == (phase in ("bound", "fulfilled", "missed")))
    ac.check(goal["reason"] in _STOP if phase == "abandoned" else goal["reason"] is None)
    seen = goal["seen"]
    # One receipt per attempt, invitation, opening, binding and explicit close.
    # An owner can open directly without a preceding member invitation.
    count = goal["attempts"] + sum(v is not None for v in (invite, pledge, room))
    if phase in ("fulfilled", "missed", "abandoned"):
        count += 1
    ac.check(type(seen) is dict and (len(seen) == count or pledge is not None and len(seen) == count - 1)
             and all(ac.text(k, 192) and type(v) is str and re.fullmatch("[0-9a-f]{64}", v)
                     for k, v in seen.items()))
    return identity


def signal(goal, *, now):
    """Call only after reauthorizing this exact source for the full audience."""
    ac.check(_time(now))
    _check_goal(goal)
    if (goal["phase"] == "personal" and goal["attempts"] < _MAX_ATTEMPTS
            and goal["next_at"] is not None and goal["next_at"] <= now < goal["expires"]):
        return "all_lit"
    return None


def _check_event(event):
    ac.check(ac.fields(event, _EVENT) and ac.text(event["key"], 192) and _time(event["at"]))
    kind = event["kind"]
    ac.check(kind in _STOP + ("attempt", "invited", "open", "bound", "settle"))
    for name, required, valid in (
        ("invite", kind in ("invited", "open", "bound", "settle"), _ticket),
        ("pledge", kind in ("open", "bound", "settle"), _ticket),
        ("room", kind in ("bound", "settle"), ac.integer),
    ):
        ac.check(valid(event[name]) if required else event[name] is None)
    result = event["result"]
    if kind != "settle":
        ac.check(result is None)
        return
    ac.check(ac.fields(result, _RESULT) and ac.unique(result["members"], ac.member, 0, 6)
             and ac.integer(result["guests"], 0) and type(result["host"]) is bool
             and type(result["normal"]) is bool and type(result["authorized"]) is bool
             and type(result["ledger"]) is list and all(type(v) is bool for v in result["ledger"]))


def _settlement(goal, event):
    source, result = goal["origin"], event["result"]
    if (goal["room"] != event["room"] or not result["authorized"] or result["guests"]
            or result["host"] != source["host"] or set(result["members"]) != set(source["members"])):
        return None
    if not result["normal"]:
        return "abandoned"
    if len(result["ledger"]) != 3:
        return None
    return "fulfilled" if all(result["ledger"]) else "missed"


def _formal_phase(goal, event):
    """Only an attested open can start following a real pledge."""
    invite, pledge = goal["invite"], goal["pledge"]
    if invite and (event["invite"]["id"] != invite["id"] or event["invite"]["rev"] < invite["rev"]):
        return None
    phase, kind = goal["phase"], event["kind"]
    if kind == "open" and phase in ("personal", "invited"):
        return "open"
    if (not pledge or event["pledge"]["id"] != pledge["id"]
            or event["pledge"]["rev"] <= pledge["rev"]):
        return None
    if kind == "bound" and phase == "open" and event["room"] > goal["origin"]["room"]:
        return "bound"
    if kind == "settle" and phase == "bound":
        return _settlement(goal, event)
    return None


def _expire(goal, now):
    if goal["phase"] in _ACTIVE and now >= goal["expires"]:
        goal.update(phase="expired", next_at=None)


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def advance(goal, event, *, now):
    """Fold one verified receipt. Never consult a clock, issue a request or modify the inputs."""
    ac.check(_time(now))
    _check_goal(goal)
    _check_event(event)
    updated = deepcopy(goal)
    _expire(updated, now)
    key, kind, at = event["key"], event["kind"], event["at"]
    signature = _digest(event)
    if key in goal["seen"]:
        ac.check(signature == goal["seen"][key], "duplicate")
        return updated
    if updated["phase"] in _TERMINAL or not goal["at"] <= at <= now:
        return updated

    if kind in _STOP:
        updated.update(phase="abandoned", reason=kind, next_at=None)
    elif kind == "attempt":
        if goal["phase"] != "personal" or goal["attempts"] == _MAX_ATTEMPTS:
            return updated
        updated.update(attempts=goal["attempts"] + 1, at=at)
        # A late receipt cannot shorten a longer, already applied refusal.
        if goal["next_at"] is not None:
            updated["next_at"] = _follow_up(updated, goal["next_at"])
    elif kind == "invited":
        if goal["phase"] != "personal":
            return updated
        updated.update(phase="invited", invite=event["invite"].copy(), next_at=None)
    else:
        phase = _formal_phase(goal, event)
        if phase is None:
            return updated
        updated.update(phase=phase, invite=event["invite"].copy(), pledge=event["pledge"].copy(),
                       room=event["room"], next_at=None, reason="cancel" if phase == "abandoned" else None)
    updated["at"] = at
    updated["seen"][key] = signature
    return updated


def _progress(goal):
    # A closed or already contacted room must win over a replay of a new intention.
    ref = goal["origin"]["ref"]
    return ((_TERMINAL + _ACTIVE).index(goal["phase"]), -goal["attempts"], goal["created"],
            ref["memory_id"], ref["rev"], _digest(goal))


def _retention(goal):
    # Across rooms keep commitments first, then unexhausted, less frequent requests.
    origin = goal["origin"]
    return (_ACTIVE.index(goal["phase"]), goal["next_at"] is None, goal["attempts"],
            -_priority(goal["member"], origin), goal["created"], origin["room"])


def rebuild(goals, origins, *, now, limit=3):
    """Revalidate one owner's snapshots. Never turn a timer or an old origin into a new goal."""
    ac.check(type(goals) is list and type(origins) is list and _time(now) and ac.integer(limit, 0, 3))
    allowed = {_origin(source) for source in origins}
    rooms = {}
    for goal in goals:
        identity = _check_goal(goal)
        ac.check(goal["member"] == goals[0]["member"], "forbidden")
        if identity not in allowed:
            continue
        item = deepcopy(goal)
        _expire(item, now)
        room = item["origin"]["room"]
        if room not in rooms or _progress(item) < _progress(rooms[room]):
            rooms[room] = item

    closed = [item for item in rooms.values() if item["phase"] in _TERMINAL]
    active = [item for item in rooms.values() if item["phase"] in _ACTIVE]
    cooldown = max((item["at"] + ac.DAY for item in closed if item["reason"] == "declined"), default=0)
    for item in active:
        if item["phase"] == "personal":
            item["next_at"] = _follow_up(item, cooldown)
    return sorted(active, key=_retention)[:limit] + sorted(closed, key=lambda g: g["origin"]["room"])


def _source_keys(intent):
    yield "request", intent["request_id"]
    source = intent["source"]
    kind = source["kind"]
    if kind == "host_chat":
        yield kind, source["channel"], source["thread"], source["message"]
    elif kind == "agent_goal":
        yield kind, source["goal"]
    elif kind == "ap1":
        yield kind, source["room"]


def _scope_digest(intent):
    # Pin the authorized source and limits without retaining text or a member list.
    return _digest({k: v for k, v in intent.items() if k != "summary"})


def _snapshot_digest(state):
    return _digest({k: v for k, v in state.items() if k not in ("intent", "detail")})


def _check_scope(previous, intent, *, newer):
    if previous == _scope_digest(intent):
        return
    # D may revoke one-shot auto opening, never grant it or change another term.
    ac.check(newer and intent["policy"] == "confirm"
             and previous == _scope_digest(dict(intent, policy="auto")), "conflict")


def _latest_states(states):
    """Check every revision before projecting by owner, including superseded copies."""
    ac.check(type(states) is list)
    latest, versions, sources = {}, {}, {}
    for state in states:
        ac.check(ac.fields(state, ("intent", "rev", "roster_rev", "phase", "game", "roster",
                                   "accepted", "declined", "attempts", "room_id"), ("detail",)))
        intent = ac.validate_intent(state["intent"])
        ac.check(ac.integer(state["rev"]) and ac.integer(state["roster_rev"])
                 and state["phase"] in ac.PHASES and state["game"] in intent["games"]
                 and ac.integer(state["attempts"], 0, intent["call_limit"])
                 and all(ac.unique(state[k], ac.member, 0, 16) for k in ("roster", "accepted", "declined"))
                 and (ac.integer(state["room_id"]) if state["phase"] == "opened" else state["room_id"] is None))
        version = intent["id"], state["rev"]
        ac.check(versions.setdefault(version, state) == state, "conflict")
        for source_key in _source_keys(intent):
            ac.check(sources.setdefault(source_key, intent["id"]) == intent["id"], "duplicate")
    for (key, _), state in sorted(versions.items()):
        if key in latest:
            prior = latest[key]
            ac.check(prior["phase"] in _GATHERING_LIVE and prior["attempts"] <= state["attempts"]
                     and prior["roster_rev"] <= state["roster_rev"], "conflict")
            _check_scope(_scope_digest(prior["intent"]), state["intent"], newer=True)
        latest[key] = state
    return latest


def _full_roster(state):
    intent, roster = state["intent"], state["roster"]
    return (intent["organizer"] in roster and set(roster) <= set(intent["pool"])
            and len(roster) + int(intent["host"]) == intent["size"])


def _propose_wish(member, key, values, *, now, expires, allowed, remaining):
    """Evaluate one new, authorized personal opportunity before F assigns any IDs."""
    ac.check(ac.member(member) and ac.text(key, 192) and _time(now) and _time(expires)
             and expires <= now + ac.DAY and type(allowed) is bool and ac.integer(remaining, 0, 3))
    ac.check(ac.fields(values, ac.BASELINE) and all(
        ac.integer(value, -100 if name == "mood" else 0, 100) for name, value in values.items()))
    if not allowed or not remaining or expires - now < ac.TICK:
        return None
    # Use the same rest threshold as rank. A request alone cannot supply interest.
    if values["energy"] < 15 or values["social_need"] + values["curiosity"] < 100:
        return None
    return {"member": member, "key": key, "created": now, "expires": expires,
            "phase": "personal", "goal": None, "intent": None, "scope": None, "snapshot": None, "attempts": 0}


def _check_wish(wish):
    ac.check(ac.fields(wish, ("member", "key", "created", "expires", "phase", "goal", "intent",
                              "scope", "snapshot", "attempts"))
             and ac.member(wish["member"]) and ac.text(wish["key"], 192)
             and ac.integer(wish["attempts"], 0, 20)
             and _time(wish["created"]) and _time(wish["expires"])
             and wish["created"] < wish["expires"] <= wish["created"] + ac.DAY)
    phase, goal, intent = wish["phase"], wish["goal"], wish["intent"]
    ac.check(phase in ("personal", "abandoned") + ac.PHASES and (goal is None or _ticket(goal)))
    if intent is None:
        ac.check(phase in ("personal", "abandoned", "expired") and wish["scope"] is wish["snapshot"] is None
                 and (phase != "personal" or not wish["attempts"]))
    else:
        ac.check(goal is not None and _ticket(intent) and phase in ac.PHASES
                 and all(type(wish[k]) is str and re.fullmatch("[0-9a-f]{64}", wish[k])
                         for k in ("scope", "snapshot")))


def _match_wish(member, source, latest, player):
    """Only F can attest that one exact player proposal serves this same personal goal."""
    match = None
    if player is not None:
        ac.check(_ticket(player))
        match = latest.get(player["id"])
        ac.check(match is not None and match["rev"] == player["rev"], "stale")
        target = match["intent"]
        ac.check(target["organizer"] == member and (target["source"] == source
                 or target["source"]["kind"] in ("host_chat", "host_lobby")), "forbidden")
    for state in latest.values():
        intent = state["intent"]
        if intent["source"]["goal"] == source["goal"]:
            ac.check(intent["organizer"] == member, "forbidden")
            ac.check(intent["source"] == source, "stale")
            ac.check(match is None or match["intent"]["id"] == intent["id"], "duplicate")
            match = state
    return match


def _close_wish(wish, phase):
    return dict(wish, phase=phase, goal=None, intent=None, scope=None, snapshot=None)


def _follow_wish(wish, source, states, *, now, player=None, abandon=False):
    """Project one wish onto a verified D state. Never submit, vote or infer a game result."""
    _check_wish(wish)
    ac.check(_time(now) and type(abandon) is bool)
    if wish["phase"] not in ("personal",) + _GATHERING_LIVE:
        return deepcopy(wish)
    if now >= wish["expires"]:
        return _close_wish(wish, "expired")
    if abandon or source is None:
        return _close_wish(wish, "abandoned")
    ac.check(now >= wish["created"], "stale")
    ac.check(ac.valid_source(source))
    ac.check(source["kind"] == "agent_goal" and source["room"] is None, "forbidden")
    goal = {"id": source["goal"], "rev": source["rev"]}
    ac.check(wish["goal"] is None or wish["goal"] == goal, "stale")

    state = _match_wish(wish["member"], source, _latest_states(states), player)
    prior = wish["intent"]
    if state is None:
        if prior is None:
            return dict(wish, goal=goal)
        # A missing or withdrawn link must never become a new autonomous submission.
        return _close_wish(wish, "abandoned")
    intent = state["intent"]
    ac.check(intent["created"] <= now and intent["expires"] > wish["created"], "stale")
    snapshot = _snapshot_digest(state)
    if prior is not None:
        ac.check(prior["id"] == intent["id"] and prior["rev"] <= state["rev"]
                 and wish["attempts"] <= state["attempts"], "conflict")
        ac.check(prior["rev"] != state["rev"] or wish["snapshot"] == snapshot, "conflict")
        _check_scope(wish["scope"], intent, newer=prior["rev"] < state["rev"])
    if now >= intent["expires"]:
        return _close_wish(wish, "expired")
    if state["phase"] in _GATHERING_LIVE and not _full_roster(state):
        return _close_wish(wish, "abandoned")
    return dict(wish, phase=state["phase"], expires=min(wish["expires"], intent["expires"]),
                goal=goal, intent={"id": intent["id"], "rev": state["rev"]}, attempts=state["attempts"],
                scope=_scope_digest(intent), snapshot=snapshot)


def _recent_contacts(member, contacts, *, now):
    """C.recent for the actual organizer or invitee, never inferred from a roster."""
    ac.check(ac.member(member) and type(contacts) is list and _time(now))
    attempts = {}
    for contact in contacts:
        ac.check(ac.fields(contact, ("key", "actor", "intent", "at", "expires"))
                 and ac.text(contact["key"], 192) and ac.member(contact["actor"])
                 and ac.integer(contact["intent"]) and _time(contact["at"]) and _time(contact["expires"])
                 and contact["at"] < contact["expires"] <= contact["at"] + _LIFETIME)
        ac.check(attempts.setdefault(contact["key"], contact) == contact, "duplicate")
    return min(20, sum(c["actor"] == member and c["at"] <= now < c["expires"]
                       for c in attempts.values()))


def _organizer_refs(member, states, *, now, recent=0, wish=None):
    """First questions only. D owns consent, substitutions and re-consent."""
    ac.check(ac.member(member) and _time(now) and ac.integer(recent, 0, 20))
    if wish is not None:
        _check_wish(wish)
        if (wish["member"] != member or wish["phase"] != "organizing"
                or not wish["created"] <= now < wish["expires"]):
            return []
    refs = []
    for key, state in _latest_states(states).items():
        intent = state["intent"]
        pointer = {"id": key, "rev": state["rev"]}
        if wish is not None and (wish["intent"] != pointer or wish["scope"] != _scope_digest(intent)
                                 or wish["snapshot"] != _snapshot_digest(state)):
            continue
        if recent and intent["source"]["kind"] == "agent_goal":
            continue
        if (intent["organizer"] == member and intent["created"] <= now < intent["expires"]
                and state["phase"] == "organizing" and _full_roster(state)
                and not state["attempts"] and not state["accepted"] and not state["declined"]
                and state["room_id"] is None):
            refs.append(pointer)
    return refs
