"""Persist a fixed participant list and schedule bounded, interruptible group turns."""
from decimal import Decimal
import json
import re

import room_presence
from db_writes import require_one
from extensions import local

DEFAULT_PAIR = local.legacy_pair if local else ("Alpha", "Beta")
MODES = ("round", "free", "handoff", "panel", "debate", "blind")
DEFAULT_THRESHOLD = 3.5
REPEAT_PENALTY = 0.5
SCHEMA = """
CREATE TABLE IF NOT EXISTS discussion_rosters(
 topic INTEGER PRIMARY KEY REFERENCES discussions(id),
 members TEXT NOT NULL, mode TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS discussion_passes(
 topic INTEGER NOT NULL REFERENCES discussions(id),
 turn INTEGER NOT NULL, author TEXT NOT NULL,
 user_line INTEGER REFERENCES discussion_lines(id),
 PRIMARY KEY(topic,turn));
"""


# Adapters route structured "done" to the host. A few models also echo the
# control in their public text. Withhold ambiguous prefixes from the streaming
# preview, and strip only standalone controls, never general discussion of them.
_CONTROL = ("done=true", "done=false", "done", "结束信号", "发言完毕", "结束信号=done=true",
            "结束信号=done=false", "结束信号=true", "结束信号=false", "leave=true", "leave=false")
_SIGNOFF = ("说完了", "我说完了", "我这边说完了", "聊完了", "我聊完了", "我这边聊完了",
            "我已聊完", "已聊完", "我这边结束了", "没了", "没有补充了", "我没有补充了",
            "没什么补充的了", "我没有要补充的了", "无补充", "无更多补充", "结束发言", "结束")
_WRAPPED = re.compile(
    r"""[【\[（(<{]\s*(?:结束信号\s*[:：=]\s*)?(?:["']?done["']?(?:\s*[:：=]\s*(?:true|false))?"""
    r"""|["']?leave["']?\s*[:：=]\s*(?:true|false)|结束信号|结束|发言完毕|end)\s*[】\]）)>}]""", re.IGNORECASE)
_SCORE = re.compile(r"""(?:[【\[（(<{]\s*|^)\s*["']?motivation["']?\s*[:：=]\s*\d+(?:\.\d+)?\s*(?:[】\]）)>}]|$)""", re.I)
# Some providers echo a whole rating object, including a Markdown fence.
# Only strip a standalone control block. Leave ordinary JSON examples intact.
_RATING_FIELD = r"""(?:["']?motivation["']?\s*[:：=]\s*\d+(?:\.\d+)?|["']?leave["']?\s*[:：=]\s*(?:true|false))"""
_RATING_BLOCK = re.compile(
    r"^[ \t]*(?:(?P<fence>\x60{3}|~{3})(?:json)?\s*)?"
    r"(?:\{\s*" + _RATING_FIELD + r"(?:\s*,\s*" + _RATING_FIELD + r")?\s*\}|" + _RATING_FIELD + r")"
    r"(?(fence)\s*(?P=fence))[ \t]*\r?$", re.I | re.M)
_PENDING_BLOCK = re.compile(r"^[ \t]*[\x60~{]", re.M)
_SENTENCE = re.compile(r"[。！？!?；;]")
_MARKER = re.compile(r"""(?:^|\s+|[，,])(?:["']?(?:done|leave)["']?\s*[:：=]\s*(?:true|false))[\s。.!！]*$""", re.I)
_TRIM = re.compile(r"""[\s"'＊*_~\x60\[\]{}()<>【】（）。，、！？….,!，；;！]+""")


def _clean_line(line, done):
    line = _WRAPPED.sub("", line).rstrip()
    tokens = _CONTROL if done is False else _CONTROL + _SIGNOFF
    starts = [0, *(m.end() for m in _SENTENCE.finditer(line))]
    if done is None:
        # Withhold prefixes of a possible machine tag until it is unambiguous.
        starts += [m.start() for m in re.finditer(r"[\s，,【\[（(<{]", line)]
    for i in sorted(starts):
        rest = line[i:]
        if len(rest) > 60:
            continue
        compact = _TRIM.sub("", rest).lower().replace("：", "=").replace(":", "=")
        if not compact and not re.search(r"[【\[（(<{]", rest):
            continue
        if compact in tokens or done is None and any(t.startswith(compact) for t in (*tokens, "end", "结束")):
            return line[:i].rstrip()
    return _MARKER.sub("", line).rstrip()


