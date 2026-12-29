"""Local owner control plane for R2. No polling service and no implicit authorization."""
from importlib import import_module
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import time

import ap_actions
import ap_feed
import ap_host
import ap_jobs
import away_contract as wire
import away_dispatch as dispatch
import away_evidence as evidence
import away_group as group
import away_intents as intents
import away_store as store
from ab6_store import digest
from away_contract import Fault, check, fields
from board import encode
from db_writes import require_one
from game_catalog import eligible
from game_registry import game_spec

ROOT = Path(__file__).resolve().parent
MODULES = dict(scheduler=("plan_tick", "resolve_wake"), state=("initial", "advance", "reduce_event", "rebuild"),
               decision=("rank", "decide", "prompt"), actions=("capabilities", "compile_share", "feedback"),
               gathering=("submit_intent", "next_turn", "respond", "advance"),
               goals=("propose", "advance", "signal", "rebuild", "_propose_wish",
                      "_follow_wish", "_organizer_refs", "_recent_contacts"))


def _installed():
    ports = {}
    for name, functions in MODULES.items():
        path = ROOT / f"away_{name}.py"
        if not path.is_file() or path.resolve() != path:
            return None
        try:
            module = import_module(path.stem)
        except (ImportError, SyntaxError):
            return None
        if Path(module.__file__).resolve() != path or not all(callable(getattr(module, f, None)) for f in functions):
            return None
        ports[name] = module
    return SimpleNamespace(**ports)


def assets():
    if _installed() is not None:
        for name in ("away_console", "away_gathering", "away_host"):
            paths = [ROOT / "web" / (name+suffix) for suffix in (".js", ".css")]
            if all(p.is_file() and p.resolve() == p for p in paths):
                yield name


def _status(ctx):
    cfg, ap = store.config(ctx.c), ap_jobs.config(ctx.c)
    day = ap_jobs._day(ctx, ctx.now)
    count, uncertain = store.totals(ctx.c, day)
    remaining = max(0, min(cfg["settings"]["day_limit"], ap["day_limit"])-count)
    return cfg, ap, dict(day=day, remaining=remaining, attempts=count, uncertain=uncertain)


def _console(ctx):
    c = ctx.c
    cfg, ap, usage = _status(ctx)
    members = [dict(id=m, name=p["name"], muted=bool(c.execute(
        "SELECT 1 FROM away_mutes WHERE member=?", (m,)).fetchone()))
        for m, p in ctx.profiles.items() if eligible(m, p)]
    recent = []
    for post in ap_feed._page(c, ctx, "feed.list", {"limit": 5})["items"]:
        if post.get("ref"):
            recent.append(dict(id=post["id"], author=ctx.profiles.get(post["author"], {}).get("name", "房主"),
                               body=post["body"]))
    queued, due = c.execute("""SELECT count(*),min(j.due) FROM away_jobs j
        JOIN ap_job_tasks t ON j.job=t.id WHERE t.state='queued' AND j.expires>?""", (ctx.now,)).fetchone()
    upstream = ap["enabled"] and not ap["paused"]
    if not upstream:
        due = None
    for row in c.execute("""SELECT * FROM away_intents WHERE kind IN ('ap1','agent_goal')
            AND phase IN ('organizing','inviting') AND expires>?""", (ctx.now,)):
        queued += 1
        if row["paused"] or not upstream and store.decoded(row)["intent"]["source"]["ref"] is not None:
            continue
        due = row["due"] if due is None else min(due, row["due"])
    running = c.execute("SELECT 1 FROM away_flight WHERE expires>?", (ctx.now,)).fetchone()
    return dict(rev=cfg["rev"], mode=cfg["mode"], settings=cfg["settings"], members=members,
                ap1="manual" if not ap["enabled"] else "paused" if ap["paused"] else "active",
                pending=queued, running=bool(running), recent=recent,
                next_at=due if cfg["mode"] == "active" else None, **usage)


