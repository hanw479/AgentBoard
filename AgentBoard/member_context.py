"""AP1 member projections. Only Prepared.identity and .data belong in a model request."""
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import islice
import json
import re

import bonds
import character
import growth
import model_access
import room_presence
import room_turns
from board import card_rows, clean, number, save_note, valid_member


def _profile(profiles, agent):
    profile = profiles.get(agent) if isinstance(agent, str) else None
    if not valid_member(agent, profile) or not profile.get("enabled", True):
        raise ValueError("成员不存在或尚未启用")
    return profile


def directory(c, profiles):
    """Local owner only. A visitor gets seat labels from the game, never this list."""
    versions = dict(c.execute("SELECT agent,version FROM avatars"))
    result = []
    for agent, profile in profiles.items():
        if not valid_member(agent, profile):
            raise ValueError("成员 ID 或档案格式无效")
        if profile.get("enabled", True):
            result.append(dict(id=agent, name=clean(profile.get("name"), 300),
                               avatar=versions.get(agent, ""), enabled=True))
    return result


@dataclass(frozen=True, repr=False)
class Prepared:
    identity: str
    data: dict
    _agent: str
    _members: tuple
    _restricted: bool
    _impressions: bool
    _version: tuple
    _notes: list
    _history: list
    _scene: str
    _campaigns: bool


def _version(profiles, members, seat_labels):
    # Profiles are JSON and have no revision column. Keep only a stamp of the
    # participating profiles, never a copy of their adapter settings.
    cards = [model_access.stamp(_profile(profiles, agent)) for agent in members]
    if seat_labels is not None:
        if not isinstance(seat_labels, dict) or set(seat_labels) != set(members):
            raise ValueError("公开席位与本局成员不符")
        seats = set()
        for member in members:
            label = seat_labels[member]
            match = re.fullmatch(r"([1-9]|1[0-2]) 号 · (.+)", label) if isinstance(label, str) else None
            if (not match or match[1] in seats or not label.isprintable()
                    or not match[2].strip() or match[2] != match[2].strip()):
                raise ValueError("公开席位编号重复或称呼无效")
            seats.add(match[1])
    labels = tuple(seat_labels[a] for a in members) if seat_labels is not None else ()
    return tuple(cards), labels


def _outside_audience(c, agent, audience, notes):
    """Batch negative checks only. A matching row still needs its complete, verified ancestry."""
    slots = ",".join("(?,?)" for _ in notes)
    versions = [n[k] for n in notes for k in ("key", "rev")]
    rows = c.execute(f"""WITH wanted(key,rev) AS (VALUES {slots})
        SELECT w.key,w.rev,e.action,l.author,l.present,p.first,p.second,r.mode,r.members
        FROM wanted w LEFT JOIN card_events e ON e.agent COLLATE BINARY=?
            AND e.key COLLATE BINARY=w.key AND e.rev=w.rev
        LEFT JOIN discussion_lines l ON l.topic=e.topic AND l.id=e.line
        LEFT JOIN discussion_pairs p ON p.topic=e.topic
        LEFT JOIN discussion_rosters r ON r.topic=e.topic""", (*versions, agent))
    denied = set()
    for key, rev, action, author, present, first, second, mode, raw in rows:
        # Undo records the primary only. Its source and its siblings' sources
        # must be resolved from the old batch, never from this outer join.
        if action == "撤销合并" or action is None and rev >= 3:
            continue
        if author != agent:
            denied.add(key)
            continue
        if mode is None:
            witnesses = [first, second] if first else room_turns.DEFAULT_PAIR
        else:
            try:
                witnesses = json.loads(present if mode == "free" else raw)
            except (ValueError, TypeError, RecursionError):
                denied.add(key)
                continue
        if not isinstance(witnesses, (list, tuple)) or any(member not in witnesses for member in audience):
            denied.add(key)
    return denied


def _legacy_keys(c, agent, notes):
    """Only ordinary group chat can inherit an old journal with no linked speech."""
    keys = {n["key"] for n in notes}
    slots = ",".join("?" for _ in keys)
    interview = any(r[1] == "interview" for r in c.execute("PRAGMA table_info(discussions)"))
    linked = c.execute(f"""SELECT DISTINCT e.key FROM card_events e JOIN discussions d ON d.id=e.topic
        LEFT JOIN discussion_lines l ON l.topic=e.topic AND l.id=e.line
        WHERE e.agent COLLATE BINARY=? AND e.key COLLATE BINARY IN ({slots})
        AND ({"d.interview=1 OR" if interview else ""} l.id IS NOT NULL)""", (agent, *keys))
    return keys.difference(r[0] for r in linked)


