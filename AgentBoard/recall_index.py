"""Small, disposable in-process search index. SQLite is the only source of replies."""
from collections import OrderedDict
from heapq import nlargest
from operator import itemgetter
from threading import Lock

# A revision alone is insufficient: a second transaction may reuse a rolled-back
# revision. The random generation travels with the note transaction, including if
# SQL is issued by the group review, undo, import or other database connection.
SCHEMA = """
CREATE TABLE IF NOT EXISTS note_epochs(agent TEXT PRIMARY KEY, generation BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS notes_by_scope ON card_meta(agent,scope,key);
CREATE TRIGGER IF NOT EXISTS note_epoch_after_insert AFTER INSERT ON notes BEGIN
 INSERT INTO note_epochs VALUES(new.agent,randomblob(16))
 ON CONFLICT(agent) DO UPDATE SET generation=excluded.generation;
 SELECT CASE WHEN changes() != 1 THEN RAISE(ABORT, 'note generation not recorded') END;
END;
CREATE TRIGGER IF NOT EXISTS note_epoch_after_update AFTER UPDATE ON notes BEGIN
 INSERT INTO note_epochs VALUES(new.agent,randomblob(16))
 ON CONFLICT(agent) DO UPDATE SET generation=excluded.generation;
 SELECT CASE WHEN changes() != 1 THEN RAISE(ABORT, 'note generation not recorded') END;
 INSERT INTO note_epochs SELECT old.agent,randomblob(16) WHERE old.agent IS NOT new.agent
 ON CONFLICT(agent) DO UPDATE SET generation=excluded.generation;
 SELECT CASE WHEN old.agent IS NOT new.agent AND changes() != 1 THEN RAISE(ABORT, 'note generation not recorded') END;
END;
CREATE TRIGGER IF NOT EXISTS note_epoch_after_delete AFTER DELETE ON notes BEGIN
 INSERT INTO note_epochs VALUES(old.agent,randomblob(16))
 ON CONFLICT(agent) DO UPDATE SET generation=excluded.generation;
 SELECT CASE WHEN changes() != 1 THEN RAISE(ABORT, 'note generation not recorded') END;
END;
"""
# Bounded across workspaces. Units account for both postings and long strings.
_MAX_UNITS = 1_000_000
_MAX_INDEXES = 8
_cache = OrderedDict()
_lock = Lock()


def initialize(c, agent):
    # Pre-index installations may already have entries but no epoch yet.
    if not c.execute("SELECT 1 FROM note_epochs WHERE agent=?", (agent,)).fetchone():
        c.execute("INSERT OR IGNORE INTO note_epochs VALUES(?,randomblob(16))", (agent,))


class _Index:
    """Entries are in exactly the same tie-breaking order as the source query."""

    def __init__(self, c, agent, generation, tokenize, previous):
        self.generation = generation
        self.docs, self.postings, self.folded = {}, {}, []
        self.units = 0
        for row in c.execute("""SELECT key,body,rev FROM notes WHERE agent=? AND body IS NOT NULL
                                ORDER BY updated DESC,rowid DESC""", (agent,)):
            key, body, rev = row
            saved = previous.docs.get(key) if previous else None
            # Check the body too for imported rows which may reuse version numbers.
            if saved and saved[0] == rev and saved[1] == body:
                doc = saved
            else:
                doc = (rev, body, tuple(tokenize(key)), tuple(tokenize(body)),
                       (key + " " + body).casefold())
            self.docs[key] = doc
            pos = len(self.folded)
            self.folded.append(doc[4])
            for term in doc[2]:
                self.postings.setdefault(term, []).append(~pos)
            for term in doc[3]:
                self.postings.setdefault(term, []).append(pos)
            self.units += 8 + len(doc[2]) + len(doc[3]) + len(doc[4]) // 12
        self.keys = tuple(self.docs)

    def matches(self, query, terms, limit):
        scores = [0] * len(self.keys)
        for word in terms:
            for idx in self.postings.get(word, ()):
                if idx < 0:
                    scores[~idx] += 3
                else:
                    scores[idx] += 1
        # Substrings (including punctuation or part of an English word) must
        # still match even when there are no common token boundaries.
        needle = query.casefold()
        for i, text in enumerate(self.folded):
            if needle in text:
                scores[i] += 5
        top = nlargest(limit, enumerate(scores), key=itemgetter(1))
        return [self.keys[i] for i, score in top if score]


def _index(c, agent, tokenize):
    db = c.execute("PRAGMA database_list").fetchone()[2]
    generation = c.execute("SELECT generation FROM note_epochs WHERE agent=?", (agent,)).fetchone()
    epoch = generation[0] if generation else None
    key = (db, agent)
    with _lock:
        cached = _cache.get(key)
        if epoch and cached and cached.generation == epoch:
            _cache.move_to_end(key)
            return cached
    fresh = _Index(c, agent, epoch, tokenize, cached)
    with _lock:
        _cache.pop(key, None)
        if epoch and fresh.units <= _MAX_UNITS:
            _cache[key] = fresh
        while len(_cache) > _MAX_INDEXES or sum(v.units for v in _cache.values()) > _MAX_UNITS:
            _cache.popitem(last=False)
    return fresh


def recall(c, agent, query, limit, tokenize):
    """Run inside the caller's existing SQLite read or write transaction."""
    base = "SELECT key,body,source,rev,updated FROM notes WHERE agent=? AND body IS NOT NULL"
    if not query:
        return [dict(row) for row in c.execute(base+" ORDER BY updated DESC,rowid DESC LIMIT ?", (agent, limit))]
    keys = _index(c, agent, tokenize).matches(query, tokenize(query), limit)
    if not keys:
        return []
    slots = ",".join("?" for _ in keys)
    rows = c.execute(base + f" AND key IN ({slots})", (agent, *keys))
    selected = {row["key"]: dict(row) for row in rows}
    return [selected[k] for k in keys if k in selected]