def _gatherings(ctx, source, *, target=None):
    check(wire.valid_source(source) and source["kind"] in ("host_chat", "host_lobby"))
    private = source["kind"] == "host_chat"
    visible = intents.chat_source(ctx.c, source)[0] if private else None
    members = [dict(id=m, name=p["name"]) for m, p in ctx.profiles.items() if intents.available(ctx, m)]
    organizers = [m["id"] for m in members if visible is None or m["id"] in visible]
    items = []
    if private:
        rows = ctx.c.execute("SELECT * FROM away_intents WHERE source_key=?", (intents.source_key(source, ""),))
    else:
        rows = ctx.c.execute(f"""SELECT * FROM away_intents ORDER BY id=? DESC,({store.ACTIVE}) DESC,
                              id DESC LIMIT 40""", (target,))
    for row in rows:
        state = store.decoded(row)
        intent = state["intent"]
        if private and source != intent["source"]:
            continue
        if not private and row["kind"] == "host_chat":
            try:
                if intent["organizer"] not in intents.chat_source(ctx.c, intent["source"])[0]:
                    continue
            except (ValueError, LookupError):
                continue
        if row["kind"] in ("agent_goal", "ap1") and not row["room"]:
            try:
                if intents.proof(ctx, intent, reading=True) != row["proof"]:
                    continue
            except (ValueError, LookupError):
                continue
        expired = row["phase"] in store.LIVE and row["expires"] <= ctx.now
        item = {k: intent[k] for k in ("id", "organizer", "summary", "size", "host", "policy", "expires",
                                        "call_limit", "game_limit")}
        item.update({k: state[k] for k in ("game", "roster", "accepted", "declined", "attempts", "room_id")})
        if row["revoking"]:
            item["policy"] = "confirm"
        items.append(dict(item, rev=row["rev"], phase="expired" if expired else state["phase"],
                          paused=not expired and bool(row["paused"]), reason=intents.REASONS["timeout" if expired else row["reason"]]))
    current, busy = intents.lobby(ctx.c)
    games = [dict(id=g, name=game_spec(g).name, sizes=list(game_spec(g).sizes)) for g in wire.GAMES]
    return dict(current=current, busy=busy, members=members, organizers=organizers,
                games=games, items=items, remaining=_status(ctx)[2]["remaining"])


