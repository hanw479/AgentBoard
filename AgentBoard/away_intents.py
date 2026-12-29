"""Trusted origin, consent and table admission. Browsers never submit a member vote."""
from copy import deepcopy

import ap_actions
import ap_feed
import ap_jobs
import away_contract as wire
import away_store as store
import room_presence
import room_turns
from ab6_store import digest
from away_contract import check, fields, integer
from db_writes import require_one
from game_catalog import eligible
from game_registry import game_spec

REASONS = {
    "": "", "restart": "服务已重启，等待房主继续。", "pause": "已暂停，等待恢复。",
    "quiet": "已进入静默时段，改为等待房主确认。",
    "ask": "需要澄清，已暂停询问。", "silent": "没有收到明确答复。",
    "budget": "已达到调用上限。", "busy": "当前牌桌忙，请空闲后手动确认。",
    "conflict": "当前桌号已变化，请核对后确认。", "cost": "游戏调用上限偏低，请核对后手动确认。",
    "stale": "来源、角色或授权已变化。", "uncertain": "未能确认上次请求，不会重发。",
    "timeout": "本次组局已到期。", "cancelled": "本次组局已取消。",
    "empty": "暂时没有合适的回应。", "unavailable": "暂时无法自动开桌，请核对后确认。",
}


def chat_source(c, source):
    """The committed user line is the only copy of the request, and never a shareable fact."""
    thread, line = source["thread"], source["message"]
    if source["channel"] == "private":
        row = c.execute("""SELECT t.agent,m.body,t.attempt FROM private_turns t
            JOIN conversations a ON a.id=t.chat AND a.agent=t.agent
            JOIN messages m ON m.id=t.message AND m.chat=t.chat AND m.role='user'
            WHERE t.chat=? AND t.message=? AND t.status='completed' AND EXISTS (
              SELECT 1 FROM messages r WHERE r.chat=t.chat AND r.reply_to=m.id AND r.role='assistant')""",
            (thread, line)).fetchone()
        check(row and row["attempt"] == source["rev"], "stale")
        return [row["agent"]], row["body"]
    from discussion import AUTO_TOPIC
    row = c.execute("""SELECT l.body,l.present FROM discussion_lines l JOIN discussions d ON d.id=l.topic
        WHERE l.topic=? AND l.id=? AND l.author='我' AND d.interview=0""", (thread, line)).fetchone()
    check(row and row["body"] != AUTO_TOPIC and source["rev"] == 1, "stale")
    members, mode = room_turns.checked_roster(c, thread)
    if mode == "free":
        members = room_presence.witnesses(row["present"], members, "我")
    return members, row["body"]


def source_key(source, request_id):
    kind = source["kind"]
    if kind == "host_chat":
        return digest([kind, source["channel"], source["thread"], source["message"]])
    if kind == "host_lobby":
        return digest([kind, request_id])
    return digest([kind, source["goal"], source["room"], source["ref"]])


def available(ctx, member):
    return eligible(member, ctx.profiles.get(member)) and not store.muted(ctx.c, member)


def lobby(c):
    latest = c.execute("SELECT id,status FROM wolf_rooms ORDER BY id DESC LIMIT 1").fetchone()
    return (latest["id"], latest["status"] != "ended") if latest else (0, False)


def default_rules(ctx, draft):
    defaults = ctx.game_rules(draft["game_type"])["options"]
    return all(k in defaults and type(v) is type(defaults[k][0]) and v == defaults[k][0]
               for k, v in draft["options"].items())


