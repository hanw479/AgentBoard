"""Reconstruct short-lived, audience-scoped signals from authorized workspace evidence."""
import ab6_games
import ap_actions
import ap_feed
import ap_host
import ap_jobs
import away_contract as wire
import away_store as store
from away_contract import check
from board import encode
from db_writes import require_one


def _event(ctx, event, item=None):
    # Store no text, impressions, usernames or opponent decisions.
    check(store.valid_event(event), "storage")
    ctx.c.execute("""INSERT INTO away_events VALUES(?,?,?,?,?)
        ON CONFLICT(member,event_key) DO NOTHING""",
        (event["actor"], event["key"], event["expires"], encode(event), item))


def invitation_job(c, member, room, ref, invite):
    """At most one AP1 invitation per room. Verify the exact committed proposal."""
    job = c.execute("""SELECT t.id,j.goals,j.expires FROM ap_job_tasks t JOIN away_jobs j ON t.id=j.job
        WHERE t.member=? AND t.room=? AND t.invited=1 AND t.state='done'
          AND t.memory_id=? AND t.source_rev=?""", (member, room, ref["memory_id"], ref["rev"])).fetchone()
    if job and c.execute("""SELECT 1 FROM ap_action_requests WHERE request_key=?
            AND action='invite.propose' AND item_id=?""",
            (ap_actions.request_key(f"ap-s2:{job['id']}"), invite)).fetchone():
        return job


def _receipt_ticket(c, event):
    """Tie each invitation effect to the action this job actually committed."""
    decline = event["kind"] == "declined"
    prefix, action = ("ap-decline", "invite.decline") if decline else ("ap-s2", "invite.propose")
    parts = event["key"].split(":")
    check(len(parts) in (2, 3) and parts[0] == "ap" and parts[1].isascii() and parts[1].isdigit(), "stale")
    key = ap_actions.request_key(f"{prefix}:{parts[1]}")
    ref = event["ref"]
    row = c.execute("""SELECT r.item_id FROM ap_action_requests r JOIN ap_job_tasks t ON t.id=?
        WHERE r.request_key=? AND r.action=? AND t.member=? AND t.memory_id=? AND t.source_rev=?
        AND t.room=? AND t.state IN ('done','silent') AND t.invited=?""",
        (parts[1], key, action, event["actor"], ref["memory_id"], ref["rev"],
         event["room"], int(not decline))).fetchone()
    check(row, "stale")
    draft = ap_actions._get(c, row[0])
    check(draft["kind"] == "invite" and draft["source_room"] == event["room"]
          and ap_actions._reference(draft) == ref and (draft["initiator"] != event["actor"]) == decline
          and set(event["audience"]) <= set(ap_actions._draft(draft)["members"]), "stale")
    return draft


def _live(ctx, event, item, audience):
    if not set(audience) <= set(event["audience"]):
        return False
    try:
        if event["intent"] is not None:
            row, state = store.get(ctx.c, event["intent"])
            if row["phase"] not in ("opened", "ready") or row["paused"]:
                return False
            from away_intents import proof
            if row["room"] is not None:
                seats = ab6_games._seats(ap_host._room(ctx.c, row["room"]))
                if (seats["game_type"] != state["game"] or seats["guests"] or
                        seats["host"] != state["intent"]["host"] or sorted(seats["members"]) != sorted(state["roster"])):
                    return False
            return (set(audience) <= set(state["roster"])
                    and row["proof"] == proof(ctx, state["intent"], opened=row["room"]))
        fact = ap_feed._live(ctx.c, ctx, event["ref"], event["audience"])
        if fact["room"] != event["room"] or not ctx.auto_eligible(event["room"]):
            return False
        if event["kind"] in ("invited", "declined"):
            if not ap_jobs.config(ctx.c)["invites"]:
                return False
            draft = _receipt_ticket(ctx.c, event)
            if event["kind"] == "invited" and (draft["expires"] <= ctx.now or draft["action"] not in
                                               ("invite.propose", "invite.defer", "invite.accept")):
                return False
        if item is not None:
            post = ap_feed._item(ctx.c, ctx, item)
            if ap_feed._reference(post) != event["ref"] or not set(audience) <= set(ap_feed._scope(ctx, post)):
                return False
        return True
    except (ValueError, LookupError):
        return False