def _without_score(line, partial):
    line = _SCORE.sub("", line)
    if partial:
        for start in re.finditer(r"""(?:^|[【\[（(<{])\s*["']?""", line):
            tail = line[start.end():].lower().strip()
            if ("motivation".startswith(tail)
                    or re.fullmatch(r"""motivation["']?\s*(?:[:：=]\s*(?:\d+(?:\.\d*)?)?)?""", tail)):
                return line[:start.start()]
    return line


def public_text(text, done=None, *, free=False):
    """done=None denotes a partial snapshot. Only the boolean field casts a vote."""
    if not isinstance(text, str):
        if done is None:
            return ""
        raise ValueError("群聊正文必须是字符串")
    if len(text.strip()) > 800:
        if done is None:
            return ""
        raise ValueError("群聊正文最多 800 字")
    if free:
        text = _RATING_BLOCK.sub("", text)
        # A partial object can still turn out to be private, including when
        # the provider streams the fields in reverse order or over many lines.
        if done is None and (pending := _PENDING_BLOCK.search(text)):
            text = text[:pending.start()]
    lines = []
    for line in text.strip().split("\n"):
        content = _without_score(line, done is None) if free else line
        cleaned = _clean_line(content, done)
        if cleaned or not line.strip():
            lines.append(cleaned)
    body = "\n".join(lines).strip()
    if not body and done is False:
        raise ValueError("只有结束本次发言时才可留空正文")
    return body


def validate(members, mode):
    if (not isinstance(members, list) or not 2 <= len(members) <= 6
            or any(not isinstance(k, str) or not k or k != k.strip() or "\x00" in k or k == "我" for k in members)
            or len(set(members)) != len(members)):
        raise ValueError("请选择 2 至 6 位不同的群聊成员")
    if mode not in MODES:
        raise ValueError("未知群聊模式")


def check_threshold(value):
    if type(value) not in (int, float) or not 1 <= value < 5:
        raise ValueError("自由聊天的发言门槛须在 1 到 5 之间且小于 5")
    return value


def initialize(c):
    # New topics declare their storage on the topic itself. A lost roster must
    # not silently turn a paused group into a conversation with the legacy pair.
    columns = {r[1] for r in c.execute("PRAGMA table_info(discussions)")}
    if "threshold" not in columns:
        c.execute("ALTER TABLE discussions ADD COLUMN threshold REAL NOT NULL DEFAULT 3.5")
    if "turn_hint" not in columns:
        c.execute("ALTER TABLE discussions ADD COLUMN turn_hint TEXT NOT NULL DEFAULT ''")
    if "start_line" not in columns:
        # Unknown for pre-upgrade history. New runs can be checked exactly.
        c.execute("ALTER TABLE discussions ADD COLUMN start_line INTEGER")
    if "roster_kind" not in columns:
        c.execute("ALTER TABLE discussions ADD COLUMN roster_kind TEXT NOT NULL DEFAULT ''")
        c.execute("UPDATE discussions SET roster_kind='pair' WHERE id IN (SELECT topic FROM discussion_pairs)")
        if c.execute("""SELECT 1 FROM discussions d JOIN discussion_pairs p ON p.topic=d.id
                        WHERE d.roster_kind!='pair' LIMIT 1""").fetchone():
            raise ValueError("未能保留原有双人话题的成员名单")
    room_presence.initialize(c, roster, _recent)


