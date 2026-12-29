"""Local-owner AB6 transport, narrowly scoped ports and transaction boundaries."""
from copy import deepcopy
from importlib import import_module
import logging
from pathlib import Path
import sqlite3
import threading
import time
from types import SimpleNamespace
import uuid

import ab6_campaign
import ab6_chemistry
import ab6_games
import ab6_members
import ab6_store
import ap_host
import model_access
from ab6_contract import Fault, WRITES, fail, ok, validated

DOMAINS = ("pledges", "campaign_album", "relationship_story", "member_home", "chemistry")
ROOT = Path(__file__).resolve().parent
log = logging.getLogger(__name__)


def assets():
    """Only inject a pair of static resources if both are installed for this workspace."""
    for domain in (*DOMAINS, "ab6_host"):
        if domain != "ab6_host" and not (ROOT / (domain + ".py")).is_file():
            continue
        paths = [ROOT / "web" / (domain + suffix) for suffix in (".js", ".css")]
        if all(p.is_file() and p.resolve() == p for p in paths):
            yield domain


def _installed():
    modules = {}
    required = {"pledges": ("bind", "settle"), "campaign_album": ("normalize", "verify"),
                "chemistry": ("complete",)}
    for name in DOMAINS:
        path = ROOT / (name + ".py")
        if path.is_file() and path.resolve() == path:
            try:
                module = import_module(name)
                exports = ("handle", *required.get(name, ()))
                if Path(module.__file__).resolve() != path or not all(callable(getattr(module, k)) for k in exports):
                    raise ImportError
                modules[name] = module
            except Exception:
                # Each optional module is an independent load boundary.
                log.warning("Optional workspace component %s could not be loaded", name)
    return modules


def _ports(ap, holder=None, audience=()):
    return SimpleNamespace(actor="我", now=ap.now, card_owner=holder, audience=audience,
                           directory=lambda: ab6_members.directory(ap))


def _pledges(ctx, service):
    ctx.pledge = service.pledge
    ctx.pledges = service.pledges
    ctx.pledge_options = service.pledge_options
    ctx.pledge_source = service.pledge_source
    ctx.prefill_pledge = service.prefill_pledge
    if service.command:
        ctx.create_pledge = service.create_pledge
        ctx.cancel_pledge = service.cancel_pledge


def _campaigns(ctx, service):
    ctx.campaign_events = service.campaign_events
    if ctx.audience:
        ctx.campaign = service.summary_source
    else:
        ctx.campaign_candidates = service.campaign_candidates
        ctx.campaign = service.campaign
    if service.command:
        ctx.confirm_campaign = service.confirm_campaign
        ctx.forget_campaign = service.forget_campaign


def _unwrap(response):
    if not isinstance(response, dict) or response.get("ok") is not True:
        code = response.get("error", {}).get("code") if isinstance(response, dict) else "unavailable"
        raise Fault(code)
    if response.keys() != {"ok", "data"} or not isinstance(response["data"], dict):
        raise Fault("unavailable")
    return response["data"]


