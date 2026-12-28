"""Offline verification of sealed historical tables and their strategy notebooks."""
import sqlite3

from game_archive import (ArchiveError, LEGACY_COLUMNS, MissingTableExtension, ROOM_COLUMNS,
                          read_room)
from legacy_tables import known_instance, owns_instance


def matches_source(table, key, created, first_body, first_time):
    """The first retained revision must belong to the original settled seat."""
    if table.status != "ended" or getattr(table, "snapshot_version", 1) != 1:
        return False
    player = next((p for p in table.players if p.get("instance") == key), None)
    if not player or not owns_instance(getattr(table, "game_type", "wolf"), key, player["agent"]):
        return False
    mind = table.minds[str(player["id"])]
    # A pre-version notebook may retain only an edited baseline.
    return (mind.get("lesson_status") == "saved" and bool(mind["lesson"]) and
            (first_time != created or first_body == mind["lesson"]))


def _sources(c, tables, profiles):
    if "wolf_lessons" not in tables:
        if "wolf_lesson_versions" in tables:
            raise ValueError("旧经验缺少原表，请恢复完整的备份。")
        return {}
    if "wolf_lesson_versions" in tables:
        earliest = """SELECT l.instance,l.source,l.room,l.created,l.edited,
                             v.body AS initial_body,v.changed AS initial_time
                      FROM wolf_lessons l LEFT JOIN wolf_lesson_versions v
                      ON v.lesson=l.id AND v.version=1"""
    else:
        earliest = """SELECT instance,source,room,created,edited,body AS initial_body,
                             coalesce(edited,created) AS initial_time FROM wolf_lessons"""
    checked, lessons = set(), {}
    for entry in c.execute(earliest):
        key, room = entry["instance"], entry["room"]
        if key not in checked:
            if not known_instance(key, profiles):
                raise ValueError("旧经验无法核对归属，请恢复原有成员档案和所需的本机扩展。")
            checked.add(key)
        created, first, edited = entry["created"], entry["initial_time"], entry["edited"]
        if (not isinstance(created, str) or not isinstance(first, str) or not isinstance(entry["initial_body"], str)
                or first != created and not (isinstance(edited, str) and created < first <= edited)):
            raise ValueError("旧经验的初始版本不完整，请检查备份。")
        if entry["source"] == "host":
            if room is not None:
                raise ValueError("手写经验不能占用对局来源。")
        elif entry["source"] == "agent" and type(room) is int:
            lessons.setdefault(room, []).append(entry)
        else:
            raise ValueError("玩家经验来源无效。")
    return lessons


def verify_rooms(c, tables, profiles):
    """Verify a backup copy without creating, editing or reattaching historical notes."""
    columns = ROOM_COLUMNS
    if "game_type" not in {r["name"] for r in c.execute("PRAGMA table_info(wolf_rooms)")}:
        columns = LEGACY_COLUMNS
    try:
        lessons = _sources(c, tables, profiles)
    except (sqlite3.Error, UnicodeError):
        # SQLite's decoding errors may quote the original private note.
        raise ValueError("旧经验无法读取，请检查备份。") from None
    count, damaged = 0, []
    for row in c.execute(f"SELECT {columns} FROM wolf_rooms ORDER BY id"):
        count += 1
        room = row["id"]
        entries = lessons.pop(room, ())
        try:
            table = read_room(row)
        except MissingTableExtension:
            raise
        except ArchiveError:
            damaged.append(room)
            continue
        if any(p["agent"] is not None and p["agent"] not in profiles for p in table.players):
            raise ValueError("房间存在缺少档案的成员。")
        for entry in entries:
            if not matches_source(table, entry["instance"], entry["created"],
                                  entry["initial_body"], entry["initial_time"]):
                raise ValueError("玩家经验和来源房间不匹配。")
    if lessons:
        raise ValueError("玩家经验找不到来源房间。")
    return count, damaged
