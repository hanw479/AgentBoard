"""A voluntary game wish on a new, owner-started group opening. No history mining."""
import sqlite3
from time import monotonic

import ap_actions
import ap_host
import ap_jobs
import away_contract as wire
import away_dispatch as dispatch
import away_evidence as evidence
import away_intents as intents
import away_store as store
import room_turns
from ab6_store import digest
from game_registry import game_spec


def _option(ctx, topic):
    from discussion import AUTO_TOPIC
    if (topic["generation"] != 1 or topic["count"] or topic["title"] != AUTO_TOPIC
            or topic["interview"] or topic["reason"] or topic["mode"] != "round"
            or topic["status"] != "active" or topic["speaker"] != topic["members"][0]):
        return None
    c, member, pool = ctx.c, topic["speaker"], topic["members"]
    cfg = store.config(c)
    settings = cfg["settings"]
    if (cfg["mode"] != "active" or not settings["allow_goals"] or not settings["goal_limit"]
            or ctx.now < cfg["watermark"] or ctx.ws.afterparty._stopped
            or not all(intents.available(ctx, m) for m in pool)):
        return None
    choices = {g: game_spec(g).name for g in wire.GAMES if len(pool) in game_spec(g).sizes}
    current, busy = intents.lobby(c)
    clock = dispatch._clock(ctx, cfg)
    if (not choices or busy or clock["quiet_until"] is not None
            or ap_actions._cooling(c, ctx, member, 0)
            or evidence.goal_count(ctx, member) >= settings["goal_limit"]
            or not all(dispatch._limits(ctx, cfg, member))
            or store.totals(c, clock["day"])[0] >= min(ap_jobs.config(c)["day_limit"], settings["day_limit"])):
        return None
    # The snapshot stays in this one in-memory speech. No decision, permission
    # or appointment is derived from the public text itself.
    return dict(games=choices, rev=cfg["rev"], topic=topic["id"], actor=member, pool=tuple(pool),
                current=current, roles=ctx.scope_revision(pool))


def prepare(host, c, turn):
    if not host.ready:
        return
    ctx = ap_host.Context(c, host.ws.config(), ws=host.ws)
    option = _option(ctx, turn)
    if option:
        # Keep a scheduled memory review due on the next ordinary speech.
        if turn["review"]:
            turn["turns"] -= 1
        turn.update(away_option=option, away_started=ctx.now, review=False,
                    away_deadline=monotonic()+ap_jobs.TIMEOUT)


def current(host, c, topic, turn):
    ctx = ap_host.Context(c, host.ws.config(), ws=host.ws)
    return (host.ready and monotonic() < turn["away_deadline"]
            and 0 <= ctx.now-turn["away_started"] < ap_jobs.TIMEOUT
            and _option(ctx, topic) == turn["away_option"])


def commit(host, c, topic, turn, line):
    """Called after the nonempty line insert, before the group transaction commits."""
    game = turn["game_goal"]
    if game not in turn["away_option"]["games"] or not current(host, c, topic, turn):
        return False
    ctx = ap_host.Context(c, host.ws.config(), ws=host.ws)
    try:
        with ap_jobs.atomic(c):
            source = wire.source("agent_goal", goal=line)
            member, pool, goals = topic["speaker"], topic["members"], host.ports.goals
            remaining = store.config(c)["settings"]["goal_limit"] - evidence.goal_count(ctx, member)
            values, _ = evidence.values(ctx, member, pool)
            wish = goals._propose_wish(member, f"opening:{line}", values, now=ctx.now,
                                       expires=ctx.now+3600, allowed=True, remaining=remaining)
            if not wish:
                return False
            # The verified first line and the one D row are the durable link.
            # Never reconstruct an opportunity by guessing from text or names.
            ident = host._autonomous(ctx, source, member, pool, game)
            _, state = store.get(c, ident)
            linked = goals._follow_wish(wish, source, [state], now=ctx.now)
            refs = goals._organizer_refs(member, [state], now=ctx.now, wish=linked)
            wire.check(refs == [dict(id=ident, rev=state["rev"])], "stale")
    except (wire.Fault, sqlite3.IntegrityError):
        # Only a locally rolled-back admission can leave the speech intact.
        if not c.in_transaction:
            raise
        return False
    return True


def request_key(c, source, member, pool, games):
    """Pin the sole declared game and speech version without keeping a second transcript."""
    from discussion import AUTO_TOPIC
    row = c.execute("""SELECT l.topic,l.body FROM discussion_lines l JOIN discussions d ON l.topic=d.id
        WHERE l.id=? AND l.author=? AND d.title=? AND d.interview=0
        AND l.id=(SELECT min(x.id) FROM discussion_lines x WHERE x.topic=l.topic)""",
        (source["goal"], member, AUTO_TOPIC)).fetchone()
    wire.check(row and source["rev"] == 1 and len(games) == 1 and wire.text(row["body"], 800), "stale")
    roster, mode = room_turns.checked_roster(c, row["topic"])
    wire.check(mode == "round" and roster == pool and roster[0] == member, "stale")
    return "opening-"+digest([source, row["topic"], row["body"], member, pool, games])


def verify(c, intent):
    expected = request_key(c, intent["source"], intent["organizer"], intent["pool"], intent["games"])
    wire.check(expected == intent["request_id"] and intent["size"] == len(intent["pool"]), "stale")