def ticket(ctx, source, organizer, *, consumed=None):
    """Check the accepted ticket for voting or its exact consumption for past feedback."""
    ref = source["ref"]
    row = ctx.c.execute("""SELECT id FROM ap_action_drafts WHERE kind='invite' AND initiator=?
        AND source_room=? AND memory_id=? AND source_rev=? AND head=?""",
        (organizer, source["room"], ref["memory_id"], ref["rev"],
         source["rev"] + int(consumed is not None))).fetchone()
    check(row, "stale")
    draft = ap_actions._get(ctx.c, row["id"])
    if consumed is None:
        check(draft["action"] == "invite.accept" and draft["expires"] > ctx.now, "stale")
    else:
        ident, room = consumed
        check(draft["action"] == "invite.consume" and draft["room_id"] == room and ctx.c.execute(
            "SELECT 1 FROM away_tickets WHERE invite=? AND revision=? AND intent=?",
            (draft["id"], source["rev"], ident)).fetchone(), "stale")
    config = ap_actions._draft(draft)
    check(not config["host"] and not config["guests"] and default_rules(ctx, config), "forbidden")
    return dict(id=row["id"], rev=source["rev"]), config


def autonomous(ctx, source, organizer, pool, games, *, reading=False, consumed=None):
    cfg = store.config(ctx.c)
    check((cfg["mode"] == "active" or reading and cfg["mode"] == "paused")
          and cfg["settings"]["allow_goals"], "forbidden")
    if source["ref"] is not None:
        ap = ap_jobs.config(ctx.c)
        check(ap["enabled"] and (reading or not ap["paused"]) and ap["invites"], "forbidden")
        fact = ap_feed._live(ctx.c, ctx, source["ref"], pool)
        check(fact["room"] == source["room"] and ctx.auto_eligible(fact["room"])
              and set(pool) == set(fact["witnesses"]), "stale")
    if source["kind"] == "ap1":
        _, draft = ticket(ctx, source, organizer, consumed=consumed)
        check(set(pool) == set(draft["members"]) and games == [draft["game_type"]], "forbidden")
    elif source["ref"] is not None:
        from away_evidence import verify_goal
        verify_goal(ctx, source, organizer, pool, games)
    else:
        check(cfg["settings"]["goal_limit"], "forbidden")


def proof(ctx, intent, *, reading=False, opened=None):
    source, organizer = intent["source"], intent["organizer"]
    pool = intent["pool"]
    check(all(available(ctx, m) for m in pool), "forbidden")
    original = None
    if source["kind"] == "host_chat":
        visible, original = chat_source(ctx.c, source)
        check(organizer in visible, "forbidden")
    elif source["kind"] != "host_lobby":
        consumed = (intent["id"], opened) if opened is not None else None
        autonomous(ctx, source, organizer, pool, intent["games"], reading=reading, consumed=consumed)
        if source["ref"] is None:
            from away_group import verify as verify_opening
            verify_opening(ctx.c, intent)
    rules = [(g, game_spec(g).sizes, game_spec(g).rules) for g in intent["games"]]
    return digest([source, original, ctx.scope_revision(pool), rules])


def verify(ctx, row, state):
    intent = state["intent"]
    check(intent["created"] <= ctx.now < intent["expires"], "timeout")
    check(not row["paused"] and row["phase"] in store.LIVE, "cancelled")
    check(proof(ctx, intent) == row["proof"], "stale")
    check(not ap_actions._cooling(ctx.c, ctx, intent["organizer"], intent["source"]["room"] or 0,
                                  except_intent=row["id"]), "cooldown")


def expire(ctx):
    # A paused card has no scheduled wake. It must not count against capacity
    # forever, including immediately after a restart or offline interval.
    for row in ctx.c.execute(f"SELECT * FROM away_intents WHERE {store.ACTIVE} AND expires<=?",
                             (ctx.now,)).fetchall():
        state = store.decoded(row)
        store.interrupt(ctx.c, row["id"])
        store.save(ctx.c, row, advance(ctx, state, "expire"), ctx.now, reason="timeout")


def initial(ctx, intent):
    state = store.state_check(ctx.away.ports.gathering.submit_intent(deepcopy(intent), now=ctx.now))
    roster = [intent["organizer"]] + [m for m in intent["pool"] if m != intent["organizer"]]
    check(state["intent"] == intent and state["phase"] == "organizing" and state["rev"] == 1
          and not state["accepted"] and not state["declined"] and state["attempts"] == 0
          and state["game"] == intent["games"][0] and state["roster_rev"] == 1
          and state["roster"] == roster[:intent["size"]-int(intent["host"])], "storage")
    return state


