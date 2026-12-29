"""Host-only bridges from AP1 actions to trusted workspace transactions."""
from contextlib import contextmanager
from hashlib import sha256
import json
import re
import sqlite3
import threading
import time
from types import SimpleNamespace

import ap_actions
import ap_feed
import ap_jobs
import ap_relations
import bonds
import character
import experiences
import member_context
import model_access
import public_rounds
from board import encode
from db_writes import require_one
from game_archive import ROOM_COLUMNS, read_room, repeated_controller
from game_catalog import eligible
from game_registry import GAMES
from live import model_for
from model_protocol import matches
from openai_model import ResponseInterrupted, checked_call
from streaming import ModelTimeout

_OPTIONS = {"wolf": {"win": ("屠边", "屠城"), "sheriff": (False, True)},
            "millions": {"no_repeat": (False, True), "random_leader": (False, True)}, "beacon": {}}


class AutomationChanged(ValueError):
    """The estimate visible when the owner confirmed no longer applies."""


def _positive(value):
    return type(value) is int and 0 < value < 2**63


def resolve(c, profiles, ref, audience, *, restoring=False, summary=None, damaged=()):
    """Authorize before returning a projection. Neither the client nor a stored quote is authoritative."""
    invalid = "共同经历已失效，请返回原局核对。"
    if (not isinstance(ref, dict) or set(ref) != {"memory_id", "rev"}
            or not all(_positive(n) for n in ref.values())):
        raise ValueError(invalid)
    item = bonds.get(c, ref["memory_id"])
    if item["rev"] != ref["rev"] or (item["source"], item["kind"]) != ("game", "event"):
        raise ValueError(invalid)
    if (not isinstance(audience, (list, tuple, set, frozenset))
            or any(not isinstance(a, str) or a not in item["witnesses"]
                   or a not in profiles or not restoring and profiles[a].get("enabled", True) is not True
                   for a in audience)):
        raise ValueError("当前成员无权使用这段共同经历。")
    origin = item["origin"]
    room = origin["room"]
    if restoring and room in damaged:
        # A quarantined backup cannot be restored. Check its saved feed proof
        # against the original memory and room header without reading broken data.
        header = c.execute("SELECT status,game_type FROM wolf_rooms WHERE id=?", (room,)).fetchone()
        if not header or header[0] != "ended":
            raise ValueError(invalid)
        return dict(ref=dict(ref), room=room, game_type=header[1], round=origin["round"],
                    body=item["body"], witnesses=item["witnesses"])
    outcome = summary(room) if summary else public_rounds.summary(c, profiles, room)
    fact = next((value for value in outcome["options"] if value["round"] == origin["round"]), None)
    if not fact or item["body"] != fact["body"] or item["witnesses"] != fact["witnesses"]:
        raise ValueError(invalid)
    return dict(ref=dict(ref), room=room, game_type=outcome["game_type"], **fact)


def initialize_receipts(c):
    # A forgotten memory must not become writable by replaying the old confirmation.
    # Store its numeric reference, never the text, witnesses, member names or seat list.
    c.execute("""CREATE TABLE IF NOT EXISTS ap_host_requests(
        request_id TEXT PRIMARY KEY NOT NULL, operation TEXT NOT NULL, fingerprint TEXT NOT NULL,
        room INTEGER UNIQUE REFERENCES wolf_rooms(id), memory INTEGER, rev INTEGER)""")


def _request_id(value):
    return isinstance(value, str) and re.fullmatch("[a-zA-Z0-9._:-]{1,128}", value)


def _digest(data):
    value = json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return sha256(value.encode("ascii")).hexdigest()


def _fingerprint(data):
    if not _request_id(data.get("request_id")):
        raise ValueError("请求编号无效，请刷新页面后重试。")
    return _digest(data)


def _bound(key, operation, digest, room, memory, rev):
    # Checkable even after forgetting, without retaining the request or its result text.
    return digest + "." + _digest([key, operation, digest, room, memory, rev])


def _checked_digest(row):
    value = row["fingerprint"]
    if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}\.[a-f0-9]{64}", value):
        digest = value[:64]
        if value == _bound(row["request_id"], row["operation"], digest, row["room"], row["memory"], row["rev"]):
            return digest
    raise ValueError("本机操作回执与结果不符。")


