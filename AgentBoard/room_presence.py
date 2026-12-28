"""Free chat membership and per-member speaking frequency, committed with the turn."""
from dataclasses import asdict, dataclass, field
import json

from db_writes import require_one

GAP_LIMIT = 6
WAITING = "在场不足两人，请 @ 邀回成员"


def _require(ok):
    if not ok:
        raise ValueError("自由聊天在场名单或轮次记录无效")


def _subset(names, roster):
    return (isinstance(names, list) and len(names) <= len(roster)
            and names == [k for k in roster if k in names])


def snapshot(members):
    return json.dumps(members, ensure_ascii=False) if members is not None else None


def witnesses(raw, roster, author):
    """Only the immutable roster can grant a seat, in its original order."""
    try:
        members = json.loads(raw) if isinstance(raw, str) else None
    except (ValueError, RecursionError):
        raise ValueError("群聊在场记录损坏") from None
    _require(_subset(members, roster) and (author == "我" or author in members))
    return members


@dataclass
class Activity:
    count: int = 0
    gap: int = 0
    heard: list = field(default_factory=list)


@dataclass
class Presence:
    active: list
    recent: dict = field(default_factory=dict)
    # The original API can also set an absolute budget or no limit (rounds=0).
    rounds: int = 0
    completed: int = 0
    partial: list = field(default_factory=list)

    def encode(self):
        return json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def decode(cls, raw, roster, row):
        try:
            data = json.loads(raw) if isinstance(raw, str) else None
            _require(isinstance(data, dict) and set(data) == set(cls.__dataclass_fields__))
            p = cls(**data)
            _require(_subset(p.active, roster) and isinstance(p.recent, dict))
            _require(type(p.rounds) is int and 0 <= p.rounds <= (2**53-1) // len(roster))
            _require(type(p.completed) is int and 0 <= p.completed <= row["count"] // 2)
            _require(isinstance(p.partial, list) and len(p.partial) < max(1, len(p.active))
                     and all(k in p.active for k in p.partial)
                     and p.completed * 2 + len(p.partial) <= row["count"])
            _require(not p.active or row["speaker"] in p.active)
            _require(len(p.active) >= 2 or row["status"] == "ended")
            _require(not p.rounds or p.completed <= p.rounds and p.limit(row["count"], 0, roster) == row["budget"])
            for k, value in p.recent.items():
                _require(k in p.active and isinstance(value, dict) and set(value) == {"count", "gap", "heard"})
                a = Activity(**value)
                _require(type(a.count) is int and 1 <= a.count <= row["count"]
                         and type(a.gap) is int and 0 <= a.gap < GAP_LIMIT
                         and _subset(a.heard, p.active) and k not in a.heard
                         and len(a.heard) <= a.gap and len(a.heard) < len(p.active)-1)
                p.recent[k] = a
            return p
        except (TypeError, ValueError, RecursionError):
            raise ValueError("自由聊天在场名单或轮次记录无效") from None

    def frequency(self, member):
        return self.recent[member].count if member in self.recent else 0

    def spoken(self, speaker):
        """Only a committed, public member line moves any gap forward."""
        _require(speaker in self.active)
        for k, a in list(self.recent.items()):
            if k == speaker:
                continue
            a.gap += 1
            a.heard = [m for m in self.active if m == speaker or m in a.heard]
            if a.gap >= GAP_LIMIT or len(a.heard) == len(self.active)-1:
                del self.recent[k]
        self.recent[speaker] = Activity(self.frequency(speaker) + 1)

    def depart(self, leaving):
        _require(all(k in self.active for k in leaving))
        self.active = [k for k in self.active if k not in leaving]
        for k, a in list(self.recent.items()):
            a.heard = [m for m in a.heard if m in self.active]
            if k in leaving or len(a.heard) >= len(self.active)-1:
                del self.recent[k]
        # Closed rounds are immutable. A departed member has no slot or vote
        # in the open round, even when they already used a turn in it.
        self.partial = [k for k in self.partial if k in self.active]
        self._close_round()

    def invite(self, member, roster):
        _require(member in roster and member not in self.active)
        self.active = [k for k in roster if k == member or k in self.active]

    def advance(self, member, public):
        if public:
            self.spoken(member)
        self.partial.append(member)
        self._close_round()

    def _close_round(self):
        # Several people can leave together. Repeated speakers can already
        # have filled more than one of the smaller rounds. Keep every line,
        # cap the number of closed rounds, and never leave a negative balance.
        if len(self.active) < 2:
            self.partial = []
            return
        full, used = divmod(len(self.partial), len(self.active))
        self.completed += full
        self.partial = self.partial[-used:] if used else []
        if self.rounds and self.completed >= self.rounds:
            self.completed = self.rounds
            self.partial = []

    def limit(self, count, budget, roster):
        if not self.rounds:
            return budget
        left = (self.rounds - self.completed) * len(self.active) - len(self.partial)
        # Repeated invites in one open round cannot replenish spent capacity.
        ceiling = self.rounds * len(roster)
        _require(0 <= count <= ceiling < 2**53 and left >= 0)
        return min(count + left, ceiling)

    def number(self, running):
        return max(1, self.completed + int(running or bool(self.partial)))

    def save(self, c, topic):
        require_one(c.execute("UPDATE discussions SET presence=? WHERE id=?", (self.encode(), topic)))


def has_snapshots(c):
    columns = {r[1] for r in c.execute("PRAGMA table_info(discussion_lines)")}
    present = "present" in columns
    _require(present == ("rejoined" in columns))
    state = any(r[1] == "presence" for r in c.execute("PRAGMA table_info(discussions)"))
    _require(present == state)
    return present


def check_snapshots(c, topic, roster, active):
    before = roster
    for author, body, raw, invited in c.execute("""SELECT author,body,present,rejoined FROM discussion_lines
                                         WHERE topic=? ORDER BY id""", (topic,)):
        present = witnesses(raw, roster, author)
        added = set(present) - set(before)
        if invited is not None:
            _require(author == "我" and isinstance(body, str) and body.startswith("@") and invited in present)
            first = body[1:].split(maxsplit=1)
            _require(first and (first[0] not in roster or first[0] == invited))
        _require(added <= {invited})
        _require(len(present) >= (1 if author == "我" else 2))
        before = present
    _require(set(active) <= set(before))


def _legacy(c, row, members, recent):
    topic, count = row["id"], row["count"]
    _require(type(count) is int and 0 <= count < 2**53)
    # Old rooms have no rounds-vs-budget flag. Preserve their exact cap.
    p = Presence(members)
    p.completed, used = divmod(count, len(members))
    p.partial = recent(c, topic, count, used)[::-1]
    # A NULL start_line means the old run boundary was not recorded. Its
    # count still excludes earlier runs and includes the current silent turns.
    passes = c.execute("SELECT count(*) FROM discussion_passes WHERE topic=?", (topic,)).fetchone()[0]
    _require(passes <= count)
    for author, in c.execute("""SELECT author FROM (
          SELECT id,author FROM discussion_lines WHERE topic=? AND author!='我' AND id>?
          ORDER BY id DESC LIMIT ?) ORDER BY id""", (topic, row["start_line"] or 0, count-passes)):
        p.spoken(author)
    return Presence.decode(p.encode(), members, row)


def initialize(c, roster, recent):
    """Only upgrade pre-presence rooms. Never repair a missing snapshot with today's roster."""
    if has_snapshots(c):
        return
    _require(not c.execute("SELECT 1 FROM discussions WHERE roster_kind='free' LIMIT 1").fetchone())
    c.execute("ALTER TABLE discussions ADD COLUMN presence TEXT")
    c.execute("ALTER TABLE discussion_lines ADD COLUMN present TEXT")
    c.execute("ALTER TABLE discussion_lines ADD COLUMN rejoined TEXT")
    c.execute("""UPDATE discussions SET roster_kind='free' WHERE roster_kind='group'
                 AND id IN (SELECT topic FROM discussion_rosters WHERE mode='free')""")
    _require(not c.execute("""SELECT 1 FROM discussions d JOIN discussion_rosters r ON d.id=r.topic
                              WHERE r.mode='free' AND d.roster_kind='group' LIMIT 1""").fetchone())
    for row in c.execute("SELECT * FROM discussions WHERE roster_kind='free'"):
        topic = row["id"]
        try:
            members, _ = roster(c, topic)
            p = _legacy(c, row, members, recent)
        except ValueError:
            # A damaged old topic stays readable in quarantine. Never grant
            # witnesses on a guess, and never swallow actual storage failures.
            continue
        p.save(c, topic)
        c.execute("UPDATE discussion_lines SET present=? WHERE topic=?", (snapshot(members), topic))
        _require(not c.execute("SELECT 1 FROM discussion_lines WHERE topic=? AND present IS NULL LIMIT 1",
                               (topic,)).fetchone())