def suspend(c, port, member, now):
    """Advance only the time cursor across unavailability. Keep the actor's existing baseline."""
    c.execute("DELETE FROM away_events WHERE member=?", (member,))
    prior = c.execute("SELECT state FROM away_baselines WHERE member=?", (member,)).fetchone()
    if prior and port:
        baseline = port.rebuild(wire.loads(prior[0]), [], now=now, enabled=False)
        check(baseline["member"] == member and store.valid_values(baseline["values"])
              and not baseline["effects"], "storage")
        require_one(c.execute("UPDATE away_baselines SET state=? WHERE member=?", (encode(baseline), member)))


def withdraw_social(c):
    # Forget temporary AP1 signals on withdrawal. Independent, still authorized
    # ballots have their own proof and are unaffected by this switch.
    rows = c.execute("SELECT rowid,event FROM away_events").fetchall()
    c.executemany("DELETE FROM away_events WHERE rowid=?",
                  ((key,) for key, raw in rows if wire.loads(raw)["ref"] is not None))


def values(ctx, member, audience, *, continuing=None):
    """No irreversible event totals. Rebuild before ranking, even if nothing was recently added."""
    c, now, port = ctx.c, ctx.now, ctx.away.ports.state
    prior = c.execute("SELECT state FROM away_baselines WHERE member=?", (member,)).fetchone()
    state = wire.loads(prior[0]) if prior else port.initial(member, now=now)
    baseline = port.rebuild(state, [], now=now, enabled=True)
    if not prior or baseline != state:
        require_one(c.execute("""INSERT INTO away_baselines VALUES(?,?)
            ON CONFLICT(member) DO UPDATE SET state=excluded.state""", (member, encode(baseline))))
    events = []
    ap = ap_jobs.config(c)
    social = ap["enabled"] and not ap["paused"] and store.config(c)["mode"] == "active"
    for raw, item in c.execute("""SELECT event,item FROM away_events WHERE member=? AND expires>?
                                 ORDER BY rowid DESC""", (member, now)):
        event = wire.loads(raw)
        if event["ref"] is not None and not social:
            continue
        if event["at"] <= now and _live(ctx, event, item, audience):
            events.append(event)
            if len(events) == 64:
                break
    updated = port.rebuild(baseline, events[::-1], now=now, enabled=True)
    check(updated["member"] == member and store.valid_values(updated["values"]), "storage")
    recent = sum(e["at"] > now-600 and e["kind"] in ("post", "reply") and e["key"] != continuing
                 for e in events)
    # Only an actual, still-visible table can attest a prior contact to this
    # complete audience. A draft, a private vote or an alternate is not evidence.
    contacts = []
    for event in events:
        if event["kind"] != "opened" or not event["intent"]:
            continue
        receipt = c.execute("""SELECT id,started FROM away_attempts WHERE member=? AND intent=?
            AND state='done' AND consent IS NOT NULL AND started>? ORDER BY id DESC LIMIT 1""",
            (member, event["intent"], now-600)).fetchone()
        if receipt:
            contacts.append(dict(key=f"asked:{receipt[0]}", actor=member, intent=event["intent"],
                                 at=receipt[1], expires=receipt[1]+600))
    if contacts:
        recent += ctx.away.ports.goals._recent_contacts(member, contacts, now=now)
    return updated["values"], min(20, recent)


def prune(c, now):
    c.execute("DELETE FROM away_events WHERE expires<=?", (now,))
    c.execute("DELETE FROM away_goals WHERE expires<=?", (now,))
    c.execute("""DELETE FROM away_jobs WHERE expires<=? AND job IN
                 (SELECT id FROM ap_job_tasks WHERE state NOT IN ('running','queued','failed','done'))""", (now,))


def active_links(ctx, member):
    """Terminal and cancelled rows can still prove history but cannot take a goal slot."""
    pending = set()
    for row in ctx.c.execute(f"""SELECT * FROM away_intents WHERE kind='agent_goal'
            AND organizer=? AND expires>? AND {store.ACTIVE}""", (member, ctx.now)):
        source = store.decoded(row)["intent"]["source"]
        if source["ref"] is not None:
            pending.add(source["goal"])
    links = []
    for row in ctx.c.execute("SELECT * FROM away_goals WHERE member=? AND expires>? ORDER BY id DESC",
                             (member, ctx.now)):
        if row["used"] and row["id"] not in pending:
            continue
        goal = live_goal(ctx, row, [member])
        if goal and goal["phase"] in ("personal", "invited", "open", "bound"):
            links.append(row["id"])
    return links