def save(c, topic, members, mode):
    pair = len(members) == 2 and mode == "round"
    if pair:
        require_one(c.execute("INSERT INTO discussion_pairs(topic,first,second) VALUES(?,?,?)",
                              (topic, *members)))
    else:
        require_one(c.execute("INSERT INTO discussion_rosters(topic,members,mode) VALUES(?,?,?)",
                              (topic, json.dumps(members, ensure_ascii=False), mode)))
    require_one(c.execute("UPDATE discussions SET roster_kind=?,start_line=0 WHERE id=?",
                          ("pair" if pair else "free" if mode == "free" else "group", topic)))


def _tables(c):
    return {row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                        "AND name IN ('discussion_rosters','discussion_pairs')")}


def roster(c, topic, tables=None):
    """Older archives may have neither table or only discussion_pairs."""
    if tables is None:
        tables = _tables(c)

    def one(table, fields):
        if table not in tables:
            return None
        rows = c.execute(f"SELECT {fields} FROM {table} WHERE topic=? LIMIT 2", (topic,)).fetchall()
        if len(rows) > 1:
            raise ValueError("同一话题有多份成员名单")
        return rows[0] if rows else None

    pair = one("discussion_pairs", "first,second")
    group = one("discussion_rosters", "members,mode")
    columns = {r[1] for r in c.execute("PRAGMA table_info(discussions)")}
    if "roster_kind" in columns:
        kind = c.execute("SELECT roster_kind FROM discussions WHERE id=?", (topic,)).fetchone()[0]
        dynamic = group and group[1] == "free" and "presence" in columns
        if kind != ("free" if dynamic else "group" if group else "pair" if pair else ""):
            raise ValueError("群聊名单丢失或与话题不符")
    elif group:
        raise ValueError("多人群聊缺少名单标记")
    if group:
        if pair or not isinstance(group[0], str):
            raise ValueError("群聊成员档案冲突")
        try:
            members = json.loads(group[0])
        except (ValueError, RecursionError):
            raise ValueError("群聊成员档案无效") from None
        mode = group[1]
    else:
        members, mode = list(pair or DEFAULT_PAIR), "round"
    validate(members, mode)
    if not group and not pair:
        # Before displaying an inferred roster, verify the historical speaker
        # and authors. Missing local adapters must not relabel old transcripts.
        speaker = c.execute("SELECT speaker FROM discussions WHERE id=?", (topic,)).fetchone()[0]
        check_history(c, topic, members, speaker)
    return members, mode


def checked_roster(c, topic_id):
    row = c.execute("SELECT * FROM discussions WHERE id=?", (topic_id,)).fetchone()
    if not row:
        raise ValueError("原话题已不存在")
    members, mode = roster(c, topic_id)
    check_history(c, topic_id, members, row["speaker"])
    if mode == "free" and "presence" in row.keys():
        p = room_presence.Presence.decode(row["presence"], members, row)
        room_presence.check_snapshots(c, topic_id, members, p.active)
    return members, mode


def members_for(c, topic_id):
    return checked_roster(c, topic_id)[0]


def check_history(c, topic, members, speaker):
    # Even if the roster was lost, never replay unrelated history to the default pair.
    slots = ",".join("?" for _ in members)
    if speaker not in members or c.execute(
            f"""SELECT 1 FROM discussion_lines WHERE topic=?
                AND (typeof(author)!='text' OR author COLLATE BINARY NOT IN ('我',{slots})) LIMIT 1""",
            (topic, *members)).fetchone():
        raise ValueError("群聊成员与历史发言不一致，请核对话题档案")


def _last_user(c, topic):
    row = c.execute("SELECT id FROM discussion_lines WHERE topic=? AND author='我' ORDER BY id DESC LIMIT 1",
                    (topic,)).fetchone()
    return row[0] if row else None


def pass_turn(c, topic, turn, author):
    """Store only the skipped slot, outside public messages and memories."""
    require_one(c.execute("INSERT INTO discussion_passes(topic,turn,author,user_line) VALUES(?,?,?,?)",
                          (topic, turn, author, _last_user(c, topic))))


def reset_passes(c, topic):
    c.execute("DELETE FROM discussion_passes WHERE topic=?", (topic,))
    if c.execute("SELECT 1 FROM discussion_passes WHERE topic=?", (topic,)).fetchone():
        raise ValueError("无法重置群聊的静默轮次")
    require_one(c.execute("""UPDATE discussions SET turn_hint='',start_line=(
        SELECT coalesce(max(id),0) FROM discussion_lines WHERE topic=?) WHERE id=?""", (topic,topic)))