def replay(c, operation, data):
    if "request_id" not in data:
        return None  # Older forms use the natural key of the source or the current room.
    digest = _fingerprint(data)
    row = c.execute("SELECT * FROM ap_host_requests WHERE request_id=?", (data["request_id"],)).fetchone()
    if not row:
        return None
    if row["operation"] != operation or _checked_digest(row) != digest:
        raise ValueError("此请求编号已用于其他操作，请核对最新结果。")
    if operation == "game.new":
        return {"room": row["room"]}
    if operation == "bonds.forget":
        return dict(id=row["memory"], rev=row["rev"], deleted=True)
    record = bonds.get(c, row["memory"])
    agent = data.get("agent")
    if (record["rev"] != row["rev"] or agent not in record["witnesses"]
            or record["owner"] and record["owner"] != agent
            or any(data[k] != record[k] for k in ("id", "source", "origin", "kind", "peer") if k in data)):
        raise ValueError("这条记忆已变化，请刷新后查看。")
    if data.get("source") == "game" and operation == "bonds.save":
        room = record["origin"]["room"]
        record.update(experiences.game_headers(c, [room]).get(room, {}))
    return record


def remember(c, operation, data, *, room=None, memory=None, rev=None):
    if "request_id" in data:
        key = data["request_id"]
        stamp = _bound(key, operation, _fingerprint(data), room, memory, rev)
        require_one(c.execute("""INSERT INTO ap_host_requests(request_id,operation,fingerprint,room,memory,rev)
                                VALUES(?,?,?,?,?,?)""", (key, operation, stamp, room, memory, rev)))


def validate_receipts(c):
    cols = {r["name"]: r for r in c.execute("PRAGMA table_info(ap_host_requests)")}
    unique = [tuple(x["name"] for x in c.execute("SELECT name FROM pragma_index_info(?)", (index["name"],)))
              for index in c.execute("PRAGMA index_list(ap_host_requests)") if index["unique"] and not index["partial"]]
    foreign = {(r["from"], r["table"], r["to"]) for r in c.execute("PRAGMA foreign_key_list(ap_host_requests)")}
    if (not {"request_id", "operation", "fingerprint", "room", "memory", "rev"} <= cols.keys()
            or cols["request_id"]["pk"] != 1 or ("room",) not in unique
            or ("room", "wolf_rooms", "id") not in foreign):
        raise ValueError("本机操作回执结构不完整。")
    query = """SELECT r.*,g.id AS origin FROM ap_host_requests r
               LEFT JOIN wolf_rooms g ON r.room=g.id"""
    for row in c.execute(query):
        _checked_digest(row)
        op = row["operation"]
        if not _request_id(row["request_id"]):
            raise ValueError("本机操作回执无效。")
        if op == "game.new":
            valid = _positive(row["origin"]) and row["memory"] is None and row["rev"] is None
        else:
            valid = (op in ("bonds.save", "bonds.revise", "bonds.forget") and row["room"] is None
                     and _positive(row["memory"]) and _positive(row["rev"]))
        if not valid:
            raise ValueError("本机操作回执的来源无效。")


def _room(c, room):
    row = c.execute(f"SELECT {ROOM_COLUMNS} FROM wolf_rooms WHERE id=?", (room,)).fetchone()
    if row is None:
        raise ValueError("原局已不存在。")
    return read_room(row)


def _seating(players):
    return [dict(agent=p["agent"]) if p["agent"] is not None else
            "guest:" + p["peer"] if p.get("peer") else None for p in players]


