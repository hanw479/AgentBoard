"""Workspace-only projections. Filter at the AP1 evidence boundary before counting or paging."""
from copy import copy
import json
import re

from ab6_contract import Fault, positive
from ab6_store import digest
import ap_feed
import experiences
from game_catalog import eligible


def directory(ap):
    return [dict(row, eligible=eligible(row["id"], ap.profiles[row["id"]])) for row in ap.directory()]


def _before(cursor, scope, limit):
    if not positive(limit) or limit > 20:
        raise Fault("limit")
    if cursor is None:
        return None
    if not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048:
        raise Fault()
    try:
        value = json.loads(cursor)
    except (ValueError, RecursionError):
        raise Fault() from None
    if not isinstance(value, list) or len(value) < 2 or value[0] != digest(scope):
        raise Fault()
    key = value[1:]
    if scope[0] in ("timeline", "archives"):
        width = 3 if scope[0] == "timeline" else 2
        if len(key) != width or type(key[0]) is not int or not 0 <= key[0] < 2**53:
            raise Fault()
        if scope[0] == "archives":
            if not isinstance(key[1], str) or not re.fullmatch("[0-9a-f]{32}", key[1]):
                raise Fault()
        elif not positive(key[1]) or not isinstance(key[2], str) or not re.fullmatch("[a-f0-9]{64}", key[2]):
            raise Fault()
    elif len(key) != 1 or not positive(key[0]):
        raise Fault()
    return tuple(key)


def _next(scope, key):
    return json.dumps([digest(scope), *key], separators=(",", ":"))


def page(rows, key, cursor, limit, *scope):
    """Descending stable keys. Advance only on a verified item and one visible lookahead."""
    before = _before(cursor, scope, limit)
    items = []
    for value in rows(before):
        if len(items) == limit:
            return dict(items=items, next_cursor=_next(scope, key(items[-1])))
        items.append(value)
    return dict(items=items, next_cursor=None)


class CardScope:
    """Short-lived monotonicity checks, discarded with the host's card pass.

    A fresh cursor cannot prove that an external writer respected AP1's
    revision and creation-time invariants. Retain no bodies or raw ratings.
    """
    def __init__(self, authority, token):
        self.authority = authority
        self.epoch = digest(["relationship_story", token])
        self._seen = {}

    def accepts(self, row):
        ref = row["memory_ref"]
        key, rev = ref["memory_id"], ref["rev"]
        identity = digest([row["owner"], row["peer"], row["at"], row.get("ref", {}).get("memory_id")])
        signs = digest(row["tags"])
        prior = self._seen.get(key)
        if prior is not None:
            version, origin, tags = prior
            if rev < version or identity != origin or rev == version and tags != signs:
                return False
        self._seen[key] = rev, identity, signs
        return True