def goal_count(ctx, member):
    """Group openings and Beacon plans share one ceiling. A linked ballot counts only once."""
    count = len(active_links(ctx, member))
    rows = ctx.c.execute(f"""SELECT * FROM away_intents WHERE kind='agent_goal'
        AND organizer=? AND expires>? AND {store.ACTIVE}""", (member, ctx.now))
    return count + sum(store.decoded(r)["intent"]["source"]["ref"] is None for r in rows)


def confirmed(ctx, ref, expires):
    c, now = ctx.c, ctx.now
    saved = ap_feed._stored(c, ref)
    audience = wire.loads(saved["auto_scope"])
    fact = ap_feed._live(c, ctx, ref, audience)
    origin = None
    cfg = store.config(c)["settings"]
    if (fact["game_type"] == "beacon" and cfg["allow_goals"] and cfg["goal_limit"]
            and set(audience) == set(fact["witnesses"])):
        try:
            origin = ab6_games._source(ctx, ref, audience)
        except ValueError:
            pass  # A visible round can still be ineligible for an all-lights goal.
    for member in audience:
        if store.muted(c, member) or not ctx.card(member):
            continue
        _event(ctx, dict(key=f"confirm:{ref['memory_id']}:{ref['rev']}", kind="confirmed", at=now,
                         expires=expires, ref=ref, room=fact["room"], intent=None,
                         audience=audience, actor=member))
        if not origin or c.execute("SELECT 1 FROM away_goals WHERE member=? AND room=?",
                                   (member, fact["room"])).fetchone():
            continue
        if goal_count(ctx, member) >= cfg["goal_limit"]:
            continue
        goal = ctx.away.ports.goals.propose(member, origin, now=now)
        if goal:
            check(goal["member"] == member and goal["origin"] == origin, "storage")
            require_one(c.execute("""INSERT INTO away_goals
                (member,room,memory_id,source_rev,expires,state) VALUES(?,?,?,?,?,?)""",
                (member, origin["room"], ref["memory_id"], ref["rev"], goal["expires"], encode(goal))))


def _goal_event(ctx, goal, key, kind, *, invite=None, pledge=None, room=None, result=None):
    event = dict(key=key, kind=kind, at=ctx.now, invite=invite, pledge=pledge, room=room, result=result)
    return ctx.away.ports.goals.advance(goal, event, now=ctx.now)


def _write_goal(c, row, goal):
    check(goal["member"] == row["member"] and goal["origin"]["room"] == row["room"], "storage")
    require_one(c.execute("UPDATE away_goals SET state=?,expires=? WHERE id=?",
                          (encode(goal), goal["expires"], row["id"])))


def _ordinary(ctx, goal):
    """A member invitation ends on its own ticket. It never proves a formal result."""
    if goal["phase"] != "invited":
        return goal
    pointer, origin = goal["invite"], goal["origin"]
    draft = ap_actions._get(ctx.c, pointer["id"])
    check(draft["initiator"] == goal["member"] and draft["rev"] >= pointer["rev"]
          and draft["source_room"] == origin["room"] and ap_actions._reference(draft) == origin["ref"]
          and ab6_games._same(origin, ap_actions._draft(draft)), "stale")
    kind = {"invite.decline": "declined", "invite.revoke": "cancel", "invite.consume": "abandon"}.get(
        draft["action"])
    if not kind and draft["expires"] <= ctx.now:
        kind = "abandon"
    return _goal_event(ctx, goal, f"ticket:{draft['id']}:{kind}", kind) if kind else goal


def invitation_changed(ctx, ident):
    ticket = ap_actions._get(ctx.c, ident)
    if ticket["initiator"]:
        row = ctx.c.execute("SELECT * FROM away_goals WHERE member=? AND room=?",
                            (ticket["initiator"], ticket["source_room"])).fetchone()
        if row:
            refresh(ctx, row, [row["member"]])


def _authorized_result(ctx, proof):
    """A new game needs its own host receipt and the matching R1 consumption."""
    room, ticket = proof["room"], proof["invite"]
    receipt = ctx.c.execute("""SELECT * FROM ap_host_requests
        WHERE operation='game.new' AND room=?""", (room,)).fetchone()
    if not receipt or not ctx.auto_eligible(room):
        return False
    ap_host._checked_digest(receipt)
    return bool(ctx.c.execute("""SELECT 1 FROM ap_action_requests WHERE action='invite.consume'
        AND room_id=? AND item_id=? AND rev=? AND request_key=?""",
        (room, ticket["id"], ticket["rev"]+1, ap_actions.request_key(receipt["request_id"]))).fetchone())