class Context:
    """One snapshot per transaction. Only a local owner can create this object."""
    actor = "我"
    is_host = True

    def __init__(self, c, profiles, *, ws=None, restoring=False, damaged=()):
        self.c = c
        self.profiles = profiles
        self.ws = ws
        self.opened = None
        self.card_owner = None
        self.owner_history = False
        self.restoring = restoring
        self.damaged = damaged
        self.away = getattr(ws, "away", None)
        self.now = self.away.now() if self.away else int(time.time())
        self._summaries = {}

    def summary(self, room):
        # This cache never crosses a transaction or a model call. A page may
        # reference one verified room many times through posts and replies.
        if room not in self._summaries:
            if len(self._summaries) >= 64:
                self._summaries.clear()
            self._summaries[room] = public_rounds.summary(self.c, self.profiles, room)
        return self._summaries[room]

    def resolve(self, ref, audience):
        return resolve(self.c, self.profiles, ref, audience, restoring=self.restoring,
                       summary=self.summary, damaged=self.damaged)

    def auto_eligible(self, room):
        return self.summary(room)["automatic"]

    def candidates(self, request):
        payload = request.get("payload")
        ap_jobs.check(set(request) == {"action", "payload"} and isinstance(payload, dict)
                      and set(payload) == {"room"} and _positive(payload["room"]))
        room = payload["room"]
        try:
            outcome = self.summary(room)
        except ValueError:
            raise ap_jobs.Fault("stale") from None
        saved = {r[0] for r in self.c.execute("""SELECT origin_item FROM bond_memories
            WHERE source='game' AND kind='event' AND origin_id=?""", (room,))}
        items = []
        for option in outcome["options"]:
            ref = None
            if option["round"] in saved:
                event = bonds.game_event(self.c, {"room": room, "round": option["round"]})
                ap_jobs.check(event["body"] == option["body"] and event["witnesses"] == option["witnesses"], "stale")
                ref = dict(memory_id=event["id"], rev=event["rev"])
            items.append(dict(option, room=room, game_type=outcome["game_type"], early=outcome["early"],
                              status="ended", verified=True, ref=ref))
        return dict(ok=True, data=dict(options=items, automatic=outcome["automatic"]))

    def authorize_feed(self, data):
        """Only already-visible, committed entries with a live source get a reaction."""
        items = data["items"] if "items" in data else [data["post"], *data["comments"]]
        for item in items:
            if item["ref"]:
                fact = self.resolve(item["ref"], ())
                item.update(room=fact["room"], round=fact["round"], game_type=fact["game_type"],
                            committed=True, authorized=True, hidden=False, visibility="public")

    def card(self, member):
        profile = self.profiles.get(member)
        if not eligible(member, profile):
            return None
        # A transport swap does not revoke an already admitted role's public draft.
        return dict(rev=_digest(model_access.identity(profile)), emojis=ap_jobs.EMOJIS)

    def scope_revision(self, members):
        roles = {a: model_access.identity(self.profiles[a]) for a in members}
        revisions = self.away.role_versions(self.c, members) if self.away else None
        return _digest([roles, revisions] if revisions else roles)

    def directory(self):
        return member_context.directory(self.c, self.profiles)

    def relation_scope(self, c, actor):
        if actor != self.actor or actor != "我" or c is not self.c:
            raise PermissionError
        if self.card_owner is not None:
            return dict(view="card", members=tuple(m["id"] for m in self.directory()), audience=(self.card_owner,))
        members = tuple(self.profiles) if self.owner_history else tuple(m["id"] for m in self.directory())
        return dict(view="host", members=members, audience=())

    def relation_page(self, c, audience, **query):
        history = self.owner_history and query["kind"] == "rooms" and not audience and self.card_owner is None
        return experiences.relation_page(c, self.profiles, audience, resolve=self.resolve,
                                         owner_history=history, **query)

    def interview_ready(self, members):
        # A temporary loss of service blocks a new call, not the owner's
        # authorized read of an existing draft.
        return not any(model_access.unavailable(self.profiles[m]) for m in members)

    def can_interview(self, ref, host, members, question):
        if host is not None and host not in members:
            return False
        # No user-carried draft is a trusted excerpt from a member's private assessment.
        return not question or not self.c.execute("""
            SELECT 1 FROM bond_memories WHERE kind='impression'
            AND (body=? OR (length(body)>=4 AND instr(?,body)>0)) LIMIT 1""", (question, question)).fetchone()

    def latest_topic(self, c):
        return self.ws.room.latest(c)

    def open_topic(self, c, command):
        source = self.resolve(command["ref"], command["members"])
        payload = dict(source=source, members=command["members"], mode=command["mode"],
                       host=command["host"], guest=command["guest"], question=command["question"])
        result = self.ws.room.change("interview", transaction=c, interview=payload)
        self.opened = result["topic"]
        return result

    def muted(self, member):
        return self.c.execute("SELECT 1 FROM ap_feed_mutes WHERE member=?", (member,)).fetchone() is not None

    def _member(self, member):
        # Only an already-claimed job can bind this actor. A web request never supplies it.
        ctx = Context(self.c, self.profiles, ws=self.ws)
        ctx.actor = {"kind":"member", "id":member}
        ctx.audience = (member,)
        return ctx

    def propose(self, c, request):
        return ap_actions.handle(c, self._member(request["payload"]["member"]), request)

    def invite_games(self, member, ref):
        """An invitation may change the game. It may not add or impersonate a player."""
        fact = self.resolve(ref, [member])
        room = fact["room"]
        if not ap_actions.may_propose(self.c, self, member, room):
            return []
        if any(not eligible(m, self.profiles.get(m)) or self.muted(m) for m in fact["witnesses"]):
            return []
        # The validated room header includes human seats without naming a visitor.
        size = self.c.execute("SELECT size FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0]
        return [g.key for g in GAMES.values() if size in g.sizes]

    def offer(self, member, ref):
        return ap_actions.pending_offer(self.c, self._member(member), ref)

    def decline(self, c, member, ref, offer, job_id):
        request = dict(action="invite.decline", request_id=f"ap-decline:{job_id}", ref=ref,
                       expected_rev=offer["rev"], payload=dict(id=offer["id"]))
        return ap_actions.handle(c, self._member(member), request)

    def original_table(self, ref):
        fact = self.resolve(ref, ())
        t = _room(self.c, fact["room"])
        settings = {k: getattr(t, k) for k in _OPTIONS[fact["game_type"]] if hasattr(t, k)}
        return dict(host=any(p["agent"] is None and not p.get("peer") for p in t.players),
                    guests=sum(bool(p.get("peer")) for p in t.players), options=settings)

    def game_rules(self, game_type):
        return dict(sizes=GAMES[game_type].sizes, options=_OPTIONS[game_type],
                    players=[m for m, profile in self.profiles.items() if eligible(m, profile)])

    def guest_ready(self, key):
        return self.ws.online.guest_ready(key)

    def lobby(self):
        table = self.ws.games.table
        active = table is not None and table.status != "ended" and not repeated_controller(table)
        return dict(current=self.ws.games.id, active=active,
                    online_guests=sum(self.guest_ready(k) for k in self.ws.online.members))

    def room_matches(self, c, room_id):
        t = _room(c, room_id)
        selection = self.new_game
        return (t.status == "playing" and t.game_type == selection["game_type"]
                and _seating(t.players) == selection["seats"]
                and all(getattr(t, k, None) == v for k, v in selection["options"].items()))

    def seating(self, data, players):
        """Use only seats the game service has already admitted on this connection."""
        kind = data.get("game_type", "wolf")
        options = {k: data[k] for k in _OPTIONS[kind] if k in data}
        seats = _seating(players)
        self.new_game = dict(current=data["current"], game_type=kind, options=options, seats=seats)
        self.confirmed_config = dict(game_type=kind, options=options, host=None in seats,
                                     guests=sum(isinstance(s, str) for s in seats),
                                     members=[s["agent"] for s in seats if isinstance(s, dict)])


def _tool(plan):
    fields = {"body": dict(type="string", maxLength=240),
              "emoji": dict(type="string", enum=plan["emojis"])}
    if plan["may_invite"]:
        fields["invite"] = dict(type="boolean")
        if "invite_games" in plan:
            fields["invite_game"] = dict(type="string", enum=plan["invite_games"])
    if "offer" in plan:
        fields["decline"] = dict(type="boolean")
    return dict(name="share", description="提交一条本局公开感想，留空表示不发言。",
                parameters=dict(type="object", properties=fields, required=[], additionalProperties=False))


class Afterparty:
    def __init__(self, ws):
        self.ws = ws
        self.revision = 0
        self.worker = None
        self._notified = False
        self._wake = threading.Event()
        self._stopped = False
        self._cancel = None
        self.failure = None
        with ws.lock, ws.conn() as c:
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("BEGIN IMMEDIATE")
            initialize_receipts(c)
            ap_feed.initialize(c)
            ap_actions.initialize(c)

    def resolve(self, c, ref, audience):
        return resolve(c, self.ws.config(), ref, audience)

    def replay_game(self, c, data):
        return replay(c, "game.new", data)

    def _invite(self, c, data, seats):
        ctx = Context(c, self.ws.config(), ws=self.ws)
        ctx.seating(data, seats)
        return c, ctx, data["invite"]["id"], data["invite"]["rev"], data["request_id"]

    def check_game(self, c, data, seats):
        if "invite" not in data:
            return
        key = data.get("request_id")
        if (not _request_id(key) or key.startswith(("ap-s2:", "ap-decline:"))
                or c.execute("SELECT 1 FROM ap_feed_requests WHERE request_id=?", (key,)).fetchone()):
            raise ValueError("邀约操作编号无效或已使用，请刷新后重试。")
        if ap_actions.preflight(*self._invite(c, data, seats)) is not None:
            raise ValueError("这份邀约已开局，请刷新后返回牌桌。")

    def record_game(self, c, data, seats, new_room_id):
        if "invite" in data:
            ap_actions.consume(*self._invite(c, data, seats), new_room_id)
            if extension := getattr(self.ws, "ab6", None):
                extension.bind(c, data["invite"], new_room_id)
        remember(c, "game.new", data, room=new_room_id)

    def on_ended(self, c, room_id):
        ap_feed.on_ended(c, room_id)
        if extension := getattr(self.ws, "ab6", None):
            extension.settle(c, room_id)
        if away := getattr(self.ws, "away", None):
            away.on_ended(Context(c, self.ws.config(), ws=self.ws), room_id)

    def change_memory(self, c, data):
        """Run in the same transaction as the user's edit. Cancel live previews after commit."""
        operation = "bonds." + str(data.get("action"))
        prior = replay(c, operation, data)
        if prior is not None:
            return prior, set(), False
        removed = set()
        old_ref = None
        if data.get("action") in ("revise", "forget") and _positive(data.get("id")):
            old = bonds.get(c, data["id"])
            removed.add(old["id"])
            if (old["kind"], old["source"]) == ("event", "game"):
                old_ref = {"memory_id": old["id"], "rev": old["rev"]}
                removed.update(m["id"] for m in bonds.for_source(c, "game", old["origin"]))
        game_event = (data.get("action"), data.get("source"), data.get("kind")) == ("save", "game", "event")
        if game_event:
            already_saved = any(m["kind"] == "event" for m in bonds.for_source(c, "game", data.get("origin")))
        payload = {k: v for k, v in data.items() if k != "request_id"}
        if game_event and "automation_rev" in payload:
            revision = payload.pop("automation_rev")
            if not _positive(revision) or revision != ap_jobs.config(c)["rev"]:
                raise AutomationChanged("自动互动设置已变化，请核对用量后再记下。")
        team = self.ws.config()
        result = experiences.change(c, team, payload)
        scheduled = False
        if old_ref:
            ap_feed.on_revoked(c, old_ref)
            if away := getattr(self.ws, "away", None):
                away.revoked(c, old_ref)
        if game_event and not already_saved:
            ref = {"memory_id": result["id"], "rev": result["rev"]}
            receipt = ap_feed.on_confirmed(c, Context(c, team, ws=self.ws), ref)
            if not receipt["ok"]:
                raise ValueError("无法确认本局来源，请刷新后重新选择。")
            scheduled = receipt["data"]["scheduled"]
        remember(c, operation, data, memory=result["id"], rev=result["rev"])
        return result, removed, scheduled

    @contextmanager
    def transaction(self, writing=True, *, background=False):
        # A competing writer must not stall the whole workspace for the
        # connection's default timeout. Retry only entry, never a yielded body.
        deadline = time.monotonic() + 4
        while True:
            begun = False
            try:
                with self.ws.lock, self.ws.conn() as c:
                    c.execute("PRAGMA foreign_keys=ON")
                    if background:
                        c.execute("PRAGMA busy_timeout=80")
                    c.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
                    begun = True
                    yield c, Context(c, self.ws.config(), ws=self.ws)
                return
            except sqlite3.OperationalError as exc:
                if (begun or not background or time.monotonic() >= deadline
                        or ap_jobs.error(exc)["error"]["code"] != "busy"):
                    raise
                time.sleep(.04)

    def handle(self, request):
        action = request.get("action") if isinstance(request, dict) else None
        if not isinstance(action, str):
            return ap_jobs.error(ap_jobs.Fault("invalid"))
        if action == "candidate.list":
            try:
                with self.transaction(False) as (_, ctx):
                    return ctx.candidates(request)
            except (ValueError, OSError, sqlite3.Error) as exc:
                return ap_jobs.error(exc)
        if action in ap_feed.READS | ap_feed.WRITES:
            service = ap_feed
        elif action in ap_actions.READS | ap_actions.WRITES:
            service = ap_actions
        elif action in ("album.list","album.detail","relation.overview","relation.timeline"):
            service = ap_relations
        else:
            return ap_jobs.error(ap_jobs.Fault("invalid"))
        writing = action in ap_feed.WRITES or action in ap_actions.WRITES
        try:
            with self.transaction(writing) as (c, ctx):
                if writing:
                    key = request.get("request_id")
                    ap_jobs.check(_request_id(key) and not key.startswith(("ap-s2:", "ap-decline:")))
                    if service is ap_feed:
                        prior = c.execute("SELECT 1 FROM ap_action_requests WHERE request_key=?",
                                          (ap_actions.request_key(key),)).fetchone()
                    else:
                        prior = c.execute("SELECT 1 FROM ap_feed_requests WHERE request_id=?", (key,)).fetchone()
                    ap_jobs.check(not prior, "duplicate")
                ctx.owner_history = action in ("album.list", "album.detail")
                if action.startswith("relation.") and "card_owner" in request:
                    request = dict(request)
                    holder = request.pop("card_owner")
                    ap_jobs.check(isinstance(holder, str) and isinstance(request.get("payload"), dict)
                                  and request["payload"].get("owner") == holder
                                  and any(m["id"] == holder for m in ctx.directory()), "forbidden")
                    ctx.card_owner = holder
                # AP1 action replays intentionally project the original view
                # without adding a replayed flag. They cannot grant a new opportunity.
                repeated = writing and service is ap_actions and c.execute(
                    "SELECT 1 FROM ap_action_requests WHERE request_key=?", (ap_actions.request_key(key),)).fetchone()
                result = service.handle(c, ctx, request)
                if not result["ok"]:
                    c.rollback()
                    return result
                if (action == "invite.revoke" and getattr(self.ws, "ab6", None)
                        and not result["data"].get("replayed")):
                    from ab6_games import revoke
                    revoke(c, result["data"]["id"])
                if writing and ctx.away and not repeated and not result["data"].get("replayed"):
                    ctx.away.upstream(ctx, action, result["data"], request.get("payload", {}))
                if action.startswith("invite.") and ctx.away and ctx.away.ready:
                    ctx.away.project_invites(ctx, result["data"])
                if action in ("feed.list", "feed.detail"):
                    ctx.authorize_feed(result["data"])
                if action == "automation.status" and self.failure:
                    result["data"]["warning"] = self.failure
            if ctx.opened is not None:
                self.ws.room.after_interview(ctx.opened)
            if writing and not repeated and not result["data"].get("replayed"):
                with self.ws.lock:
                    self.revision += 1
                if action.startswith("automation.") or action in ("feed.delete", "feed.hide", "feed.mute"):
                    self.cancel_invalid()
                if action in ("automation.resume", "automation.configure", "feed.post", "feed.reply") or getattr(ctx, "wake_away", False):
                    self.notify()
            return result
        except (ValueError, OSError, sqlite3.Error) as exc:
            return ap_jobs.error(exc)

    def cancel_invalid(self):
        with self.ws.lock:
            if not self._cancel:
                return
            job, cancel = self._cancel
            with self.ws.conn() as c:
                table = "away_attempts" if job < 0 else "ap_job_tasks"
                if not c.execute(f"SELECT 1 FROM {table} WHERE id=? AND state='running'", (abs(job),)).fetchone():
                    cancel.set()

    def shutdown(self):
        with self.ws.lock:
            self._stopped = True
            self._wake.set()
            if self._cancel:
                self._cancel[1].set()
            worker = self.worker
        if worker and worker is not threading.current_thread():
            worker.join(ap_jobs.TIMEOUT + 10)

    def notify(self):
        """Coalesce committed events. Never run the adapter from a read or startup."""
        with self.ws.lock:
            if self._stopped:
                return
            self._notified = True
            self._wake.set()
            if self.worker is None:
                try:
                    self.worker = threading.Thread(target=self._run, name="afterparty", daemon=True)
                    self.worker.start()
                except (OSError, RuntimeError):
                    # The caller has already committed. Keep the queue and its
                    # receipts intact, and let a later owner action wake it.
                    self.worker = None
                    self._notified = False
                    self.failure = "自动互动未能启动，未发出请求。请在设置中暂停后继续。"
                else:
                    self.failure = None

    def _run(self):
        unsettled = False
        try:
            while True:
                with self.ws.lock:
                    if self._stopped:
                        return
                    self._notified = False
                    self._wake.clear()
                response = ap_jobs.step(lambda: self.transaction(background=True), self._generate)
                if "opening" in response:
                    self.ws.away.auto_open(response["opening"])
                delay = response.get("wait")
                with self.ws.lock:
                    self._cancel = None
                    code = response.get("error", {}).get("code")
                    if response.get("unsettled"):
                        unsettled = True
                        self.failure = "自动互动用量未能确认，请核对本局用量。该请求不会自动重发。"
                        self.revision += 1
                        return
                    if code == "internal":
                        self.failure = "自动互动未完成，请核对设置和本局用量。"
                        self.revision += 1
                        return
                    state = response.get("data", {}).get("state")
                    progress = response.get("advanced") or state in ("done", "silent", "uncertain", "failed", "discarded")
                    if progress:
                        self.revision += 1
                    if not self._notified and not progress and delay is None:
                        return
                if delay is not None and not progress:
                    self._wake.wait(max(1, delay))
        finally:
            with self.ws.lock:
                self.worker = None
                self._cancel = None
                if unsettled:
                    self._notified = False
                elif self._notified:
                    self.notify()

    def _generate(self, plan, on_usage):
        """Prepare just one public card. Reserve and settle in separate transactions."""
        if "gathering" in plan:
            return self.ws.away.generate(plan, on_usage, model_for)
        agent = plan["member"]
        with self.ws.lock:
            if self._stopped:
                raise TimeoutError
            profile = dict(plan["_pinned"] if "_pinned" in plan else self.ws.config()[agent])
            # Accept a still-exact full snapshot from a pre-upgrade in-process plan as well.
            if plan["card_rev"] not in (_digest(model_access.identity(profile)), _digest(profile)):
                raise ValueError("成员已变更")
            cancel = threading.Event()
            self._cancel = plan["job_id"], cancel
        profile["timeout"] = min(profile.get("timeout", 120), plan["timeout_seconds"])
        model = model_for(SimpleNamespace(me=agent, team={agent: profile}))
        model.cancel, model.on_usage, model.on_text = cancel, on_usage, lambda _: None
        tool = plan["away"]["tool"] if "away" in plan else _tool(plan)
        # Another process may have revoked an authorization during adapter setup.
        with self.transaction(False) as (c, ctx):
            scope = ap_jobs.before_dispatch(c, ctx, plan)
            prepared = member_context.prepare(c, ctx.profiles, agent, scope, scene="social",
                                              restricted=True, impressions=False)
            data = dict(kind=plan["kind"], fact=plan["fact"], may_invite=plan["may_invite"])
            if "invite_games" in plan:
                data["invite_games"] = {k:GAMES[k].name for k in plan["invite_games"]}
            if "offer" in plan:
                data["offer"] = {"game_type": plan["offer"]["game_type"]}
            if "parent" in plan:
                parent = plan["parent"]
                author = parent["author"]
                data["parent"] = dict(body=parent["body"], author=(
                    "房主" if author == "我" else ctx.profiles[author]["name"]))
            identity = character.with_voice(prepared.identity, ctx.profiles[agent], plan["kind"],
                                            data.get("parent", {}).get("body", ""))
        policy = plan["instructions"]
        if "away" in plan:
            policy += "\n"+plan["away"]["instructions"]
        messages = [dict(role="system", content=policy+"\n"+identity),
                    dict(role="user", content=encode(data))]

        def verify():
            if cancel.is_set():
                raise TimeoutError
            with self.transaction(False, background=True) as (c, ctx):
                # Re-read the ticket, source, participants and their card revisions.
                ap_jobs.check(ap_jobs.before_dispatch(c, ctx, plan) == scope
                              and member_context.current(c, ctx.profiles, prepared, scope,
                                                         restricted=True, impressions=False), "stale")

        try:
            answer = checked_call(model, messages, [tool], verify)
        except (ModelTimeout, ResponseInterrupted) as exc:
            raise TimeoutError from exc
        if (not isinstance(answer, dict) or answer.get("name") != "share"
                or not matches(answer.get("arguments"), tool["parameters"])):
            raise ValueError("动态提案无效")
        if "away" in plan:
            return self.ws.away.ports.actions.compile_share(answer["arguments"], plan["away"]["permit"])
        return answer["arguments"]