class Members:
    def __init__(self, ap, holder=None, grant=None):
        self.ap, self.holder, self.grant = ap, holder, grant
        self.audience = (holder,) if holder else ()
        self._directions = {}  # Used only within this AP1 read transaction.
        self._versions = {}
        self.enabled = {k for k, v in ap.profiles.items() if v.get("enabled", True)}

    def _scan(self, owner, peer, visit=None):
        """Read only authorized events. Count a room once, and keep at most two
        observations per axis, never a body or a full history in the cache.
        """
        if owner not in self.enabled or peer not in self.enabled:
            raise Fault("forbidden")
        if owner == peer:
            raise Fault()
        first, second = sorted((owner, peer))
        if visit is None and (first, second) in self._versions:
            return self._versions[first, second]
        source, target = (second, first) if self.holder == second else (first, second)
        rows = experiences.relation_evidence(
            self.ap.c, self.ap.profiles, self.audience, owner=source, peer=target,
            private_owner=source if self.holder == source else None, resolve=self.ap.resolve)
        version = digest(["relationship_story", self.holder, first, second,
                          self.grant.epoch if self.grant is not None else None])
        consistent = True
        rooms, notes, counts = set(), [], {}
        for row in rows:
            version = digest([version, row])
            if row.get("kind") == "impression":
                if source != self.holder or (row["owner"], row["peer"]) != (source, target):
                    raise Fault("forbidden")
                if self.grant is not None and not self.grant.accepts(row):
                    # Finish verifying independent rows even for a rejected projection.
                    consistent = False
                    continue
                if any(counts.get(tag, 0) < 2 for tag in row["tags"]):
                    notes.append(row)
                    for tag in row["tags"]:
                        counts[tag] = counts.get(tag, 0) + 1
                if owner != source:
                    continue  # The reverse timeline never borrows private labels.
            else:
                rooms.add(row["room"])
            if visit is not None:
                visit(row)
        if not consistent:
            raise Fault("conflict")
        self._directions[source, target] = dict(shared_games=len(rooms), impressions=notes)
        self._directions[target, source] = dict(shared_games=len(rooms), impressions=[])
        self._versions[first, second] = version
        return version

    def relationship(self, owner, peer):
        self._scan(owner, peer)
        return self._directions[owner, peer]

    def revision(self, owner, peer):
        return self._scan(owner, peer)

    def timeline(self, owner, peer, cursor=None, limit=10):
        scope = ("timeline", owner, peer, self.holder)
        before = _before(cursor, scope, limit)
        items, anchor = [], None
        more = False

        def visit(row):
            nonlocal anchor, more
            ref = row.get("memory_ref") or row["ref"]
            key = row["at"], ref["memory_id"]
            if before and key >= before[:2]:
                if key == before[:2]:
                    anchor = ref
                return
            if len(items) == limit:
                more = True
                return
            if "memory_ref" in row:
                items.append(row)
            else:
                fact = self.ap.resolve(ref, self.audience or (owner, peer))
                items.append(dict(kind="event", at=row["at"], **{
                    k: fact[k] for k in ("ref", "game_type", "room", "round", "body")}))

        # Validate the original boundary and collect this page while computing
        # the shared stamp. A withdrawn round need not change any overview count.
        stamp = self._scan(owner, peer, visit)
        if before and (anchor is None or digest([scope, before[0], anchor, stamp]) != before[2]):
            raise Fault("stale")
        next_cursor = None
        if more:
            last = items[-1]
            ref = last.get("memory_ref") or last["ref"]
            version = digest([scope, last["at"], ref, stamp])
            next_cursor = _next(scope, (last["at"], ref["memory_id"], version))
        return dict(items=items, next_cursor=next_cursor)

    def _rooms(self, member, before, limit):
        if member not in self.enabled:
            raise Fault("forbidden")
        return self.ap.relation_page(self.ap.c, self.audience or (member,), kind="rooms", filters={"member": member},
                                     private_owner=None, before=before, limit=limit)

    def companions(self, member, limit=3):
        # A single pass over authorized rooms counts any number of confirmed rounds once.
        counts = {}
        before = None
        while True:
            rooms = self._rooms(member, before, 50)
            for room in rooms:
                fact = self.ap.resolve(room["refs"][0], self.audience or (member,))
                for peer in fact["witnesses"]:
                    if peer != member:
                        counts[peer] = counts.get(peer, 0) + 1
            if len(rooms) < 50:
                break
            before = tuple(rooms[-1][k] for k in ("at", "room", "game_type"))
        peers = sorted(counts, key=lambda p: (-counts[p], p))
        return [dict(peer=p, shared_games=counts[p]) for p in peers[:limit]]

    def games(self, member, limit=5):
        items = []
        for room in self._rooms(member, None, limit):
            fact = self.ap.resolve(room["refs"][0], self.audience or (member,))
            items.append(dict(room=room["room"], game_type=room["game_type"], at=room["at"],
                              ref=fact["ref"], body=fact["body"]))
        return items

    def activity(self, member, limit=5):
        if member not in self.enabled:
            raise Fault("forbidden")
        view = copy(self.ap)
        view.audience = (member,)
        payload, items = {"limit": 50}, []
        while len(items) < limit:
            result = ap_feed.handle(view.c, view, dict(action="feed.list", payload=payload))
            if not result["ok"]:
                raise Fault(result["error"]["code"])
            batch = result["data"]
            for item in batch["items"]:
                if item["author"] == member and item["ref"] and len(item["body"]) <= 240:
                    items.append(dict(id=item["id"], author=member, ref=item["ref"],
                                      at=item["created"], body=item["body"]))
                    if len(items) == limit:
                        break
            if not batch["more"]:
                break
            payload["before"] = batch["before"]
        return items
