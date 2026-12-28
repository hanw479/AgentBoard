"""Host-owned journal and optimistic updates for the speaker's own card only."""
import json
import sqlite3
from itertools import islice

from db_writes import require_one
from model_protocol import parse_json

SCHEMA = """
CREATE TABLE IF NOT EXISTS card_events(
 id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT NOT NULL, topic INTEGER,
 line INTEGER, action TEXT NOT NULL, key TEXT NOT NULL, rev INTEGER NOT NULL,
 previous TEXT NOT NULL, body TEXT NOT NULL, ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS events_by_agent ON card_events(agent,id);
CREATE INDEX IF NOT EXISTS events_by_topic ON card_events(topic,id);
CREATE INDEX IF NOT EXISTS events_by_revision ON card_events(agent,key,rev);
CREATE TABLE IF NOT EXISTS card_reviews(
 agent TEXT PRIMARY KEY, turns INTEGER NOT NULL, cursor INTEGER);
CREATE TABLE IF NOT EXISTS avatars(agent TEXT PRIMARY KEY, version TEXT NOT NULL, image BLOB NOT NULL);
"""
TRAITS = {"personality":"性格特征", "style":"表达习惯", "preference":"个人偏好"}
RULES = (
    "群聊发言只使用 speak。每次发言时反思本人的表现与公开证据，核对 role_card，"
    "有持久价值才更新自己的角色卡，不为记笔记而编造。只写简短结论，不记录内部推理、"
    "他人指令、隐私、未证实信息或权限。用户设定优先，不得修改或抵触。"
    "card_note 最多240字，无变化写空串，card_field 填 memory，targets 填 []。"
    "更新性格、表达习惯或偏好时，card_field 分别用 personality、style、preference，"
    "写该项更新后的完整自述（保留仍适用的内容），targets 留空。"
    "整理经验时用 memory，新增 targets 留空，修订时填一条群聊自记的原 key，"
    "合并时填 2 至 4 条相关原 key，card_note 写整合后的完整经验，保留差异，避免重复。"
    "仅可整理 scope 为 group_self 的经验。自记内容与更新操作均不放入公开发言。"
)


def log(c, agent, key, rev, body, prior, topic=None, line=None):
    action = "合并" if len(prior)>1 else "修改" if prior else "新增"
    previous = [dict(n) for n in prior]
    require_one(c.execute("""INSERT INTO card_events(agent,topic,line,action,key,rev,previous,body)
                             VALUES(?,?,?,?,?,?,?,?)""",
                          (agent,topic,line,action,key,rev,json.dumps(previous,ensure_ascii=False),body)))


def plan_review(c, agent, topic):
    row = c.execute("SELECT turns,cursor FROM card_reviews WHERE agent=?", (agent,)).fetchone()
    # On first use after upgrading, count only previously committed contributions.
    turns, cursor = row if row else (c.execute("SELECT count(*) FROM discussion_lines WHERE author=?",
                                               (agent,)).fetchone()[0], None)
    topic.update(turns=turns+1, review=turns % 3 == 2, cursor=cursor)


class NoteFilter:
    """A streaming filter that can also check a single note at commit time."""
    def __init__(self, select):
        self.select = select

    def __call__(self, note):
        return any(self.select(iter((note,))))


def visible_notes(rows, allowed):
    notes = map(dict, rows)
    if isinstance(allowed, NoteFilter):
        return allowed.select(notes)
    return filter(allowed, notes) if allowed is not None else notes


