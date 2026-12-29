"""Pure transitions for one host-attested intent. No permissions come from dialogue."""
from copy import deepcopy

from away_contract import (MAX_ID, MAX_TIME, PHASES, check, fields, integer, member,
                           unique, validate_intent)

_POLLING = ("organizing", "inviting")
_LIVE = (*_POLLING, "ready")
_STATE = ("intent", "rev", "roster_rev", "phase", "game", "roster", "accepted", "declined",
          "attempts", "room_id")


def _initial_roster(intent):
    organizer = intent["organizer"]
    others = [m for m in intent["pool"] if m != organizer]
    return [organizer, *others[:intent["size"] - int(intent["host"]) - 1]]


def _intent(intent, now):
    validate_intent(intent)
    check(integer(now, 0, MAX_TIME))
    check(now >= intent["created"], "stale")


def submit_intent(intent, *, now):
    _intent(intent, now)
    check(now < intent["expires"], "timeout")
    return dict(intent=deepcopy(intent), rev=1, roster_rev=1, phase="organizing",
                game=intent["games"][0], roster=_initial_roster(intent), accepted=[], declined=[],
                attempts=0, room_id=None)


def _ballot(state, reset_at):
    """A changed roster no longer follows directly from the original intent."""
    return dict(intent=state["intent"]["id"], roster_rev=state["roster_rev"],
                game=state["game"], host=state["intent"]["host"],
                roster=state["roster"].copy(), declined=state["declined"].copy(),
                reset_at=reset_at, votes=[])


def _check_ballot(state):
    # A prefix from an earlier roster can still match by name and length. Bind each new
    # acceptance to its attempt on this ballot, including a game chosen by the organizer.
    ballot = state.get("detail")
    # The organizer may choose a new game and accept it in the same response.
    earliest = max(len(state["declined"]), state["roster_rev"] - 2)
    check(type(ballot) is dict and integer(ballot.get("reset_at"), earliest, state["attempts"]))
    expected = _ballot(state, ballot["reset_at"])
    check(fields(ballot, expected) and integer(ballot["intent"]) and integer(ballot["roster_rev"])
          and type(ballot["host"]) is bool)
    votes = ballot["votes"]
    check(type(votes) is list and len(votes) == len(state["accepted"]))
    previous = ballot["reset_at"]
    for attempt in votes:
        check(integer(attempt, previous + 1, state["attempts"]))
        previous = attempt
    check(ballot == dict(expected, votes=votes), "stale")


def _validate(state, now):
    """Recheck structural invariants on restored snapshots. F binds them to the persisted ID."""
    check(fields(state, _STATE, ("detail",)))
    intent, phase, attempts = state["intent"], state["phase"], state["attempts"]
    _intent(intent, now)
    check(phase in PHASES and state["game"] in intent["games"])
    check(integer(attempts, 0, intent["call_limit"]) and integer(state["rev"], attempts + 1)
          and integer(state["roster_rev"], 1, attempts + 1))
    check(integer(state["room_id"]) if phase == "opened" else state["room_id"] is None)
    roster, accepted, declined = state["roster"], state["accepted"], state["declined"]
    check(all(unique(group, member, high=16) for group in (roster, accepted, declined)))
    check(set(roster + declined) <= set(intent["pool"]) and not set(roster).intersection(declined))
    # Invitations are serialized. Every valid vote list is a prefix in current seat order.
    check(accepted == roster[:len(accepted)] and len(accepted) + len(declined) <= attempts)
    original = _initial_roster(intent)
    if phase == "declined":
        check(len(roster) == len(original) - 1 and declined and not accepted)
    else:
        check(len(roster) == len(original) and roster[0] == intent["organizer"])
        check(all(before == after or before in declined for before, after in zip(original, roster)))
    if state["roster_rev"] == 1:
        check(not declined and state["game"] == intent["games"][0] and "detail" not in state)
    else:
        _check_ballot(state)
    if phase in _POLLING:
        check(len(accepted) < len(roster) and attempts < intent["call_limit"]
              and (phase == "organizing") == (not accepted))
    if phase in ("ready", "opened"):
        check(accepted == roster)


def _spares(state):
    excluded = set(state["roster"] + state["declined"])
    return [m for m in state["intent"]["pool"] if m not in excluded]