def submit_intent(c, ctx, command, *, origin=None):
    """Real human and trusted personal opportunities enter through this one transaction."""
    payload = command["payload"]
    check(fields(payload, ("source", "text", "organizer", "pool", "games", "size", "host", "ttl",
                           "call_limit", "game_limit", "policy", "current")))
    src = payload["source"]
    check(wire.valid_source(src))
    kind, request = src["kind"], command["request_id"]
    if origin is None:
        check(kind in ("host_chat", "host_lobby"), "forbidden")
    else:
        check(kind in ("agent_goal", "ap1") and origin == src, "forbidden")
    key = source_key(src, request)
    old = c.execute("SELECT * FROM away_intents WHERE source_key=?", (key,)).fetchone()
    if old:
        previous = store.decoded(old)["intent"]
        check(src == previous["source"], "stale")
        if kind == "host_chat":
            check(previous["organizer"] in chat_source(c, src)[0], "stale")
        return old["id"]
    check(wire.text(payload["text"], 1000) if kind == "host_lobby" else payload["text"] == "")
    check(integer(payload["ttl"], 60, wire.DAY) and integer(payload["current"], 0))
    check(lobby(c)[0] == payload["current"], "conflict")
    pool = payload["pool"]
    check(wire.unique(pool, wire.member, 1, 16))
    organizers = chat_source(c, src)[0] if kind == "host_chat" else pool
    choices = [m for m in pool if m in organizers and available(ctx, m)]
    check(choices, "forbidden")
    organizer = payload["organizer"]
    check(organizer is None or organizer in choices, "forbidden")
    choices = [m for m in choices if not ap_actions._cooling(c, ctx, m, src["room"] or 0)]
    check(choices and (organizer is None or organizer in choices), "cooldown")
    expire(ctx)
    check(c.execute("SELECT count(*) FROM away_intents WHERE "+store.ACTIVE).fetchone()[0] < 32, "limit")
    ident = c.execute("SELECT coalesce(max(id),0)+1 FROM away_intents").fetchone()[0]
    intent = {k: payload[k] for k in ("source", "pool", "games", "size", "host", "call_limit",
                                       "game_limit", "policy", "current")}
    intent.update(id=ident, request_id=request, organizer=organizer, created=ctx.now,
                  expires=ctx.now+payload["ttl"], initiator="我" if origin is None else organizer,
                  summary="一起选个游戏吧" if origin is None else "想约原来的伙伴再玩一局")
    if kind == "agent_goal" and src["ref"] is None:
        intent["summary"] = "想和话题里的伙伴一起玩"
    if organizer is None:
        check(origin is None, "forbidden")
        intent["organizer"] = ctx.away.choose(ctx, choices, key, intent)
    wire.validate_intent(intent)
    check(all(intent["size"] in game_spec(game).sizes for game in intent["games"]))
    stamp = proof(ctx, intent)
    state = initial(ctx, intent)
    store.insert(c, state, key, stamp)
    if kind == "host_lobby":
        # A lobby has no existing transcript. Keep this single original until
        # the invitation closes, never copy it into state, feedback or receipts.
        text = payload["text"]
        require_one(c.execute("INSERT INTO away_lobby VALUES(?,?,?)", (ident, text, digest([ident, text]))))
    if kind == "ap1":
        pointer, _ = ticket(ctx, src, organizer)
        require_one(c.execute("INSERT INTO away_tickets VALUES(?,?,?)", (pointer["id"], pointer["rev"], ident)))
    return ident