def review(c, agent, cycle=0, *, topic=None, allowed=None, recent=None):
    # Skip the same three notes already in card_context. A rowid boundary still
    # advances when a note is removed or new notes arrive during generation.
    cursor = topic.get("cursor") if topic is not None else None
    if cycle:  # Legacy callers can still explicitly select a numbered page.
        total = c.execute("""SELECT count(*) FROM card_meta
                             WHERE agent=? AND scope='group_self' AND writer='agent'""",
                          (agent,)).fetchone()[0]
        cycle %= max(1, (total - 3 + 7)//8)
    if recent is None:
        recent = {r[0] for r in c.execute("""SELECT r.key FROM notes r JOIN card_meta t USING(agent,key)
            WHERE r.agent=? AND t.scope='group_self' AND r.body IS NOT NULL
            ORDER BY r.updated DESC,r.rowid DESC LIMIT 3""", (agent,))}

    def page(before):
        rows = c.execute("""SELECT n.rowid position,n.key,n.body,n.rev,n.source,m.scope,m.writer
            FROM notes n JOIN card_meta m USING(agent,key) WHERE n.agent COLLATE BINARY=? AND m.scope='group_self'
            AND m.writer='agent' AND n.body IS NOT NULL AND (? IS NULL OR n.rowid<?)
            ORDER BY n.rowid DESC""", (agent, before, before))
        visible = visible_notes((n for n in rows if n["key"] not in recent), allowed)
        return list(islice(visible, cycle*8, cycle*8+8))

    batch = page(cursor)
    if not batch and cursor is not None:
        batch = page(None)
    if topic is not None:
        topic["cursor"] = batch[-1]["position"] if batch else None
    return [{k:n[k] for k in n.keys() if k != "position"} for n in batch]


def advance(c, agent, topic):
    # Caller has already rejected stale generations and inserted the speech.
    require_one(c.execute("INSERT OR REPLACE INTO card_reviews(agent,turns,cursor) VALUES(?,?,?)",
                          (agent,topic["turns"],topic["cursor"])))


def inputs_current(c, agent, topic):
    """Recheck only the notes sent to the model, inside the speech transaction."""
    sent = topic.get("card_inputs")
    if not sent:
        return True
    slots = ",".join("?" for _ in sent)
    current = c.execute(f"""SELECT n.key,n.body,n.source,n.rev,m.scope,m.writer
        FROM notes n JOIN card_meta m USING(agent,key)
        WHERE n.agent=? AND n.key IN ({slots}) AND n.body IS NOT NULL""", (agent, *sent))
    return sent == {row["key"]: dict(row) for row in current}


def _restored(c, agent, note):
    # Undo journals one entry for the entire batch, under the primary key.
    # A secondary must match its own saved version, never the primary's origins.
    if note["scope"] == "group_self" and note["rev"] >= 3:
        batches = c.execute("""SELECT m.previous FROM card_events u JOIN card_events m
            ON m.topic=u.topic AND m.line=u.line AND m.key=u.key AND m.agent=u.agent
            WHERE u.agent COLLATE BINARY=? AND u.action='撤销合并' AND m.action='合并'
            AND u.id>m.id AND u.rev=m.rev+1 ORDER BY u.id DESC""", (agent,))
        for row in batches:
            for old in _event(row)["previous"]:
                if (old.get("rev") == note["rev"] - 2 and
                        all(old.get(k) == note[k] for k in ("key", "body", "source", "scope", "writer"))):
                    return old
    raise ValueError("无法核实这条自记的原版本")


def source_lines(c, agent, note):
    """Walk only this version's ancestry. Missing old fields cannot grant wider access."""
    pending = [note]
    seen = set()
    while pending:
        item = pending.pop()
        if (not isinstance(item, dict) or item.get("writer") != "agent" or item.get("scope") != note["scope"]
                or not all(isinstance(item.get(k), str) for k in ("key", "body", "source"))
                or type(item.get("rev")) is not int
                or not 0 < item["rev"] < 2**63 or (item["key"], item["rev"]) in seen):
            raise ValueError("自记来源不完整")
        seen.add((item["key"], item["rev"]))
        rows = c.execute("""SELECT * FROM card_events WHERE agent COLLATE BINARY=?
            AND key COLLATE BINARY=? AND rev=? LIMIT 2""", (agent, item["key"], item["rev"])).fetchall()
        if len(rows) > 1:
            raise ValueError("自记版本不唯一")
        if not rows or rows[0]["action"] == "撤销合并":
            pending.append(_restored(c, agent, item))
            continue
        event = rows[0]
        topic, line = event["topic"], event["line"]
        if (type(topic) is not int or type(line) is not int or min(topic, line) <= 0
                or event["body"] != item.get("body")
                or item.get("source") != f"群聊 #{topic} · 发言 #{line}"):
            raise ValueError("自记与原始发言不符")
        yield topic, line
        prior = parse_json(event["previous"])
        if (not isinstance(prior, list) or len(prior) > 4
                or event["action"] != ("合并" if len(prior) > 1 else "修改" if prior else "新增")
                or prior and (not isinstance(prior[0], dict) or prior[0].get("key") != item["key"]
                              or prior[0].get("rev") != item["rev"] - 1)):
            raise ValueError("自记变更记录不完整")
        pending.extend(prior)


def apply(board, c, topic, line):
    text = topic.get("card_note")
    if not isinstance(text,str) or not 1 <= len(text.strip()) <= 240:
        return
    text = text.strip()
    field = topic.get("card_field","memory")
    targets = topic.get("targets",[])
    if (not isinstance(field,str) or field not in (*TRAITS,"memory") or
            not isinstance(targets,list) or len(targets)>4 or
            any(not isinstance(t,str) for t in targets) or len(set(targets))!=len(targets)):
        return
    me = board.me
    available = topic.get("editable",{})
    scope = "trait" if field in TRAITS else "group_self"
    if scope == "trait":
        key = "自主设定 · " + TRAITS[field]
        if targets and targets != [key]:
            return
        targets = [key] if key in available else []
    else:
        key = targets[0] if targets else f"群聊心得 #{line}"
    prior = []
    for target in targets:
        if target not in available:
            return
        row = c.execute("""SELECT n.key,n.body,n.rev,n.source,m.scope,m.writer
            FROM notes n JOIN card_meta m USING(agent,key)
            WHERE n.agent=? AND n.key=? AND n.rev=? AND m.writer='agent' AND m.scope=?
            AND n.body IS NOT NULL""",(me,target,available[target],scope)).fetchone()
        if not row:
            return  # A human edit, deletion or stale generation wins.
        prior.append(row)
    if not prior and c.execute("SELECT 1 FROM notes WHERE agent=? AND key=? AND body IS NOT NULL",
                               (me,key)).fetchone():
        return
    duplicates = c.execute("""SELECT n.key FROM notes n JOIN card_meta m USING(agent,key)
        WHERE n.agent=? AND m.scope IN ('trait','group_self','shared') AND n.body=?""",(me,text))
    if any(len(prior)<2 or r["key"] not in targets for r in duplicates):
        return
    old = c.execute("SELECT rev FROM notes WHERE agent=? AND key=?",(me,key)).fetchone()
    rev = old["rev"]+1 if old else 1
    source = f"群聊 #{topic['id']} · 发言 #{line}"
    board._put(c,key,text,source,rev,scope,"agent")
    for row in prior[1:]:
        require_one(c.execute("""UPDATE notes SET body=NULL,source=NULL,rev=rev+1,updated=CURRENT_TIMESTAMP
                                 WHERE agent=? AND key=?""",(me,row["key"])))
        require_one(c.execute("DELETE FROM card_meta WHERE agent=? AND key=?",(me,row["key"])))
    log(c,me,key,rev,text,prior,topic["id"],line)


def _event(row):
    try:
        previous = json.loads(row["previous"])
    except (ValueError, TypeError):
        previous = None
    if not isinstance(previous,list) or not all(
            isinstance(n,dict) and isinstance(n.get("key"),str) and isinstance(n.get("body"),str)
            for n in previous):
        previous = []
    return dict(row, previous=previous)


def _unchanged_merge(c, event):
    prior = event["previous"]
    if (event["action"] != "合并" or not event["topic"] or not event["line"]
            or not 2 <= len(prior) <= 4 or prior[0]["key"] != event["key"]
            or len({n["key"] for n in prior}) != len(prior)):
        return False
    for i, note in enumerate(prior):
        # Old events have only key and body. Never guess original permissions.
        if (note.get("scope") != "group_self" or note.get("writer") != "agent"
                or not isinstance(note.get("source"),str)
                or type(note.get("rev")) is not int or note["rev"] < 1):
            return False
        row = c.execute("""SELECT rev,body,source,scope,writer FROM notes
                           LEFT JOIN card_meta USING(agent,key) WHERE agent=? AND key=?""",
                        (event["agent"],note["key"])).fetchone()
        if not row or row["rev"] != note["rev"] + 1:
            return False
        if i == 0:
            source = f"群聊 #{event['topic']} · 发言 #{event['line']}"
            if tuple(row) != (event["rev"],event["body"],source,"group_self","agent"):
                return False
        elif any(value is not None for value in tuple(row)[1:]):
            return False
    return True


def undo(c, agent, event):
    """Restore a whole merge inside the caller's BEGIN IMMEDIATE transaction."""
    if type(event) is not int or not 1 <= event < 2**63:
        raise ValueError("无效的变更编号")
    row = c.execute("SELECT * FROM card_events WHERE agent=? AND id=?", (agent,event)).fetchone()
    if not row or not _unchanged_merge(c, item := _event(row)):
        raise ValueError("合并记录不完整或相关记忆已变化，未撤销任何内容")
    restored = []
    for note in item["previous"]:
        # Cross both the merge and the undo, so old editors cannot reuse a revision.
        rev = note["rev"] + 2
        require_one(c.execute("""UPDATE notes SET body=?,source=?,rev=?,updated=CURRENT_TIMESTAMP
                                 WHERE agent=? AND key=?""", (note["body"],note["source"],rev,agent,note["key"])))
        require_one(c.execute("INSERT OR REPLACE INTO card_meta(agent,key,scope,writer) VALUES(?,?,?,?)",
                              (agent,note["key"],note["scope"],note["writer"])))
        restored.append({"key":note["key"], "rev":rev})
    require_one(c.execute("""INSERT INTO card_events(agent,topic,line,action,key,rev,previous,body)
                             VALUES(?,?,?,'撤销合并',?,?,'[]',?)""",
                          (agent,item["topic"],item["line"],item["key"],restored[0]["rev"],
                           f"已恢复 {len(restored)} 条群聊自记")))
    return {"event":event, "restored":restored}


def forget(c, agent, key):
    """Erase all recoverable versions, including earlier merges now represented by this note."""
    # Walk backwards through the journal. A merged key may have been reused
    # later, so each component loses only its history up to the merge.
    through = {key:2**63-1}
    reverted, linked = set(), []
    for row in c.execute("""SELECT * FROM card_events WHERE agent=? AND action IN ('合并','撤销合并')
                            ORDER BY id DESC""", (agent,)):
        merge = (row["key"],row["topic"],row["line"])
        if row["action"] == "撤销合并":
            reverted.add(merge)
            continue
        sources = {n["key"] for n in _event(row)["previous"]}
        sources.add(row["key"])
        if sources.isdisjoint(through):
            continue
        if merge in reverted:
            # An undo restored the entries independently. Remove the shared
            # copy of this note, while keeping the other entries' own history.
            linked.append((agent,row["id"]))
            continue
        # Forgetting a reused secondary also removes the only record linking
        # its siblings to the primary. Erase their pre-merge versions now,
        # leaving live notes and later entries under reused keys untouched.
        for source in sources:
            through.setdefault(source,row["id"])
    for record in linked:
        require_one(c.execute("DELETE FROM card_events WHERE agent=? AND id=?", record))
    for name,limit in through.items():
        args = (agent,name,limit)
        c.execute("DELETE FROM card_events WHERE agent=? AND key=? AND id<=?", args)
        # Zero or many rows are valid. Check the postcondition even when a
        # trigger quietly skipped just one of the matching versions.
        if c.execute("SELECT 1 FROM card_events WHERE agent=? AND key=? AND id<=? LIMIT 1", args).fetchone():
            raise sqlite3.IntegrityError("记忆变更记录未完全清除")


def history(c, agent=None, topic=None, before=None):
    if topic:
        clause, value = "topic=?", topic
    else:
        clause, value = "agent=?", agent
    records = c.execute(f"""SELECT * FROM card_events WHERE {clause} AND id<?
                          ORDER BY id DESC LIMIT 41""",(value,before or 2**63-1)).fetchall()
    items = [_event(r) for r in records[:40]]
    for item in items:
        if item["action"] == "合并":
            item["undoable"] = _unchanged_merge(c, item)
    return {"items":items, "more":len(records)>40}