def _control(ctx, cmd):
    c, action, payload = ctx.c, cmd["action"], cmd["payload"]
    cfg = store.config(c)
    check(cmd["expected_rev"] == cfg["rev"], "conflict")
    mode, settings = cfg["mode"], cfg["settings"]
    if action == "away.configure":
        check(wire.valid_settings(payload))
        settings = payload
    elif action == "away.mute":
        check(fields(payload, ("member", "muted")) and wire.member(payload["member"])
              and type(payload["muted"]) is bool and payload["member"] in ctx.profiles)
        if payload["muted"]:
            c.execute("INSERT OR IGNORE INTO away_mutes VALUES(?)", (payload["member"],))
        else:
            c.execute("DELETE FROM away_mutes WHERE member=?", (payload["member"],))
    else:
        check(not payload)
        changes = {"away.enable": (("off",), "active"), "away.disable": (("paused", "active"), "off"),
                   "away.resume": (("paused",), "active"), "away.pause": (("active",), "paused")}
        if action in changes:
            allowed, mode = changes[action]
            check(cfg["mode"] in allowed, "conflict")
    require_one(c.execute("""UPDATE away_meta SET rev=rev+1,mode=?,settings=? WHERE id=1 AND rev=?""",
                          (mode, encode(settings), cfg["rev"])))
    # The visible revision protects settings edits. In-flight authority is
    # withdrawn separately and only for work affected by the actual change.
    if action in ("away.disable", "away.pause", "away.configure", "away.cancel"):
        clause = {"away.disable": "1", "away.cancel": "state='queued'"}.get(action, "state='running'")
        ap_jobs.cancel(c, "id IN (SELECT job FROM away_jobs) AND "+clause)
    if action == "away.mute" and payload["muted"]:
        store.invalidate_roles(c, [payload["member"]])
    linked = {}
    if action == "away.disable" or not settings["allow_goals"] or not settings["goal_limit"]:
        c.execute("DELETE FROM away_goals")
        c.execute("UPDATE away_jobs SET goals=0 WHERE goals=1")
    elif action == "away.configure":
        for (member,) in c.execute("SELECT DISTINCT member FROM away_goals").fetchall():
            ids = evidence.active_links(ctx, member)
            linked[member] = len(ids)
            for ident in ids[settings["goal_limit"]:]:
                require_one(c.execute("DELETE FROM away_goals WHERE id=?", (ident,)))
    if action == "away.disable":
        evidence.withdraw_social(c)
    if action == "away.cancel":
        c.execute("UPDATE away_goals SET used=1 WHERE used=0")
    intents.expire(ctx)
    openings = {}
    for row in c.execute("SELECT * FROM away_intents WHERE "+store.ACTIVE+" ORDER BY id DESC").fetchall():
        state = store.decoded(row)
        affected = (action == "away.mute" and payload["muted"]
                    and payload["member"] in state["intent"]["pool"])
        if affected:
            store.interrupt(c, row["id"])
            dispatch._stop(ctx, row, state, "cancelled")
            continue
        if row["kind"] not in ("agent_goal", "ap1"):
            continue
        running = c.execute("SELECT 1 FROM away_attempts WHERE intent=? AND state='running'",
                            (row["id"],)).fetchone()
        if action == "away.cancel" and (running or row["phase"] == "ready"):
            continue
        lost = False
        if row["kind"] == "agent_goal":
            source = state["intent"]["source"]
            if source["ref"] is not None:
                lost = not c.execute("SELECT 1 FROM away_goals WHERE id=?", (source["goal"],)).fetchone()
            elif action == "away.configure":
                # As with linked goals, keep the newest first when the limit falls.
                actor = row["organizer"]
                openings[actor] = openings.get(actor, 0)+1
                lost = openings[actor]+linked.get(actor, 0) > settings["goal_limit"]
        if action in ("away.disable", "away.cancel") or not settings["allow_goals"] or lost:
            store.interrupt(c, row["id"])
            dispatch._stop(ctx, row, state, "cancelled")
        elif running and action in ("away.pause", "away.configure"):
            store.interrupt(c, row["id"])
            dispatch._stop(ctx, row, state, "uncertain")
        elif action == "away.pause" and not row["paused"]:
            store.save(c, row, state, ctx.now, paused=True, reason="pause")
        elif action == "away.resume" and row["paused"]:
            _resume_when_allowed(ctx, row, state)


def _resume_when_allowed(ctx, row, state):
    ap = ap_jobs.config(ctx.c)
    allowed = state["intent"]["source"]["ref"] is None or ap["enabled"] and not ap["paused"] and ap["invites"]
    if (store.config(ctx.c)["mode"] == "active" and allowed and row["reason"] in ("pause", "restart")
            and ctx.c.execute("SELECT count(*) FROM away_attempts WHERE intent=?",
                              (row["id"],)).fetchone()[0] == state["attempts"]):
        store.save(ctx.c, row, state, ctx.now)


def _change(ctx, cmd):
    name, p = cmd["action"], cmd["payload"]
    check(fields(p, ("id",)))
    row, state = store.get(ctx.c, p["id"])
    check(row["rev"] == cmd["expected_rev"], "conflict")
    check(row["phase"] in store.LIVE, "stale")
    if name == "gathering.resume":
        check(row["paused"] and ctx.now < row["expires"], "conflict")
        check(ctx.c.execute("SELECT count(*) FROM away_attempts WHERE intent=?",
                            (row["id"],)).fetchone()[0] == state["attempts"], "stale")
        check(intents.proof(ctx, state["intent"]) == row["proof"], "stale")
        store.save(ctx.c, row, state, ctx.now)
    else:
        check(name in ("gathering.cancel", "gathering.revoke"))
        running = ctx.c.execute("SELECT 1 FROM away_attempts WHERE intent=? AND state='running'",
                                (row["id"],)).fetchone()
        if name == "gathering.cancel":
            store.interrupt(ctx.c, row["id"])
            dispatch._stop(ctx, row, state, "cancelled")
        else:
            check(state["intent"]["policy"] == "auto" and not row["revoking"], "conflict")
            if running:
                # Stop auto-opening immediately. The voter is still answering
                # the unchanged social question, with the same exact D turn.
                require_one(ctx.c.execute("""UPDATE away_intents SET revoking=1,rev=rev+1
                    WHERE id=? AND rev=? AND revoking=0""", (row["id"], row["rev"])))
            else:
                result = intents.advance(ctx, state, "revoke")
                store.save(ctx.c, row, result, ctx.now, paused=bool(row["paused"]), reason=row["reason"])
    return row["id"]