def next_turn(ctx, state):
    turn = ctx.away.ports.gathering.next_turn(deepcopy(state), now=ctx.now)
    check(fields(turn, ("actor", "stage", "rev", "roster_rev", "permit"))
          and turn["rev"] == state["rev"] and turn["roster_rev"] == state["roster_rev"]
          and turn["actor"] in state["roster"] and turn["actor"] not in state["accepted"]
          and turn["actor"] not in state["declined"], "stale")
    organizer = turn["actor"] == state["intent"]["organizer"]
    check(turn["stage"] == ("organize" if organizer else "invitee"), "forbidden")
    permit = turn["permit"]
    check(fields(permit, ("actions", "games", "emojis", "offer"))
          and wire.unique(permit["actions"], lambda a: a in ("accept", "decline", "suggest", "ask", "pass"), 3, 5)
          and {"accept", "decline", "pass"} <= set(permit["actions"]) and permit["emojis"] == []
          and permit["offer"] is None and wire.unique(permit["games"], lambda g: g in state["intent"]["games"], 0, 3)
          and (state["attempts"] or organizer), "forbidden")
    return turn


def advance(ctx, state, action, room=None):
    # Revocation is always safe, including during a wall-clock rollback.
    # Never move time forward to grant a vote or a table.
    now = max(ctx.now, state["intent"]["created"]) if action in ("cancel", "revoke") else ctx.now
    result = ctx.away.ports.gathering.advance(deepcopy(state), action, now=now,
                                             expected_rev=state["rev"], room_id=room)
    grant = dict(state["intent"])
    if action == "revoke":
        grant["policy"] = "confirm"
    phase = dict(cancel="cancelled", expire="expired", revoke=state["phase"], opened="opened")[action]
    check(result["intent"] == grant and result["phase"] == phase and result["room_id"] == room
          and result["rev"] == state["rev"]+1 and result["attempts"] == state["attempts"]
          and all(result[k] == state[k] for k in ("game", "roster", "accepted", "roster_rev")
                  if action in ("opened", "revoke")), "storage")
    return result


def respond(ctx, state, turn, arguments):
    result = ctx.away.ports.gathering.respond(deepcopy(state), deepcopy(turn), arguments, now=ctx.now)
    store.state_check(result)
    changed = state["game"] != result["game"] or state["roster"] != result["roster"]
    old = set(state["accepted"])
    accepted = set(result["accepted"])
    check(result["rev"] == state["rev"]+1 and result["intent"] == state["intent"]
          and result["attempts"] == state["attempts"]+1 and result["phase"] != "opened"
          and set(state["declined"]) <= set(result["declined"]), "storage")
    if changed:
        choosing = (turn["stage"] == "organize" and arguments.get("decision") == "accept"
                    and arguments.get("game") == result["game"] and state["roster"] == result["roster"])
        check(result["roster_rev"] > state["roster_rev"]
              and (not accepted or choosing and accepted == {turn["actor"]}), "forbidden")
    else:
        check(accepted <= old | ({turn["actor"]} if arguments.get("decision") == "accept" else set()),
              "forbidden")
    return result


def agreement(state):
    return digest([state["intent"]["id"], state["roster_rev"], state["game"], state["roster"],
                   state["intent"]["host"]])


def verify_votes(state, attempts):
    """Reconcile the current ballot with the ordered receipts for this intent only."""
    key = agreement(state)
    votes = [(n, a["member"]) for n, a in enumerate(attempts, 1)
             if a["state"] == "done" and a["consent"] == key]
    check([member for _, member in votes] == state["accepted"], "not_ready")
    if state["roster_rev"] > 1:
        check("detail" in state and state["detail"]["votes"] == [n for n, _ in votes], "not_ready")