def _recent(c, topic, count, limit, *, after_user=False, passes=True):
    """Merge at most one round of visible and silent speakers, newest first."""
    if not limit:
        return []
    last = _last_user(c, topic) if after_user else None
    skipped = {}
    if passes:
        skipped = {n: (agent, user) for n, agent, user in c.execute(
            """SELECT turn,author,user_line FROM discussion_passes
               WHERE topic=? AND turn>? AND turn<=?""", (topic, count-limit, count))}
    spoken = iter(c.execute("""SELECT author FROM discussion_lines
        WHERE topic=? AND author!='我' AND id>? ORDER BY id DESC LIMIT ?""", (topic, last or 0, limit)))
    result = []
    for n in range(count, count-limit, -1):
        if n in skipped:
            agent, user = skipped[n]
            if after_user and user != last:
                break
        else:
            row = next(spoken, None)
            if not row:
                break
            agent = row[0]
        result.append(agent)
    return result


def check_progress(c, row, members, mode, *, passes=True):
    topic, status = row["id"], row["status"]
    count, budget, ready = row["count"], row["budget"], row["ready"]
    skipped = 0
    if passes:
        for turn, author, user, valid in c.execute(
                """SELECT p.turn,p.author,p.user_line,l.id FROM discussion_passes p
                   LEFT JOIN discussion_lines l ON l.id=p.user_line AND l.topic=p.topic AND l.author='我'
                   WHERE p.topic=?""", (topic,)):
            if (type(turn) is not int or type(count) is not int or not 1 <= turn <= count
                    or author not in members or user != valid):
                raise ValueError("群聊静默轮次或成员无效")
            skipped += 1
    if (status not in ("active", "paused", "ended")
            or any(type(k) is not int or not 0 <= k < 2**53 for k in (count, budget, ready, row["generation"]))
            or budget and (count > budget or count == budget and status != "ended")
            or count-skipped > c.execute("SELECT count(*) FROM discussion_lines WHERE topic=? AND author!='我'",
                                 (topic,)).fetchone()[0]):
        raise ValueError("群聊状态或发言次数无效")
    if "threshold" in row.keys():
        check_threshold(row["threshold"])
    if "turn_hint" in row.keys() and row["turn_hint"] not in (("", "direct", "invited") if mode == "free" else ("",)):
        raise ValueError("群聊接话状态无效")
    if "start_line" in row.keys() and row["start_line"] is not None:
        start = row["start_line"]
        if (type(start) is not int or start < 0 or start and not c.execute(
                "SELECT 1 FROM discussion_lines WHERE topic=? AND id=?", (topic, start)).fetchone()
                or count-skipped != c.execute("""SELECT count(*) FROM discussion_lines
                    WHERE topic=? AND id>? AND author!='我'""", (topic, start)).fetchone()[0]):
            raise ValueError("群聊续聊记录与本轮发言次数不一致")
    if mode == "blind" and ((budget and budget < len(members)) or 0 < count < len(members)):
        raise ValueError("独立提案轮次不完整")
    active = members
    if "presence" in row.keys():
        if mode == "free":
            p = row["presence"]
            if not isinstance(p, room_presence.Presence):
                p = room_presence.Presence.decode(p, members, row)
            active = p.active
            room_presence.check_snapshots(c, topic, members, active)
        elif row["presence"] is not None or c.execute(
                """SELECT 1 FROM discussion_lines WHERE topic=?
                   AND (present IS NOT NULL OR rejoined IS NOT NULL) LIMIT 1""", (topic,)).fetchone():
            raise ValueError("只有自由聊天允许中途退出")
    if ready > min(count, len(active)) or ready == len(active) and status != "ended":
        raise ValueError("群聊收尾状态无效")
    if ready:
        authors = _votes(c, topic, count, ready, members, active, passes=passes)
        if len(set(authors)) != ready:
            raise ValueError("群聊收尾状态与已提交发言不一致")