def _formal(ctx, row, goal):
    """A pledge is exclusively the owner's actual R1 grant. Never create one here."""
    linked = goal["pledge"] and goal["pledge"]["id"]
    record = ctx.c.execute("""SELECT * FROM ab6_pledges WHERE source_room=? AND memory_id=?
        AND source_rev=? AND (? IS NULL OR id=?) ORDER BY id DESC LIMIT 1""",
        (row["room"], row["memory_id"], row["source_rev"], linked, linked)).fetchone()
    if not record:
        return None if linked else goal
    proof = ab6_games._project(ctx, record, goal["origin"]["members"])
    if proof["source"] != goal["origin"]:
        return None
    status = proof["status"]
    complete = status in ("fulfilled", "missed")
    # Revalidate cached outcomes too. This does not confirm a new memory.
    authorized = complete and _authorized_result(ctx, proof)
    if complete and not authorized:
        return None
    if goal["phase"] in ("fulfilled", "missed"):
        if (goal["phase"] != status or goal["room"] != proof["room"] or goal["invite"] != proof["invite"]
                or goal["pledge"]["rev"] != record["rev"]):
            return None
        return goal
    if goal["phase"] in ("expired", "abandoned"):
        return goal
    key = "pledge:"+str(record["id"])
    if status == "cancelled":
        return _goal_event(ctx, goal, key+":cancel", "cancel")

    def step(current, kind, rev, **extra):
        return _goal_event(ctx, current, key+":"+kind, kind, invite=proof["invite"],
                           pledge=dict(id=record["id"], rev=rev), **extra)

    if goal["phase"] not in ("open", "bound"):
        goal = step(goal, "open", 1)
    if status != "open" and goal["phase"] == "open":
        goal = step(goal, "bound", 2, room=proof["room"])
    if complete and goal["phase"] == "bound":
        game = ap_host._room(ctx.c, proof["room"])
        seats = ab6_games._seats(game)
        seats.pop("game_type")
        result = dict(seats, normal=ab6_games._normal(game), authorized=authorized,
                      ledger=[e["success"] for e in game.ledger])
        goal = step(goal, "settle", record["rev"], room=proof["room"], result=result)
    return goal


def live_goal(ctx, row, audience):
    settings = store.config(ctx.c)["settings"]
    if (not row or not settings["allow_goals"] or not settings["goal_limit"]
            or row["expires"] <= ctx.now or store.muted(ctx.c, row["member"])):
        return None
    goal = wire.loads(row["state"])
    ref = dict(memory_id=row["memory_id"], rev=row["source_rev"])
    try:
        saved = ap_feed._stored(ctx.c, ref)
        if not saved or not saved["confirmed"] or saved["revoked"]:
            return None
        if not set(audience) <= set(wire.loads(saved["auto_scope"])):
            return None
        origin = ab6_games._source(ctx, ref, audience)
        if goal["origin"] != origin or goal["member"] not in origin["members"]:
            return None
        # Rebuild with live origins only. Never refill a goal from an old
        # confirmation or resurrect an abandoned goal on permission changes.
        rebuilt = ctx.away.ports.goals.rebuild([goal], [origin], now=ctx.now, limit=settings["goal_limit"])
        if len(rebuilt) != 1 or rebuilt[0]["member"] != row["member"] or rebuilt[0]["origin"] != origin:
            return None
        return _formal(ctx, row, _ordinary(ctx, rebuilt[0]))
    except (ValueError, LookupError):
        return None


def refresh(ctx, row, audience):
    goal = live_goal(ctx, row, audience)
    if goal and goal != wire.loads(row["state"]):
        _write_goal(ctx.c, row, goal)
    return goal


def signal(ctx, member, audience, job):
    row = ctx.c.execute("SELECT * FROM away_goals WHERE member=? AND room=?",
                        (member, job["room"])).fetchone()
    if not row:
        return None
    goal = refresh(ctx, row, audience)
    if not goal or row["used"] or goal["phase"] != "personal":
        return None
    return ctx.away.ports.goals.signal(goal, now=ctx.now)