def preflight(ctx, command, *, automatic):
    c, payload = ctx.c, command["payload"]
    check(fields(payload, ("id", "current")) and integer(payload["current"], 0))
    previous = store.replay(c, command)
    row, state = store.get(c, payload["id"])
    if row["room"] is not None:
        if previous is None:
            store.remember(c, command, row["id"])
        return None, row["room"]
    check(previous is None and row["rev"] == command["expected_rev"], "conflict")
    check(state["phase"] == "ready", "not_ready")
    verify(ctx, row, state)
    intent = state["intent"]
    verify_votes(state, c.execute("""SELECT member,state,consent FROM away_attempts
        WHERE intent=? ORDER BY id""", (row["id"],)))
    current, busy = lobby(c)
    check(not busy, "busy")
    check(current == payload["current"] == ctx.ws.games.id, "conflict")
    if automatic:
        # The scheduler hands off its transaction before entering Games.change.
        # Service exit or a quiet boundary can occur in that gap.
        check(not ctx.ws.afterparty._stopped and not ctx.ws.games.stopping, "unavailable")
        check(not ctx.away.quiet(ctx), "forbidden")
        check(not row["revoking"] and ctx.ws.online.phase in ("off", "failed"), "busy")
        check(intent["policy"] == "auto" and not intent["host"] and current == intent["current"],
              "conflict")
        check(intent["game_limit"] >= minimum(state), "limit")
    seats = ([None] if intent["host"] else []) + [dict(agent=m) for m in state["roster"]]
    check(len(seats) == intent["size"] and len(seats) in game_spec(state["game"]).sizes, "stale")
    data = dict(action="new", request_id=f"away:{row['id']}", seats=seats, game_type=state["game"],
                current=current, social=False)
    if intent["source"]["kind"] == "ap1":
        data["invite"], draft = ticket(ctx, intent["source"], intent["organizer"])
        check(c.execute("SELECT 1 FROM away_tickets WHERE intent=? AND invite=? AND revision=?",
                        (row["id"], data["invite"]["id"], data["invite"]["rev"])).fetchone(), "stale")
        data.update(draft["options"])
    return data, None


def minimum(state):
    # A normal Beacon round has a discussion and one contribution per player.
    # Other engines have variable-length play. Every engine also has a hard stop.
    return len(state["roster"]) * (7 if state["game"] == "beacon" else 1)


def opened(ctx, command, room):
    row, state = store.get(ctx.c, command["payload"]["id"])
    check(row["rev"] == command["expected_rev"] and state["phase"] == "ready", "conflict")
    result = advance(ctx, state, "opened", room)
    store.save(ctx.c, row, result, ctx.now)
    store.remember(ctx.c, command, row["id"])


def reserve_game(c, room):
    """Charge before every game attempt including a retry, even if the process dies."""
    row = c.execute("SELECT * FROM away_intents WHERE room=? AND released=0", (room,)).fetchone()
    if row is None:
        return None
    state = store.decoded(row)
    if row["game_calls"] >= state["intent"]["game_limit"]:
        return None
    stamp = store.stamp(state, row["proof"], row["source_key"], row["game_calls"]+1)
    require_one(c.execute("""UPDATE away_intents SET game_calls=game_calls+1,stamp=?
                          WHERE room=? AND released=0 AND game_calls=?""", (stamp, room, row["game_calls"])))
    return row["stamp"], stamp


def release_unsent(c, room, reservation):
    # The inference slot is still held. Never undo a later charge or a release.
    before, reserved = reservation
    require_one(c.execute("""UPDATE away_intents SET game_calls=game_calls-1,stamp=?
                          WHERE room=? AND released=0 AND stamp=? AND game_calls>0""",
                          (before, room, reserved)))


def game_remaining(c, room):
    row = c.execute("SELECT * FROM away_intents WHERE room=? AND released=0", (room,)).fetchone()
    if row is not None:
        return store.decoded(row)["intent"]["game_limit"] - row["game_calls"]


def capped(c, room):
    return game_remaining(c, room) == 0


def resume_game(c, room, authorized, *, slot):
    if not capped(c, room):
        return
    check(authorized is True, "limit")
    with slot():
        row = c.execute("SELECT * FROM away_intents WHERE room=?", (room,)).fetchone()
        stamp = store.stamp(store.decoded(row), row["proof"], row["source_key"], row["game_calls"], 1)
        require_one(c.execute("UPDATE away_intents SET released=1,stamp=? WHERE room=? AND released=0", (stamp, room)))