class Host:
    prepare_opening = group.prepare
    current_opening = group.current
    commit_opening = group.commit
    claim = staticmethod(dispatch.claim)
    authorized = staticmethod(dispatch.authorized)
    settled = staticmethod(dispatch.settled)
    finish_turn = staticmethod(dispatch.finish_turn)
    generate = dispatch.generate
    capped = staticmethod(intents.capped)
    game_remaining = staticmethod(intents.game_remaining)
    release_unsent = staticmethod(intents.release_unsent)

    def __init__(self, ws, *, ports=None, clock=None):
        self.ws, self.ports, self.clock = ws, ports or _installed(), clock
        with ws.lock, ws.conn() as c:
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("BEGIN IMMEDIATE")
            store.initialize(c)

    @property
    def ready(self):
        return self.ports is not None

    @staticmethod
    def remaining(ctx, ap_limit):
        cfg, _, totals = _status(ctx)
        if cfg["mode"] == "active":
            return totals["remaining"]
        return max(0, ap_limit-totals["attempts"])

    def inference_slot(self, *, timeout=0):
        return store.inference_slot(self.ws.db, timeout=timeout)

    def now(self):
        return int(self.clock() if self.clock else time.time())

    @staticmethod
    def role_versions(c, members):
        return store.role_versions(c, members)

    def role_changed(self, c, before, after):
        import model_access
        changed = [m for m, old in before.items()
                   if m not in after or model_access.identity(old) != model_access.identity(after[m])
                   or eligible(m, old) != eligible(m, after[m])]
        store.invalidate_roles(c, changed)
        for member in changed:
            if eligible(member, before[member]) != eligible(member, after.get(member)):
                evidence.suspend(c, self.ports.state if self.ready else None, member, self.now())

    def choose(self, ctx, choices, seed, template):
        if len(choices) == 1:
            return choices[0]
        # D supplies the real first-turn grant. C's gathering rank is strictly
        # single-actor, even when the owner left the organizer undecided.
        ranked = []
        for member in choices:
            intent = wire.validate_intent(dict(template, organizer=member))
            state = intents.initial(ctx, intent)
            turn = intents.next_turn(ctx, state)
            check(turn["actor"] == member and turn["stage"] == "organize", "storage")
            candidates = dispatch.candidate(ctx, store.config(ctx.c), state, turn)
            if not candidates:
                continue
            order = self.ports.decision.rank(candidates, seed=seed)
            if order:
                check(order[0]["actor"] == member and wire.integer(order[0]["score"], 0, 100), "storage")
                ranked.append((-order[0]["score"], digest([seed, member]), member))
        check(ranked, "unavailable")
        return min(ranked)[2]

    def enroll(self, ctx, job, ref, parent):
        cfg = store.config(ctx.c)
        if cfg["mode"] == "off":
            return
        expires = ctx.now+wire.DAY
        require_one(ctx.c.execute("INSERT INTO away_jobs VALUES(?,?,?,0,?)",
                                  (job, ctx.now, expires, int(cfg["settings"]["allow_goals"]))))
        if self.ready and not parent and cfg["mode"] == "active":
            evidence.confirmed(ctx, ref, expires)

    def handle(self, request):
        try:
            cmd = wire.validated(request)
            action, payload = cmd["action"], cmd["payload"]
            check(self.ready, "unavailable")
            if action in wire.READS:
                with self.ws.afterparty.transaction(False) as (_, ctx):
                    if action == "away.status":
                        check(not payload)
                        return wire.ok(_console(ctx))
                    check(fields(payload, ("source",)))
                    return wire.ok(_gatherings(ctx, payload["source"]))
            with self.ws.lock:
                if action == "gathering.confirm":
                    self.ws.games.change({"action": "new"}, opening=(cmd, False))
                    target = payload["id"]
                else:
                    with self.ws.afterparty.transaction() as (c, ctx):
                        target = store.replay(c, cmd)
                        fresh = target is None
                        if fresh:
                            if action.startswith("away."):
                                _control(ctx, cmd)
                                target = 0
                            elif action == "gathering.submit":
                                target = intents.submit_intent(c, ctx, cmd)
                            else:
                                target = _change(ctx, cmd)
                            store.remember(c, cmd, target)
                    if fresh:
                        self.ws.afterparty.cancel_invalid()
                        self.ws.afterparty.notify()
                with self.ws.afterparty.transaction(False) as (c, ctx):
                    if not target:
                        return wire.ok(_console(ctx))
                    _, state = store.get(c, target)
                    source = state["intent"]["source"]
                    return wire.ok(_gatherings(ctx, source if source["kind"] == "host_chat" else wire.source(),
                                                target=target))
        except Fault as exc:
            return wire.fail(exc.code)
        except sqlite3.Error as exc:
            return wire.fail("busy" if ap_jobs._busy(exc) else "storage")
        except (ValueError, LookupError, OSError, TypeError, OverflowError):
            return wire.fail("unavailable")

    @staticmethod
    def quiet(ctx):
        return dispatch._clock(ctx, store.config(ctx.c))["quiet_until"] is not None

    def preflight(self, c, command, automatic):
        ctx = ap_host.Context(c, self.ws.config(), ws=self.ws)
        return intents.preflight(ctx, command, automatic=automatic)

    def opened(self, c, command, room):
        ctx = ap_host.Context(c, self.ws.config(), ws=self.ws)
        intents.opened(ctx, command, room)
        _, state = store.get(c, command["payload"]["id"])
        evidence.opened(ctx, state)

    def enter_game_slot(self, stack, cancel, *, timeout=120):
        """Wait outside the workspace lock. Only retry acquisition, never the call."""
        deadline = time.monotonic() + timeout
        while not cancel.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                stack.enter_context(self.inference_slot(timeout=min(remaining, .25)))
                return True
            except sqlite3.OperationalError as exc:
                if not ap_jobs._busy(exc):
                    raise
        return False

    def resume_game(self, c, room, authorized):
        # A cancelled last reservation may still be unwinding in another workspace.
        # The main write transaction is held, so acquiring the slot must not wait.
        try:
            intents.resume_game(c, room, authorized, slot=self.inference_slot)
        except sqlite3.OperationalError as exc:
            if ap_jobs._busy(exc):
                raise Fault("busy") from exc
            raise

    def reserve_game(self, room, table):
        with self.ws.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            self.ws.games._check_snapshot(c, table)
            return intents.reserve_game(c, room)

    def auto_open(self, opening):
        ident, rev = opening["id"], opening["rev"]
        command = dict(action="gathering.confirm", payload=dict(id=ident, current=opening["current"]),
                       expected_rev=rev, request_id=f"auto-open-{ident}-{rev}")
        try:
            self.ws.games.change({"action": "new"}, opening=(command, True))
            return
        except (ValueError, sqlite3.Error, OSError) as exc:
            reason = getattr(exc, "code", "unavailable")
        if self.ws.afterparty._stopped:
            return
        # Keep the confirmed seats. A failed automatic check cannot silently
        # retry on a future table or restore a withdrawn grant.
        with self.ws.afterparty.transaction(background=True) as (c, ctx):
            row, state = store.get(c, ident)
            if row["rev"] != rev or row["phase"] != "ready":
                return
            if ctx.now >= row["expires"]:
                dispatch._stop(ctx, row, state, "timeout")
                return
            result = intents.advance(ctx, state, "revoke")
            if reason == "limit":
                reason = "cost"
            elif reason == "forbidden" and self.quiet(ctx):
                reason = "quiet"
            store.save(c, row, result, ctx.now, reason=reason if reason in intents.REASONS else "unavailable")

    def revoked(self, c, ref):
        c.execute("DELETE FROM away_goals WHERE memory_id=:memory_id AND source_rev=:rev", ref)
        for row in c.execute("SELECT * FROM away_intents WHERE kind IN ('ap1','agent_goal') AND "+store.ACTIVE):
            state = store.decoded(row)
            if state["intent"]["source"]["ref"] == ref:
                store.interrupt(c, row["id"])
                if self.ready:
                    dispatch._stop(ap_host.Context(c, self.ws.config(), ws=self.ws), row, state, "stale")
                else:
                    require_one(c.execute("""UPDATE away_intents SET rev=rev+1, paused=1,
                        reason='stale' WHERE id=?""", (row["id"],)))

    def on_ended(self, ctx, room):
        if self.ready:
            evidence.ended(ctx, room)

    def upstream(self, ctx, action, data, payload):
        if not self.ready:
            return
        # A temporary pause is not a withdrawal. The two controls may be
        # resumed in either order after a restart.
        cfg, ap = store.config(ctx.c), ap_jobs.config(ctx.c)
        if action in ("invite.revoke", "invite.decline"):
            evidence.invitation_changed(ctx, data["id"])
        if action == "feed.mute" and payload["muted"]:
            store.invalidate_roles(ctx.c, [payload["member"]])
        if action.startswith("automation.") or action in ("invite.revoke", "feed.mute", "feed.delete", "feed.hide"):
            intents.expire(ctx)
            for row in ctx.c.execute("SELECT * FROM away_intents WHERE "+store.ACTIVE).fetchall():
                state = store.decoded(row)
                if action == "feed.mute" and payload["muted"] and payload["member"] in state["intent"]["pool"]:
                    store.interrupt(ctx.c, row["id"])
                    dispatch._stop(ctx, row, state, "stale")
                    continue
                if state["intent"]["source"]["ref"] is None:
                    continue
                if action == "automation.pause":
                    running = ctx.c.execute("SELECT 1 FROM away_attempts WHERE state='running' AND intent=?",
                                            (row["id"],)).fetchone()
                    if running:
                        store.interrupt(ctx.c, row["id"])
                        dispatch._stop(ctx, row, state, "uncertain")
                    elif not row["paused"]:
                        store.save(ctx.c, row, state, ctx.now, paused=True, reason="pause")
                    continue
                if (action.startswith("automation.") and ap["enabled"] and ap["invites"]
                        and row["paused"]):
                    _resume_when_allowed(ctx, row, state)
                    continue
                try:
                    if ap["enabled"] and ap["invites"] and (ap["paused"] or cfg["mode"] == "paused"):
                        if action != "invite.revoke":
                            continue
                        if row["kind"] != "ap1":
                            continue
                        intents.ticket(ctx, state["intent"]["source"], row["organizer"])
                        continue
                    check(intents.proof(ctx, state["intent"]) == row["proof"], "stale")
                except (ValueError, LookupError):
                    store.interrupt(ctx.c, row["id"])
                    dispatch._stop(ctx, row, state, "stale")
            if action.startswith("automation.") and not ap["enabled"]:
                evidence.withdraw_social(ctx.c)
            if action.startswith("automation.") and (not ap["enabled"] or not ap["invites"]):
                ctx.c.execute("UPDATE away_goals SET used=1")
                ctx.c.execute("UPDATE away_jobs SET goals=0 WHERE goals=1")
        if action != "invite.accept":
            return
        if not self._can_gather(ctx, data):
            return
        draft = ap_actions._get(ctx.c, data["id"])
        member, config = draft["initiator"], ap_actions._draft(draft)
        source = wire.source("ap1", ref=ap_actions._reference(draft), room=draft["source_room"], rev=draft["rev"])
        try:
            with ap_jobs.atomic(ctx.c):
                self._autonomous(ctx, source, member, config["members"], config["game_type"])
        except Fault:
            return
        ctx.wake_away = True

    @staticmethod
    def _call_limit(pool):
        return min(20, len(pool)+2)

    @staticmethod
    def _can_gather(ctx, item):
        """Only an eligible R2 member offer can lead to a paid, individual ballot."""
        member = item.get("initiator", {}).get("id")
        config = item.get("config")
        if not member or not config or config["host"] or config["guests"] or not intents.default_rules(ctx, config):
            return False
        cfg, ap = store.config(ctx.c), ap_jobs.config(ctx.c)
        if (cfg["mode"] != "active" or not cfg["settings"]["allow_goals"] or not ap["enabled"]
                or ap["paused"] or not ap["invites"] or not item.get("ref")):
            return False
        job = evidence.invitation_job(ctx.c, member, item["room"], item["ref"], item["id"])
        return bool(job and job["goals"] and job["expires"] > ctx.now)

    def project_invites(self, ctx, data):
        """Decorate local owner responses only, including replays and saved prefill links."""
        for item in data.get("items", [data]):
            if item.get("status") == "accepted" and "config" in item:
                link = ctx.c.execute("SELECT intent FROM away_tickets WHERE invite=? AND revision=?",
                                     (item["id"], item["rev"])).fetchone()
                if link:
                    item.update(gathering=link[0], can_confirm=False,
                                actions=[a for a in item["actions"] if a != "invite.prefill"])
            elif "invite.accept" in item.get("actions", []) and self._can_gather(ctx, item):
                item["gathering_limit"] = self._call_limit(item["config"]["members"])

    def _autonomous(self, ctx, source, member, pool, game):
        key = ("intent-"+digest([member, source]) if source["ref"] is not None
               else group.request_key(ctx.c, source, member, pool, [game]))
        command = dict(action="gathering.submit", request_id=key,
                       payload=dict(source=source, text="", organizer=member, pool=pool, size=len(pool),
                                    games=[game], host=False, policy="confirm", ttl=3600,
                                    call_limit=self._call_limit(pool), game_limit=min(500, len(pool)*16),
                                    current=intents.lobby(ctx.c)[0]))
        prior = store.replay(ctx.c, command)
        if prior is not None:
            return prior
        ident = intents.submit_intent(ctx.c, ctx, command, origin=source)
        store.remember(ctx.c, command, ident)
        return ident

    def follow_goals(self, ctx, cfg, waits):
        if not cfg["settings"]["allow_goals"] or not cfg["settings"]["goal_limit"]:
            return
        # Only an actually published R2 response from the same authorized source
        # can schedule follow-up. Silence, failure and mere history cannot.
        rows = ctx.c.execute("""SELECT g.* FROM away_goals g WHERE g.used=0 AND g.expires>?
            AND EXISTS (SELECT 1 FROM ap_job_tasks t JOIN away_jobs j ON j.job=t.id
                WHERE t.memory_id=g.memory_id AND t.source_rev=g.source_rev
                  AND t.member=g.member AND t.state='done' AND t.invited=0 AND j.goals=1)
            AND NOT EXISTS (SELECT 1 FROM ap_action_drafts d WHERE d.kind='invite' AND d.source_room=g.room)
            AND NOT EXISTS (SELECT 1 FROM ap_job_tasks q WHERE q.room=g.room AND q.state IN ('queued','running'))
            ORDER BY g.id LIMIT 32""", (ctx.now,)).fetchall()
        for row in rows:
            member = row["member"]
            goal = evidence.refresh(ctx, row, [member])
            if (not goal or goal["phase"] != "personal" or goal["origin"]["host"]
                    or not evidence.published(ctx, row, goal["origin"]["members"])):
                continue
            due = goal["next_at"]
            if due is None or due >= goal["expires"]:
                continue
            if due > ctx.now:
                waits.append(due)
                continue
            if (self.ports.goals.signal(goal, now=ctx.now) != "all_lit"
                    or evidence.blocked(ctx, row["room"])):
                continue
            source = wire.source("agent_goal", goal=row["id"], ref=goal["origin"]["ref"],
                                 room=row["room"], rev=row["source_rev"])
            try:
                with ap_jobs.atomic(ctx.c):
                    self._autonomous(ctx, source, member, goal["origin"]["members"], "beacon")
            except Fault:
                continue
            ctx.c.execute("UPDATE away_goals SET used=1 WHERE room=?", (row["room"],))
            break