def _permission(c, agent, members, *, ordinary=False):
    audience = set(members)

    @lru_cache(maxsize=32)
    def roster(topic):
        return room_turns.checked_roster(c, topic)

    def verified(note):
        try:
            for topic, line in growth.source_lines(c, agent, note):
                row = c.execute("""SELECT author,present FROM discussion_lines
                                   WHERE topic=? AND id=?""", (topic, line)).fetchone()
                if not row or row["author"] != agent:
                    return False
                witnesses, mode = roster(topic)
                if mode == "free":
                    witnesses = room_presence.witnesses(row["present"], witnesses, agent)
                elif row["present"] is not None:
                    return False
                if not audience.issubset(witnesses):
                    return False
        except ValueError:
            # An incomplete pre-upgrade journal is still readable by the owner.
            return False
        return True

    @lru_cache(maxsize=1)
    def can_batch():
        # Old archives can lack either roster table. Keep the normal verifier
        # responsible for every permission decision in those workspaces.
        return room_turns._tables(c) == {"discussion_pairs", "discussion_rosters"}

    def select(rows):
        valid = (n for n in rows if isinstance(n["body"], str) and 1 <= len(n["body"]) <= 240
                 and isinstance(n["key"], str) and 1 <= len(n["key"]) <= 48
                 and type(n["rev"]) is int and n["rev"] > 0)
        while batch := list(islice(valid, 128)):
            personal = [n for n in batch if n["scope"] in ("group_self", "trait") and n["writer"] == "agent"]
            denied = _outside_audience(c, agent, audience, personal) if len(personal) > 1 and can_batch() else set()
            legacy = _legacy_keys(c, agent, personal) if ordinary and personal else set()
            for n in batch:
                if n["scope"] == "shared" and n["writer"] == "user":
                    yield n
                elif n["scope"] in ("group_self", "trait") and n["writer"] == "agent":
                    if n["key"] in legacy or n["key"] not in denied and verified(n):
                        yield n

    return growth.NoteFilter(select)


def _visible_notes(c, agent, allowed, *, shared_only=False):
    scopes = (("shared", 12), ("trait", len(growth.TRAITS)), ("group_self", 3))
    for scope, limit in scopes[:1] if shared_only else scopes:
        rows = card_rows(c, agent, scope, -1)
        yield from islice(growth.visible_notes(rows, allowed), limit)


def _interview_members(agent, members):
    return (isinstance(members, (list, tuple)) and 2 <= len(members) <= 6 and agent in members
            and all(isinstance(k, str) for k in members) and len(set(members)) == len(members))


def interview_notes(c, profiles, agent, members, *, topic=None):
    """Host-side full notes for speak/edit checks. Ratings omit topic and never move a cursor."""
    if not _interview_members(agent, members):
        raise ValueError("采访需要 2 至 6 位不同的在场成员")
    for member in members:
        _profile(profiles, member)
    allowed = _permission(c, agent, members)
    card = list(_visible_notes(c, agent, allowed))
    older = []
    if topic and topic.get("review"):
        older = growth.review(c, agent, topic=topic, allowed=allowed, recent={n["key"] for n in card})
    return {"role_card": card, "review_notes": older}


def interview_current(c, agent, members, turn):
    """Complement the host's topic, profile and bond checks inside the speech transaction."""
    if not _interview_members(agent, members) or tuple(members) != tuple(turn.get("members", members)):
        return False
    allowed = _permission(c, agent, members)
    return (growth.inputs_current(c, agent, turn)
            and all(allowed(n) for n in turn.get("card_inputs", {}).values()))