def validate_archive(c, profiles):
    """Check historical membership, including disabled profiles, without modifying the DB."""
    room_presence.has_snapshots(c)
    tables = _tables(c)
    for table in tables:
        keys = [r[1] for r in c.execute(f"PRAGMA table_info({table})") if r[5]]
        if keys != ["topic"] or c.execute(f"SELECT 1 FROM {table} WHERE topic IS NULL").fetchone():
            raise ValueError("群聊名单缺少唯一话题编号")
    has_passes = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='discussion_passes'").fetchone())
    if has_passes:
        pk = {r[5]: r[1] for r in c.execute("PRAGMA table_info(discussion_passes)") if r[5]}
        if pk != {1: "topic", 2: "turn"} or c.execute(
                "SELECT 1 FROM discussion_passes WHERE topic IS NULL LIMIT 1").fetchone():
            raise ValueError("群聊静默轮次缺少唯一编号")
    for row in c.execute("SELECT * FROM discussions"):
        members, mode = roster(c, row["id"], tables)
        if not all(k in profiles for k in members):
            raise ValueError("群聊成员缺少对应角色档案")
        check_history(c, row["id"], members, row["speaker"])
        check_progress(c, row, members, mode, passes=has_passes)


def mention(text, members, team):
    """Prefer the longest matching name; a permanent ID wins ties with a nickname."""
    if not text.startswith("@"):
        return None
    # A picker inserts a permanent ID followed by a space. Never reinterpret
    # the start of the message as part of a different member's longer alias.
    token = text[1:].split(maxsplit=1)
    if token and token[0] in members and text.startswith("@" + token[0]):
        return token[0]
    names = {team.get(k, {}).get("name", k) for k in members}
    name = max((n for n in names.union(members) if text.startswith("@" + n)), key=len, default=None)
    if name and name[-1].isascii() and re.match(r"(?:[a-zA-Z0-9_-]|\.[a-zA-Z0-9])", text[1+len(name):]):
        return None
    if name in members or name is None:
        return name
    matches = [k for k in members if team.get(k, {}).get("name", k) == name]
    if len(matches) > 1:
        raise ValueError("昵称相同，请用 @固定 ID 点名")
    return matches[0]


def candidates(c, topic):
    """An invitation in handoff mode cannot bypass an unserved member."""
    members = topic["members"]
    position = members.index(topic["speaker"])
    others = members[position + 1:] + members[:position]
    spoken = topic["count"] % len(members)
    if topic["mode"] == "handoff" and spoken:
        # User interjections consume no slot and may exceed the visible history window.
        seen = _recent(c, topic["id"], topic["count"], spoken)
        others = [k for k in others if k not in seen] or others
    return others


def rating(score):
    if type(score) not in (int, float) or not 1 <= score <= 5:
        raise ValueError("自由聊天需要 1 到 5 之间的发言意愿分数")
    return score


def willingness(score, recent_count):
    """Only host-counted public contributions can reduce an agent's score."""
    if type(recent_count) is not int or recent_count < 0:
        raise ValueError("近期发言次数无效")
    return Decimal(str(rating(score))) - Decimal(str(REPEAT_PENALTY)) * recent_count


def contenders(c, topic, lines):
    """Check the maximum possible adjusted score before making any request."""
    threshold = Decimal(str(check_threshold(topic["threshold"])))
    recent = {k: topic["presence"].frequency(k) for k in topic["members"]}
    last = lines[-1]["author"] if lines else None
    # Interjections reopen the floor. A silent pass consumes its slot but
    # creates no public line and does not increase this person's penalty.
    previous = _recent(c, topic["id"], topic["count"], 1, after_user=True) if topic["count"] else []
    eligible = [k for k in topic["members"] if k != last and k not in previous
                and willingness(5, recent[k]) > threshold]
    # At most six indexed lookups, regardless of how long the topic has run.
    last_spoken = {k: c.execute("""SELECT coalesce(max(id),0) FROM discussion_lines
                                  WHERE topic=? AND author COLLATE BINARY=?""", (topic["id"], k)).fetchone()[0]
                   for k in eligible}
    invited = topic["speaker"] if topic["turn_hint"] == "invited" else None
    # Stable tie order: addressed participant, longest waiting, then roster.
    eligible.sort(key=lambda k: (k != invited, last_spoken.get(k, 0)))
    return {k: recent[k] for k in eligible}


