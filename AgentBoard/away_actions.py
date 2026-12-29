"""AP1 action boundaries. Only the host can attest a plan or a committed receipt."""
from copy import deepcopy

from away_contract import (DAY, EMOJIS, GAMES, MAX_TIME, check, fields, integer, member,
                           reference, text, unique)


def _options(data):
    check(unique(data["emojis"], lambda e: e in EMOJIS, high=len(EMOJIS)))
    check(unique(data["games"], lambda g: g in GAMES, high=len(GAMES)))
    offer = data["offer"]
    if offer is not None:
        check(not data["games"] and fields(offer, ("id", "rev", "game_type", "member"))
              and integer(offer["id"]) and integer(offer["rev"])
              and offer["game_type"] in GAMES and member(offer["member"]))


def _permit(slot, data):
    actions = [slot]
    if data["games"]:
        actions.append("invite")
    elif data["offer"] is not None:
        actions.append("decline")
    return dict(actions=actions, games=data["games"].copy(), emojis=data["emojis"].copy(),
                offer=deepcopy(data["offer"]))


def capabilities(context):
    """The issuer folds visibility, live references, quotas, mute and cooldown into allowed/games."""
    check(fields(context, ("actor", "slot", "audience", "fact", "parent", "emojis", "games",
                           "offer", "allowed")))
    actor, slot, audience = context["actor"], context["slot"], context["audience"]
    check(member(actor) and slot in ("post", "reply") and type(context["allowed"]) is bool
          and unique(audience, member, 1, 12))
    fact, parent = context["fact"], context["parent"]
    check(fields(fact, ("room", "round", "game_type", "body")) and integer(fact["room"])
          and integer(fact["round"]) and fact["game_type"] in GAMES and text(fact["body"], 2000))
    if slot == "post":
        check(parent is None)
    else:
        check(fields(parent, ("author", "body")) and text(parent["body"], 240)
              and (parent["author"] == "我" or member(parent["author"])))
    _options(context)
    if (not context["allowed"] or actor not in audience
            or parent and (parent["author"] == actor or parent["author"] not in [*audience, "我"])
            or context["offer"] and context["offer"]["member"] != actor):
        return dict(actions=[], games=[], emojis=[], offer=None)
    return _permit(slot, context)


def compile_share(arguments, permit):
    """Validate the whole response before returning anything to AP1's _proposal/_finish."""
    check(fields(permit, ("actions", "emojis", "games", "offer")))
    _options(permit)
    actions = permit["actions"]
    check(type(actions) is list)
    if actions:
        check(actions[0] in ("post", "reply") and _permit(actions[0], permit) == permit)
    else:
        check(not permit["games"] and not permit["emojis"] and permit["offer"] is None)
    check(fields(arguments, (), ("body", "emoji", "invite", "invite_game", "decline")))
    check(actions or not arguments, "forbidden")
    result = arguments.copy()
    if "body" in result:
        body = result["body"]
        check(type(body) is str and len(body) <= 240 and "\0" not in body)
        result["body"] = body.strip()
        check(not result["body"] or text(result["body"], 240))
    if "emoji" in result:
        check(result.get("body") and result["emoji"] in permit["emojis"])
    invite, decline = result.get("invite", False), result.get("decline", False)
    check(type(invite) is bool and type(decline) is bool and not (invite and decline))
    # The advertised tool omits these keys entirely when the actor lacks the action.
    check("invite" not in result or "invite" in actions, "forbidden")
    check("decline" not in result or "decline" in actions, "forbidden")
    if "invite_game" in result:
        check(invite and result["invite_game"] in permit["games"], "forbidden")
    return result


_OUTCOMES = {
    "done": ("post", "reply", "invited", "declined"),
    "silent": ("silent", "declined"),
    "failed": ("failed",),
    "uncertain": ("uncertain",),
    "discarded": ("cancelled",),
}


def feedback(receipt):
    """Project committed AP1 effects, never the attempt count or a model claim."""
    check(fields(receipt, ("key", "kind", "at", "expires", "ref", "room", "intent", "audience",
                           "actor", "invited", "state")))
    kind, state, invited = receipt["kind"], receipt["state"], receipt["invited"]
    check(type(state) is str and state in _OUTCOMES and kind in _OUTCOMES[state])
    check(type(invited) is bool and (not invited or kind in ("post", "reply", "invited"))
          and (kind != "invited" or invited))
    at = receipt["at"]
    check(text(receipt["key"], 192) and integer(at, 0, MAX_TIME)
          and integer(receipt["expires"], at + 1, min(at + 7 * DAY, MAX_TIME))
          and reference(receipt["ref"]) and integer(receipt["room"]) and receipt["intent"] is None
          and unique(receipt["audience"], member, 1, 12) and receipt["actor"] in receipt["audience"])
    if state != "done" and kind != "declined":
        return []
    event = {k: deepcopy(v) for k, v in receipt.items() if k not in ("state", "invited")}
    if invited and kind != "invited":
        key = event["key"] + ":invite"
        check(text(key, 192))
        return [event, dict(deepcopy(event), key=key, kind="invited")]
    return [event]