def prepare(c, profiles, agent, members, *, scene, restricted=True, impressions=False, seat_labels=None,
            workspace_campaign=False):
    """The host supplies all recipients, including the speaker, before each request."""
    if (scene not in ("game", "social", "interview", "review", "campaign") or type(restricted) is not bool
            or type(impressions) is not bool or not isinstance(members, (list, tuple))
            or not 1 <= len(members) <= 12 or agent not in members):
        raise ValueError("场景或在场成员无效")
    members = tuple(members)
    version = _version(profiles, members, seat_labels)
    if not restricted and len(set(members)) != len(members):
        raise ValueError("同一成员重复入座，无法使用跨席记忆")
    data, notes, history = {}, [], []
    campaign = scene == "campaign"
    campaigns = not campaign or workspace_campaign is True
    if campaign and (impressions or seat_labels is not None):
        raise ValueError("战役仅可使用获准的成员记忆和共同经历")
    if not restricted and (campaign or len(members) >= 2 and scene in ("game", "interview")):
        # Campaign-only hosts can predate workspace tables or have no board at all.
        # A missing journal cannot establish witnesses for a personal observation.
        tables = set()
        if campaign and c is not None:
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not campaign or {"notes", "card_meta"} <= tables:
            journal = {"card_events", "discussion_lines", "discussions"}
            shared_only = campaign and (len(members) < 2 or not journal <= tables or not any(
                r[1] == "present" for r in c.execute("PRAGMA table_info(discussion_lines)")))
            notes = list(_visible_notes(c, agent, _permission(c, agent, members), shared_only=shared_only))
        if notes:
            data["role_card"] = [{k: n[k] for k in ("key", "body", "scope")} for n in notes]
        if not campaign or len(members) >= 2 and {"bond_memories", "bond_witnesses"} <= tables:
            history = [item for item in bonds.context(c, agent, members, profiles=profiles, campaigns=campaigns)
                       if item["kind"] == "event" or impressions]
        for item in history:
            visible = dict(kind=item["kind"], body=item["body"])
            if item["kind"] == "impression":
                peer = item["peer"]
                visible["peer"] = (seat_labels[peer] if scene == "game" and seat_labels is not None
                                   else profiles[peer]["name"])
            data.setdefault("shared_history", []).append(visible)
    return Prepared(character.public_identity(profiles[agent]), data, agent, members,
                    restricted, impressions, version, notes, history, scene, campaigns)


def current(c, profiles, prepared, members, *, restricted=True, impressions=False, seat_labels=None):
    """The host also checks its own game/topic and source versions in this transaction."""
    if (not isinstance(prepared, Prepared) or not isinstance(members, (list, tuple))
            or tuple(members) != prepared._members or restricted is not prepared._restricted
            or impressions is not prepared._impressions):
        return False
    try:
        version = _version(profiles, members, seat_labels)
        previous, labels = prepared._version
        if labels != version[1] or any(not model_access.matches(old, profiles[member])
                                       for old, member in zip(previous, members, strict=True)):
            return False
        if prepared._scene == "campaign":
            # Re-evaluate the bounded input, including newly shared or revoked records.
            current_input = prepare(c, profiles, prepared._agent, members, scene="campaign",
                                    restricted=restricted, impressions=impressions, seat_labels=seat_labels,
                                    workspace_campaign=prepared._campaigns)
            return replace(prepared, _version=version) == current_input
    except ValueError:
        return False
    notes = {n["key"]: n for n in prepared._notes}
    allowed = _permission(c, prepared._agent, members)
    return (growth.inputs_current(c, prepared._agent, {"card_inputs": notes})
            and all(allowed(n) for n in prepared._notes) and bonds.current(c, prepared._history, profiles=profiles))


def copies(text, prepared):
    """Additional guard for private observations in any player-visible response field."""
    if prepared._scene == "campaign":
        # No verbatim transfer into a durable campaign journal, including GM secrets.
        return bonds.copies(text, prepared._notes + prepared._history)
    private = [item for item in prepared._history if item["kind"] == "impression"]
    private.extend(n for n in prepared._notes if n["scope"] != "shared")
    return bonds.copies(text, private)


def review_key(room, turn):
    """A review always points to the same public round, even after the note is forgotten."""
    return f"复盘 #{room} · {turn}"


def confirm_review(c, profiles, *, agent, source, origin, body, rev=0):
    """The host verifies and consumes the owner's pending suggestion under this same lock."""
    # The table catalog itself consumes directory(), so defer the reverse dependency.
    import public_rounds

    _profile(profiles, agent)
    if source != "game" or not isinstance(origin, dict) or set(origin) != {"room", "round"}:
        raise ValueError("复盘来源无效")
    room, turn = number(origin["room"]), number(origin["round"])
    number(rev, 0)
    body = clean(body, 240)
    options = public_rounds.personal_options(c, profiles, room, agent)
    if not any(row["round"] == turn and row["witnesses"].count(agent) == 1 for row in options):
        raise ValueError("无法核实本人参加的已结算轮次")
    key = review_key(room, turn)
    label = f"对局 #{room} · 第 {turn} 轮"
    if rev and not c.execute("""SELECT 1 FROM notes JOIN card_meta USING(agent,key)
            WHERE agent=? AND key=? AND scope='self' AND writer='agent' AND source=?""",
            (agent, key, label)).fetchone():
        raise ValueError("原复盘已被修改或删除")
    return save_note(c, agent, key, body, label, rev, "self", "agent")