def select_speakers(topic, ratings):
    """Scores never enter the queue or the public transcript."""
    threshold = Decimal(str(check_threshold(topic["threshold"])))
    target = topic["speaker"] if topic["turn_hint"] == "direct" else None
    ranked = []
    for board, turn, raw in ratings:
        score = willingness(raw, turn["recent_count"])
        if score > threshold:
            ranked.append((score, board, turn))
    ranked.sort(key=lambda item: (item[1].me != target, -item[0]))
    if topic["budget"]:
        ranked = ranked[:max(0, topic["budget"]-topic["count"])]
    return [(board, turn) for _, board, turn in ranked]


class Floor:
    """An ephemeral speaking order, invalid as soon as the user intervenes."""
    def __init__(self, topic, waiting):
        self.topic, self.generation = topic["id"], topic["generation"]
        self.waiting = waiting
        self.spoken = False

    def apply(self, topic):
        if (topic and self.waiting and topic["status"] == "active"
                and (topic["id"], topic["generation"]) == (self.topic, self.generation)):
            actual = self.waiting[0][0].me
            topic.update(directed=topic["turn_hint"] == "direct" and actual == topic["speaker"],
                         speaker=actual, scheduled=True)
            return True
        return False

    def advance(self, body):
        self.waiting.pop(0)
        self.generation += 1
        self.spoken |= bool(body)


def _votes(c, topic, count, ready, roster, active, *, passes=True):
    """Departures remove votes, but do not erase the other trailing agreements."""
    limit = min(count, ready + len(roster) - len(active))
    authors = _recent(c, topic, count, limit, after_user=True, passes=passes)
    return [a for a in authors if a in active][:ready]


def votes(c, topic):
    return _votes(c, topic["id"], topic["count"], topic["ready_count"],
                  topic["roster"], topic["members"])


def agreements(c, topic, done):
    """Count the distinct trailing done replies, including after a restart."""
    if not done:
        return 0
    seen = {topic["speaker"]}
    for author in votes(c, topic):
        if author in seen:
            break
        seen.add(author)
    return len(seen)


def guidance(topic, remaining):
    mode = topic.get("mode", "round")
    if mode == "blind":
        if topic["count"] == 0:
            return "独立提案。每人看到相同的公开记录，本轮提案稍后一起公布。给出自己的方案和理由，不猜测其他人的回答。"
        return "提案已经公开。请结合其他人的方案提出质疑、改进，或说明你改变了哪一处看法。"
    if mode == "free":
        reason = "用户点名请你回应。" if topic.get("directed") else "自由聊天。请结合前面成员刚说的话，补充新的内容。"
        return reason + "如果已经有人讲过你的观点，静默结束即可。不透露评分。可以用 next_speaker 邀请同伴。"
    if mode == "handoff":
        return ("邀请接话。想请某位成员继续时，next_speaker 填可选成员的固定 ID，否则填空字符串。"
                "优先让本轮还没说话的成员参与，无需额外向对方提问。")
    if mode == "panel":
        position = topic["members"].index(topic["speaker"])
        if position == len(topic["members"]) - 1 or remaining == 1:
            return "圆桌讨论。本轮由你归纳已有共识、未决分歧和下一步建议，不虚构他人的同意。"
        if not position:
            return "圆桌讨论。提出本轮要解决的议题和具体方案，已有争议时优先回应。"
        return "圆桌讨论。从你的角度补充证据、指出反例或改进方案，避免重复。"
    if mode == "debate":
        side = "反方" if topic["members"].index(topic["speaker"]) % 2 else "正方"
        return f"辩论模式。你是{side}，请从该立场陈述理由、回应对方论点，区分证据和假设。"
    return ""
