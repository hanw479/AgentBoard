"""Private, append-only message cursors and lightweight conditional refresh."""
from hashlib import sha256
import re

from board import encode, number, rows


PAGE_SIZE = 80


def initialize(c):
    c.executescript("""
        CREATE INDEX IF NOT EXISTS chats_by_agent ON conversations(agent,updated DESC,id DESC);
        CREATE TABLE IF NOT EXISTS chat_list_versions(
            agent TEXT PRIMARY KEY, revision INTEGER NOT NULL);
        CREATE TRIGGER IF NOT EXISTS chat_list_transfer AFTER UPDATE OF agent ON conversations
        WHEN NEW.agent<>OLD.agent BEGIN
            INSERT INTO chat_list_versions VALUES(OLD.agent,1)
            ON CONFLICT(agent) DO UPDATE SET revision=revision+1;
        END;
    """)
    # CURRENT_TIMESTAMP has second precision. Even an older chat can change
    # twice in that second, without becoming the first row in the sidebar.
    for event, owner in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
        c.execute(f"""
            CREATE TRIGGER IF NOT EXISTS chat_list_{event} AFTER {event} ON conversations
            BEGIN
                INSERT INTO chat_list_versions VALUES({owner}.agent,1)
                ON CONFLICT(agent) DO UPDATE SET revision=revision+1;
            END""")


def _revision(c, agent, chat, agents, running):
    listed = c.execute("SELECT revision FROM chat_list_versions WHERE agent=?", (agent,)).fetchone()
    last = c.execute("SELECT coalesce(max(id),0) FROM messages WHERE chat=?", (chat,)).fetchone()[0]
    turn = c.execute("SELECT coalesce(max(version),0) FROM private_turns WHERE agent=? AND chat=?",
                     (agent, chat)).fetchone()[0]
    # Include the same public profile fields the UI would receive, never a
    # cached copy of the profile or any private message in the version token.
    header = encode([agent, chat, agents, running, listed[0] if listed else 0, last])
    token = sha256(header.encode()).hexdigest()[:32]
    return f"{chat}.{token}.", turn, last


def page(c, agent, chat, take=PAGE_SIZE, *, before=0, after=0, full=False, version="",
         agents=None, running=None):
    """Run in the same read transaction as the sidebar and receipt annotations."""
    number(chat, 0)
    number(before, 0)
    number(after, 0)
    take = min(number(take), PAGE_SIZE)
    if type(full) is not bool or (before and after) or (full and (before or after)) or (
            not chat and (before or after or full)):
        raise ValueError("无效的会话分页参数")
    if not isinstance(version, str) or len(version) > 100:
        raise ValueError("无效的会话版本")
    result = dict(agent=agent, chat=chat, items=[], patches=[], more=False, more_after=False, full=full)
    if chat and not c.execute("SELECT 1 FROM conversations WHERE id=? AND agent=?",
                              (chat, agent)).fetchone():
        if before or after or full or version:
            raise ValueError("会话不属于此成员")
        # Keep the legacy plain state lookup empty for missing/foreign chats.
        return result

    prefix, turn, last = _revision(c, agent, chat, agents, running)
    result["version"] = prefix + str(turn)
    if not full and not before and version == result["version"] and (not after or after == last):
        return dict(agent=agent, chat=chat, version=version, same=True)
    if not chat:
        return result
    if full:
        result["items"] = rows(c.execute("SELECT * FROM messages WHERE chat=? ORDER BY id", (chat,)))
        return result

    if after:
        items = rows(c.execute("SELECT * FROM messages WHERE chat=? AND id>? ORDER BY id LIMIT ?",
                               (chat, after, take + 1)))
        result.update(items=items[:take], more_after=len(items) > take)
        # A resumed turn can belong to a much older message. Patch its receipt
        # independently, even if the final reply failed to commit and no new
        # message exists. Keep a separate cursor when many receipts changed.
        match = re.fullmatch(rf"{chat}\.[0-9a-f]{{32}}\.([0-9]{{1,19}})", version)
        if match and int(match[1]) < turn:
            changes = c.execute("""
                SELECT message,version FROM private_turns
                WHERE agent=? AND chat=? AND version>? AND message<=?
                ORDER BY version LIMIT ?""", (agent, chat, int(match[1]), after, take + 1)).fetchall()
            result["patches"] = [dict(id=m, chat=chat, role="user") for m, _ in changes[:take]]
            if len(changes) > take:
                result.update(more_after=True, version=prefix + str(changes[take-1][1]))
    else:
        if before:
            items = rows(c.execute("SELECT * FROM messages WHERE chat=? AND id<? ORDER BY id DESC LIMIT ?",
                                   (chat, before, take + 1)))
        else:
            items = rows(c.execute("SELECT * FROM messages WHERE chat=? ORDER BY id DESC LIMIT ?",
                                   (chat, take + 1)))
        result.update(items=items[:take][::-1], more=len(items) > take)
    return result