class Host:
    def __init__(self, ws):
        self.ws = ws
        self.features = _installed()
        self.cards = {}
        self.scanning = threading.Lock()
        self.workers = ab6_chemistry.Workers(self)
        self.directory_epoch = uuid.uuid4().hex
        self.private_edits = 0
        with ws.conn() as c:
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("BEGIN IMMEDIATE")
            ab6_store.initialize(c)
            if "pledges" in self.features:
                pending = c.execute("""SELECT p.* FROM ab6_pledges p JOIN wolf_rooms r ON p.room=r.id
                                    WHERE p.status='bound' AND r.status='ended'""").fetchall()
                for row in pending:
                    try:
                        self._settle(c, row)
                    except ValueError:
                        log.warning("An unavailable pledge remains hidden")

    @staticmethod
    def profile_version(profiles, members):
        return ap_host._digest({a: model_access.identity(profiles[a]) for a in members})

    def view_version(self, *, card=False):
        """Opaque invalidation signal only. Never authorizes a read or alters a domain DTO."""
        games = self.ws.games
        revision = self.ws.afterparty.revision - (0 if card else self.private_edits)
        return ab6_store.digest([self.directory_epoch, revision, games.id, getattr(games.table, "status", None)])

    def _card_authority(self, profiles, member):
        enabled = sorted(k for k, role in profiles.items() if role.get("enabled", True))
        return ab6_store.digest([self.profile_version(profiles, (member,)), enabled])

    def refresh_authority(self):
        """Run after a local save under the workspace lock, even on transient revocation."""
        self.directory_epoch = uuid.uuid4().hex
        if not self.cards and not self.workers.state:
            return
        try:
            profiles = self.ws.config()
        except (ValueError, OSError):
            profiles = {}
        self._prune_cards(profiles)
        if self.workers.state and not self.workers.current(profiles):
            self.workers.invalidate()

    def _prune_cards(self, profiles):
        for token, (member, grant, expires) in list(self.cards.items()):
            if (expires <= time.monotonic() or member not in profiles
                    or grant.authority != self._card_authority(profiles, member)):
                del self.cards[token]

    def card_pass(self, member, profiles):
        """Mint only in the actual card read, never in an AB6 command or a directory query."""
        now = time.monotonic()
        stamp = self._card_authority(profiles, member)
        for token, (owner, grant, expires) in list(self.cards.items()):
            if expires <= now or owner == member and stamp != grant.authority:
                del self.cards[token]
            elif owner == member:
                return token
        if len(self.cards) >= 64:
            del self.cards[next(iter(self.cards))]
        token = uuid.uuid4().hex
        self.cards[token] = member, ab6_members.CardScope(stamp, token), now + 300
        return token

    def _holder(self, ap, token, domain):
        if token is None:
            return None
        if domain != "relationship_story" or not isinstance(token, str) or token not in self.cards:
            raise Fault("forbidden")
        member, grant, expires = self.cards[token]
        if (time.monotonic() >= expires or not ap.profiles.get(member, {}).get("enabled", True)
                or member not in ap.profiles or grant.authority != self._card_authority(ap.profiles, member)):
            del self.cards[token]
            raise Fault("forbidden")
        return member

    def _summary(self, ap, domain, member, limit=3):
        if domain not in ("pledges", "campaign_album", "relationship_story") or member not in ap.profiles:
            raise Fault("forbidden")
        module = self.features.get(domain)
        if module is None or not ap.profiles[member].get("enabled", True):
            return None
        ctx = _ports(ap, audience=(member,))
        if domain == "pledges":
            ctx.pledges = ab6_games.Pledges(ap, ctx.audience).pledges
        elif domain == "campaign_album":
            _campaigns(ctx, ab6_campaign.Campaigns(ap, module, ctx.audience))
        else:
            ctx.companions = ab6_members.Members(ap).companions
        try:
            items = module.public_summary(ctx, member, limit=limit)
            return items[:limit] if isinstance(items, list) else None
        except Exception:
            # No module error text or exception payload may reach another component.
            log.warning("Optional workspace summary %s unavailable", domain)
            return None

    def _readback(self, ap, domain, command, target, rev):
        if domain == "pledges":
            return ab6_games.Pledges(ap).pledge(int(target))
        if domain == "campaign_album":
            if command["action"] == "campaign_album.forget":
                return dict(id=int(target), rev=rev, deleted=True)
            return ab6_campaign.Campaigns(ap, self.features[domain]).saved(int(target))
        if self.workers.state.get("round_id") != target:
            raise Fault("stale")
        poll = dict(action="chemistry.poll", payload=dict(round_id=target))
        return self._execute(ap, domain, poll, None)[0]

    def _execute(self, ap, domain, command, holder, relation=None, grant=None):
        module = self.features[domain]
        writing = command["action"] in WRITES
        ctx = _ports(ap, holder, (holder,) if holder else ())
        change = None
        if domain == "pledges":
            service = ab6_games.Pledges(ap, command=command if writing else None)
            _pledges(ctx, service)
        elif domain == "campaign_album":
            service = ab6_campaign.Campaigns(ap, module, command=command if writing else None)
            _campaigns(ctx, service)
        elif domain == "relationship_story":
            members = ab6_members.Members(ap, holder, grant)
            ctx.relationship, ctx.timeline, ctx.companions = members.relationship, members.timeline, members.companions
        elif domain == "member_home":
            members = ab6_members.Members(ap)
            ctx.activity, ctx.games = members.activity, members.games
            ctx.summary = lambda domain, member, limit=3: self._summary(ap, domain, member, limit)
        elif domain == "chemistry":
            if (self.workers.state and not self.workers.current(ap.profiles)
                    and command["action"] not in ("chemistry.cancel", "chemistry.catalog", "chemistry.start")):
                raise Fault("stale")
            change = ab6_chemistry.RoundChange(self.workers, ap, command)
            change.expose(ctx)
        response = module.handle(ctx, command)
        if domain == "relationship_story":
            # A second workspace may have revoked the audience while we
            # were reading. Retire the pass even if this response failed.
            fresh = self.ws.config()
            if ap.profiles != fresh:
                self._prune_cards(fresh)
                if grant is not None and not any(g is grant for _, g, _ in self.cards.values()):
                    raise Fault("forbidden")
                raise Fault("conflict")
        data = _unwrap(response)
        if domain == "relationship_story" and relation is not None:
            # Compute in this very read transaction. An AP revision in another
            # workspace process cannot update our in-memory notification counter.
            args = command["payload"]
            stamp = members.revision(args["owner"], args["peer"])
            if relation.get("expected") not in (None, stamp):
                raise Fault("conflict")
            relation["version"] = stamp
        if change:
            change.check(data)
        if not writing:
            return data, None
        if domain == "pledges":
            if not service.changed or data != service.pledge(service.changed):
                raise Fault("storage")
            target, rev = service.changed, data["rev"]
        elif domain == "campaign_album" and command["action"] == "campaign_album.confirm":
            if service.confirmed is None or data != service.saved(service.confirmed):
                raise Fault("stale")
            target, rev = service.confirmed, data["ref"]["rev"]
        elif domain == "campaign_album":
            if data != service.forgotten:
                raise Fault("storage")
            target, rev = data["id"], data["rev"]
        else:
            target, rev = data["round_id"], data["rev"]
        ab6_store.remember(ap.c, command, target, rev)
        if ap.profiles != self.ws.config():
            raise Fault("stale")
        if command["action"] == "campaign_album.confirm" and data != service.saved(target):
            raise Fault("stale")
        return data, change

    def _candidates(self, command):
        # Discovery may open many independent saves. It never holds the global
        # workspace lock. The album port rechecks the page in a final snapshot.
        if not self.scanning.acquire(blocking=False):
            raise Fault("busy")
        try:
            with self.ws.conn() as c:
                c.execute("PRAGMA query_only=ON")
                ap = ap_host.Context(c, self.ws.config(), ws=self.ws)
                data, _ = self._execute(ap, "campaign_album", command, None)
                if self.ws.config() != ap.profiles:
                    raise Fault("stale")
                return ok(data)
        finally:
            self.scanning.release()

    def handle(self, request, *, card_pass=None, relation=None):
        try:
            command = validated(request)
            domain = command["action"].split(".")[0]
            if relation is not None and relation.get("expected") is not None and domain != "relationship_story":
                raise Fault()
            if domain not in self.features:
                raise Fault("unavailable")
            if command["action"] == "campaign_album.candidates" and card_pass is None:
                return self._candidates(command)
            writing = command["action"] in WRITES
            with self.ws.lock:
                if domain == "chemistry":
                    self.workers.flush()
                    if self.workers.pending and writing and command["action"] != "chemistry.cancel":
                        raise Fault("busy")
                with self.ws.afterparty.transaction(writing) as (c, ap):
                    holder = self._holder(ap, card_pass, domain)
                    receipt = ab6_store.replay(c, command) if writing else None
                    if receipt:
                        return ok(self._readback(ap, domain, command, *receipt))
                    read_version = None if relation is None else {"expected": relation.get("expected")}
                    grant = self.cards[card_pass][1] if holder is not None else None
                    data, change = self._execute(ap, domain, command, holder, read_version, grant)
                    if holder is not None:
                        # A proof can expire during a slow history read.
                        self._holder(ap, card_pass, domain)
                if read_version and "version" in read_version:
                    relation["version"] = read_version["version"]
                if change:
                    change.publish()
                if writing and domain != "chemistry":
                    self.ws.afterparty.revision += 1
                    if command["action"] == "campaign_album.forget":
                        self.ws.invalidate_memories({data["id"]})
                    elif command["action"] == "campaign_album.confirm":
                        # The board and the archive commit independently. A save
                        # that changed during COMMIT cannot authorize the reply.
                        with self.ws.conn() as check:
                            check.execute("BEGIN IMMEDIATE")
                            current = ap_host.Context(check, self.ws.config(), ws=self.ws)
                            service = ab6_campaign.Campaigns(current, self.features[domain])
                            accepted = service.check_confirmation(data, command)
                        if not accepted:
                            self.ws.invalidate_memories({data["ref"]["memory_id"]})
                            raise Fault("stale")
                return ok(data)
        except Fault as exc:
            return fail(exc.code)
        except PermissionError:
            return fail("forbidden")
        except sqlite3.Error as exc:
            return fail("busy" if "locked" in str(exc).lower() else "storage")
        except (ValueError, OSError, TypeError, KeyError, OverflowError, RecursionError):
            return fail("unavailable")
        except Exception:
            # No component failure may abort the HTTP connection or send its
            # raw exception (possibly containing a private result) to a client.
            log.warning("Optional workspace command failed")
            return fail("unavailable")

    def complete(self, c, profiles, job, answer, error):
        ap = ap_host.Context(c, profiles, ws=self.ws)
        ctx = _ports(ap)
        ctx.chemistry = deepcopy(self.workers.state)
        cancelled = None

        def cancel(round_id):
            nonlocal cancelled
            if round_id != job.round_id or round_id != self.workers.state.get("round_id"):
                raise Fault("stale")
            # Publish only when the receipt transaction successfully commits.
            cancelled = round_id

        ctx.cancel = cancel
        ctx.usage = lambda key: ab6_chemistry._usage(c, key)
        self.features["chemistry"].complete(ctx, job.round_id, job.member, job.attempt, answer, error)
        return ctx.chemistry, cancelled

    def bind(self, c, ticket, room):
        row = c.execute("SELECT * FROM ab6_pledges WHERE invite=?", (ticket["id"],)).fetchone()
        if row:
            ap = ap_host.Context(c, self.ws.config(), ws=self.ws)
            ab6_games.bind(ap, self.features.get("pledges"), _ports(ap), row, ticket, room)

    def _settle(self, c, row):
        ap = ap_host.Context(c, self.ws.config(), ws=self.ws)
        ab6_games.settle(ap, self.features.get("pledges"), _ports(ap), row)

    def settle(self, c, room):
        row = c.execute("SELECT * FROM ab6_pledges WHERE room=? AND status='bound'", (room,)).fetchone()
        if row:
            self._settle(c, row)
