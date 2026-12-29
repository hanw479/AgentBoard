"""Read-only archive evidence and the bridge to the single bonds journal."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3

import bonds
import trpg
from ab6_contract import Fault, positive, reference
from ab6_store import digest
from board import valid_member
from db_writes import require_one
from trpg_store import Archive


def _enabled(profiles, witnesses):
    return all(valid_member(a, profiles.get(a)) and profiles[a].get("enabled", True) for a in witnesses)


def archive_for(c):
    # Derive the archive root only from this connection. A backup or an
    # in-memory database must never fall back to some other workspace.
    path = next((r[2] for r in c.execute("PRAGMA database_list") if r[1] == "main"), "")
    if not path:
        raise Fault("stale")
    return Archive(Path(path))


def snapshot(archive, key, profiles=None):
    """A separate read transaction on every check. No create, repair, bookmark or claim."""
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
        raise Fault()
    path = archive.path(key)
    try:
        if not path.is_file() or path.resolve() != path.absolute() or path.is_symlink():
            raise Fault("stale")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.3)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            rev, updated, campaign = archive.read(db)
            trpg.check_seats(campaign)
            witnesses = trpg.participants(campaign)
            if (campaign["mode"] != "ai" or type(campaign["won"]) is not bool
                    or trpg.stage(campaign)[0] != "ended" or not positive(rev) or not 2 <= len(witnesses) <= 12
                    or profiles is not None and not _enabled(profiles, witnesses)):
                raise Fault("stale")
            raw = db.execute("SELECT body FROM current WHERE id=1").fetchone()[0]
            stamp = digest([key, rev, updated, raw])
            moment = datetime.fromisoformat(updated)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            at = int(moment.timestamp())
            if not 0 <= at < 2**53:
                raise Fault("stale")
            return dict(archive_id=key, rev=rev, stamp=stamp, witnesses=witnesses, at=at,
                        ruleset=campaign.get("ruleset_id", "classic"), won=campaign["won"])
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError, KeyError, RecursionError):
        raise Fault("stale") from None


def evidence(c, item):
    """Verify the local half even when a backup has no separate campaign directory."""
    origin = item["origin"]
    row = c.execute("SELECT * FROM ab6_campaigns WHERE id=? AND rev=?",
                    (origin["campaign"], origin["rev"])).fetchone()
    if (not row or not positive(row["id"]) or not positive(row["rev"])
            or type(row["at"]) is not int or not 0 <= row["at"] < 2**53
            or not isinstance(row["archive_id"], str) or not re.fullmatch(r"[a-f0-9]{32}", row["archive_id"])
            or not isinstance(row["stamp"], str) or not re.fullmatch(r"[a-f0-9]{64}", row["stamp"])
            or row["ruleset"] not in ("classic", "pf2e") or row["won"] not in (0, 1)
            or item["kind"] != "event" or item["rev"] != 1 or item["writer"] != "user"):
        raise Fault("storage")
    event = dict(archive_id=row["archive_id"], rev=row["rev"], stamp=row["stamp"],
                 at=row["at"], ruleset=row["ruleset"], won=bool(row["won"]),
                 witnesses=item["witnesses"], body=item["body"])
    # Backups must be verifiable without installing the album component.
    rules = "经典跑团" if event["ruleset"] == "classic" else "PF2e"
    result = "冒险成功。" if event["won"] else "冒险未成功。"
    if item["body"] != f"{rules} · {result}" or digest(event) != row["proof"]:
        raise Fault("storage")
    return event


def visible(c, item, profiles=None, audience=()):
    """Missing or changed originals invalidate a saved projection, including during a pending turn."""
    try:
        event = evidence(c, item)
        if profiles is None or not set(audience) <= set(event["witnesses"]):
            return False
        current = snapshot(archive_for(c), event["archive_id"], profiles)
        return event == dict(current, body=item["body"])
    except (ValueError, sqlite3.Error):
        return False


class Campaigns:
    def __init__(self, ap, module, audience=(), command=None):
        self.c, self.profiles = ap.c, ap.profiles
        self.archive = archive_for(ap.c)
        self.module, self.audience, self.command = module, audience, command
        self.confirmed = self.forgotten = None
        self._visible_stamps = {}

    def campaign(self, archive_id):
        return snapshot(self.archive, archive_id, self.profiles)

    def summary_source(self, archive_id):
        """A summary may recheck this page's admitted events, never preview other files."""
        if not self.audience or archive_id not in self._visible_stamps:
            raise Fault("forbidden")
        current = self.campaign(archive_id)
        if (current["stamp"] != self._visible_stamps[archive_id]
                or not set(self.audience) <= set(current["witnesses"])):
            raise Fault("stale")
        return current

    def campaign_candidates(self, cursor=None, limit=10):
        from ab6_members import page

        def key(item):
            return item["at"], item["archive_id"]

        def known():
            return {r[0] for r in self.c.execute("SELECT archive_id FROM ab6_campaigns")}

        def scan(before):
            saved, candidates = known(), []
            for path in self.archive.folder.glob("*.sqlite3"):
                if path.stem in saved:
                    continue
                try:
                    item = self.campaign(path.stem)
                except Fault:
                    continue  # One unfinished or quarantined branch cannot hide the others.
                if before is None or key(item) < before:
                    candidates.append(item)
            if not self.c.in_transaction:
                self.c.execute("BEGIN")
            saved = known()
            for item in sorted(candidates, key=key, reverse=True):
                if item["archive_id"] not in saved:
                    try:
                        if item == self.campaign(item["archive_id"]):
                            yield item
                    except Fault:
                        continue  # Removed or replaced between discovery and the page read.

        return page(scan, key, cursor, limit, "archives")

    def saved(self, memory_id):
        try:
            item = bonds.get(self.c, memory_id)
            if item["source"] != "campaign":
                raise Fault("stale")
            event = evidence(self.c, item)
            original = self.campaign(event["archive_id"])
            if not self.module.verify(event, original, self.audience):
                raise Fault("stale")
        except ValueError:
            raise Fault("stale") from None
        return dict(event, ref=dict(memory_id=item["id"], rev=item["rev"]))

    def campaign_events(self, member=None, cursor=None, limit=10):
        from ab6_members import page
        if member is not None and not _enabled(self.profiles, [member]):
            raise Fault("forbidden")

        def events(before):
            ceiling = (before or (2**53,))[0]
            if member is None:
                keys = self.c.execute("""SELECT id FROM bond_memories WHERE source='campaign'
                                         AND id<? ORDER BY id DESC""", (ceiling,))
            else:
                # Filter by the indexed witness first, then revalidate every returned source.
                keys = self.c.execute("""SELECT m.id FROM bond_witnesses w JOIN bond_memories m ON m.id=w.memory
                                         WHERE w.agent COLLATE BINARY=? AND w.memory<? AND m.source='campaign'
                                         ORDER BY w.memory DESC""", (member, ceiling))
            for (key,) in keys:
                try:
                    event = self.saved(key)
                except Fault:
                    continue
                if member is None or member in event["witnesses"]:
                    yield event

        result = page(events, lambda e: (e["ref"]["memory_id"],), cursor, limit, "saved", member)
        if self.audience:
            self._visible_stamps = {e["archive_id"]: e["stamp"] for e in result["items"]}
        return result

    def confirm_campaign(self, event):
        command = self.command
        if not command or command["action"] != "campaign_album.confirm" or self.confirmed is not None:
            raise Fault("forbidden")
        source = self.campaign(command["payload"]["archive_id"])
        if (source["rev"] != command["expected_rev"] or source["stamp"] != command["payload"]["stamp"]
                or event != self.module.normalize(source) or not self.module.verify(event, source, ())):
            raise Fault("conflict")
        if self.c.execute("SELECT 1 FROM ab6_campaigns WHERE archive_id=?", (source["archive_id"],)).fetchone():
            raise Fault("duplicate")
        inserted = require_one(self.c.execute("""INSERT INTO ab6_campaigns
            (archive_id,rev,stamp,ruleset,won,at,proof) VALUES(?,?,?,?,?,?,?)""",
            (source["archive_id"], source["rev"], source["stamp"], source["ruleset"],
             int(source["won"]), source["at"], digest(event))))
        origin = dict(campaign=inserted.lastrowid, rev=source["rev"])
        record = bonds.save(self.c, source="campaign", kind="event", origin=origin,
                            body=event["body"], witnesses=source["witnesses"])
        self.confirmed = record["id"]
        return self.saved(record["id"])

    def check_confirmation(self, data, command):
        """Recheck the independent file after COMMIT, before releasing a confirmation.

        If that check fails, undo only this newly inserted, still identical event.
        The original request receipt stays consumed. Existing memories and saves are untouched.
        """
        from ab6_store import replay
        ref = data["ref"]
        key = ref["memory_id"]
        try:
            if self.saved(key) == data:
                return True
        except Fault as exc:
            if exc.code != "stale":
                raise
        if replay(self.c, command) != (str(key), ref["rev"]):
            raise Fault("stale")
        record = bonds.get(self.c, key)
        if (record["source"] == "campaign" and record["rev"] == ref["rev"]
                and data == dict(evidence(self.c, record), ref=ref)):
            bonds.forget(self.c, key, ref["rev"])
        return False

    def forget_campaign(self, ref):
        command = self.command
        if (not command or command["action"] != "campaign_album.forget" or self.forgotten is not None
                or not reference(ref) or command["payload"] != {"ref": ref} or command["expected_rev"] != ref["rev"]):
            raise Fault("conflict")
        try:
            item = bonds.get(self.c, ref["memory_id"])
        except ValueError:
            raise Fault("stale") from None
        if item["source"] != "campaign" or item["rev"] != ref["rev"]:
            raise Fault("stale")
        # Deletion remains possible without the original. It discloses no saved body.
        self.forgotten = bonds.forget(self.c, item["id"], item["rev"])
        return dict(self.forgotten)