def next_turn(state, *, now):
    _validate(state, now)
    intent = state["intent"]
    if state["phase"] not in _POLLING or now >= intent["expires"]:
        return None
    seat = len(state["accepted"])
    actions = ["accept", "decline"]
    if len(intent["games"]) > 1 or (seat and _spares(state)):
        actions.append("suggest")
    actions.extend(("ask", "pass"))
    permit = dict(actions=actions, games=intent["games"].copy(), emojis=[], offer=None)
    return dict(actor=state["roster"][seat], stage="invitee" if seat else "organize",
                rev=state["rev"], roster_rev=state["roster_rev"], permit=permit)


def _answer(state, turn, arguments):
    check(fields(arguments, (), ("decision", "game", "suggest")))
    decision = arguments.get("decision", "pass")
    check(not arguments or "decision" in arguments)
    check(decision in turn["permit"]["actions"])
    game = arguments.get("game", state["game"])
    if "game" in arguments:
        check(decision in ("accept", "suggest") and game in turn["permit"]["games"])
        if decision == "accept":
            check(turn["stage"] == "organize" or game == state["game"], "forbidden")
        else:
            check(game != state["game"])
    substitute = None
    if "suggest" in arguments:
        pool = state["intent"]["pool"]
        index = arguments["suggest"]
        check(decision in ("suggest", "decline") and integer(index, 1, len(pool)))
        substitute = pool[index - 1]
        check(substitute in _spares(state), "forbidden")
    if decision == "suggest":
        check(game != state["game"] or substitute is not None)
    return decision, game, substitute


def respond(state, turn, arguments, *, now):
    current = next_turn(state, now=now)
    check(now < state["intent"]["expires"], "timeout")
    check(fields(turn, ("actor", "stage", "rev", "roster_rev", "permit"))
          and integer(turn["rev"]) and integer(turn["roster_rev"]))
    check(current is not None and turn == current, "conflict")
    decision, game, substitute = _answer(state, current, arguments)
    check(state["rev"] < MAX_ID)
    result = deepcopy(state)
    result["attempts"] += 1
    result["rev"] += 1
    if decision == "pass":
        # A missing answer cannot become a yes, a recorded refusal or an automatic reprompt.
        result["phase"] = "exhausted"
        return result

    leaving = decision == "decline" or substitute is not None
    revised = leaving or game != state["game"]
    if revised:
        result.update(game=game, roster_rev=state["roster_rev"] + 1, accepted=[])
    if leaving:
        result["declined"].append(current["actor"])
        spares = _spares(state)
        seat = len(state["accepted"])
        if seat == 0 or not spares:
            result["roster"].pop(seat)
            result["phase"] = "declined"
        else:
            result["roster"][seat] = substitute or spares[0]
    if revised:
        reset_at = state["attempts"] if decision == "accept" else result["attempts"]
        result["detail"] = _ballot(result, reset_at)
    if result["phase"] == "declined":
        return result
    if decision == "accept":
        result["accepted"].append(current["actor"])
        if "detail" in result:
            result["detail"]["votes"].append(result["attempts"])

    if result["accepted"] == result["roster"]:
        result["phase"] = "ready"
    elif result["attempts"] >= result["intent"]["call_limit"]:
        result["phase"] = "exhausted"
    else:
        # An ask leaves this seat pending. The host owns clarification and pausing.
        result["phase"] = "inviting" if result["accepted"] else "organizing"
    return result


def advance(state, action, *, now, expected_rev, room_id=None):
    """'opened' records F's successful insertion inside its transaction. It never grants one."""
    _validate(state, now)
    check(action in ("cancel", "expire", "revoke", "opened") and integer(expected_rev))
    check(integer(room_id) if action == "opened" else room_id is None)
    check(state["rev"] == expected_rev, "conflict")
    check(state["phase"] in _LIVE, "stale")
    check(expected_rev < MAX_ID)
    expired = now >= state["intent"]["expires"]
    if action == "expire":
        check(expired, "not_ready")
    else:
        check(not expired, "timeout")
    result = deepcopy(state)
    result["rev"] += 1
    if action == "opened":
        check(state["phase"] == "ready", "not_ready")
        result.update(phase="opened", room_id=room_id)
    elif action == "revoke":
        check(state["intent"]["policy"] == "auto", "forbidden")
        result["intent"]["policy"] = "confirm"
    else:
        result["phase"] = "expired" if action == "expire" else "cancelled"
    return result