def blocked(ctx, room):
    return bool(ctx.c.execute("""SELECT 1 FROM ab6_pledges WHERE source_room=? AND status IN ('open','bound')
        UNION ALL SELECT 1 FROM away_goals WHERE room=? AND used=1 AND expires>?""",
        (room, room, ctx.now)).fetchone())


def settled(ctx, claim, receipt):
    job, _, plan, audience = claim
    if "away" not in plan or not receipt.get("ok"):
        return
    data = receipt["data"]
    status, invited = data["state"], data.get("invited", False)
    ref = dict(memory_id=job["memory_id"], rev=job["source_rev"])
    key = f"ap:{job['id']}"
    kind = (plan["kind"] if data.get("id") else "invited" if invited else
            "cancelled" if status == "discarded" else status)
    event = dict(key=key, kind=kind, at=ctx.now, expires=ctx.now+wire.DAY,
                 ref=ref, room=job["room"], intent=None, audience=list(audience),
                 actor=job["member"], invited=invited, state=status)
    # One attempt may produce two distinct effects. The public text can be
    # removed independently of a ticket. A refusal is the voter's alone.
    effects = [event] if not data.get("declined") or data.get("id") else []
    if data.get("declined"):
        refusal = dict(event, key=key+":decline", kind="declined", audience=[job["member"]])
        invitation_changed(ctx, _receipt_ticket(ctx.c, refusal)["id"])
        effects.append(refusal)
    ticket = _receipt_ticket(ctx.c, dict(event, kind="invited")) if invited else None
    for effect in effects:
        for item in ctx.away.ports.actions.feedback(effect):
            check(item["actor"] == job["member"] and item["audience"] == effect["audience"]
                  and item["ref"] == ref and item["room"] == job["room"], "storage")
            _event(ctx, item, data.get("id") if item["kind"] in ("post", "reply") else None)
    row = ctx.c.execute("SELECT * FROM away_goals WHERE member=? AND room=?",
                        (job["member"], job["room"])).fetchone()
    goal = refresh(ctx, row, audience)
    if not goal or goal["phase"] != "personal" or goal["origin"]["ref"] != ref:
        return
    goal = _goal_event(ctx, goal, event["key"], "attempt")
    if ticket and ab6_games._same(goal["origin"], ap_actions._draft(ticket)):
        goal = _goal_event(ctx, goal, key+":invite", "invited", invite=dict(id=ticket["id"], rev=ticket["rev"]))
    _write_goal(ctx.c, row, goal)


def opened(ctx, state):
    for member in state["roster"]:
        _event(ctx, dict(key=f"open:{state['room_id']}", kind="opened", at=ctx.now, expires=ctx.now+wire.DAY,
                         ref=None, room=None, intent=state["intent"]["id"],
                         audience=state["roster"], actor=member))


def published(ctx, row, members):
    # An exposed job id alone is not authority. Re-read both the post and
    # its ancestors under the exact audience, including a later hide/delete.
    for item, in ctx.c.execute("""SELECT i.id FROM ap_feed_items i
            JOIN ap_job_tasks t ON i.job_id=t.id JOIN away_jobs j ON j.job=t.id
            WHERE i.memory_id=? AND i.source_rev=? AND t.member=? AND t.state='done'
            AND t.invited=0 AND j.goals=1 AND i.body IS NOT NULL""",
            (row["memory_id"], row["source_rev"], row["member"])):
        try:
            post = ap_feed._item(ctx.c, ctx, item)
            if set(members) <= set(ap_feed._scope(ctx, post)):
                return True
        except (ValueError, LookupError):
            continue
    return False


def verify_goal(ctx, source, organizer, pool, games):
    row = ctx.c.execute("SELECT * FROM away_goals WHERE id=? AND member=?", (source["goal"], organizer)).fetchone()
    goal = live_goal(ctx, row, pool)
    check(goal and goal["phase"] == "personal" and source["ref"] == goal["origin"]["ref"]
          and source["room"] == row["room"] and source["rev"] == row["source_rev"]
          and set(pool) == set(goal["origin"]["members"]) and not goal["origin"]["host"]
          and games == ["beacon"] and published(ctx, row, pool), "stale")


def ended(ctx, room):
    for row in ctx.c.execute("""SELECT g.* FROM away_goals g JOIN ab6_pledges p
        ON p.source_room=g.room AND p.memory_id=g.memory_id WHERE p.room=?""", (room,)):
        refresh(ctx, row, [row["member"]])
