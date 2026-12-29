"""Offline backups for AgentBoard. Never replace an existing database or directory.

python backup.py create [--db PATH] [--profiles PATH]
python backup.py verify BACKUP_DIR [--legacy]
python backup.py restore BACKUP_DIR NEW_DIR [--legacy]

--legacy accepts a trusted, closed pair of project.db and profiles.json from
before manifests existed. Backups contain private, unencrypted local data.
"""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from functools import wraps
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory
import time
import uuid

import character
import model_access
import experiences
import room_turns
import private_turns
import wolf_memory
from game_usage import valid_measurement
from board import valid_member


DATABASE = "project.db"
PROFILES = "profiles.json"
INTERFACES = model_access.catalog_path(PROFILES).name
MANIFEST = "manifest.json"
BACKUP_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9]{6}-[0-9a-f]{8}")
REQUIRED = {
    "tasks": "id goal owner result status",
    "posts": "id author target task reply_to body ts",
    "receipts": "agent post",
    "states": "agent task progress next_step rev",
    "notes": "agent key body source rev updated",
    "card_meta": "agent key scope writer",
    "card_events": "id agent topic line action key rev previous body ts",
    "avatars": "agent version image",
    "conversations": "id agent title updated",
    "messages": "id chat role body ts",
    "discussions": "id title status speaker budget count generation ready reason",
    "discussion_lines": "id topic author body ts",
    "wolf_rooms": "id created size status result data",
}
# Foreign key checks alone cannot detect a lost REFERENCES declaration.
FOREIGN_KEYS = {
    "posts": {("task", "tasks", "id"), ("reply_to", "posts", "id")},
    "receipts": {("post", "posts", "id")},
    "card_meta": {("agent", "notes", "agent"), ("key", "notes", "key")},
    "messages": {("chat", "conversations", "id")},
    "discussion_lines": {("topic", "discussions", "id")},
    "discussion_pairs": {("topic", "discussions", "id")},
    "discussion_rosters": {("topic", "discussions", "id")},
    "discussion_passes": {("topic", "discussions", "id"), ("user_line", "discussion_lines", "id")},
    "private_turns": {("message", "messages", "id"), ("chat", "conversations", "id")},
    "private_operations": {("message", "private_turns", "message")},
    "private_note_ids": {("agent", "notes", "agent"), ("key", "notes", "key")},
    "game_usage": {("room", "wolf_rooms", "id")},
    "game_review_candidates": {("room", "wolf_rooms", "id")},
    "wolf_lesson_versions": {("lesson", "wolf_lessons", "id")},
}
# Early databases have none of these. Check each feature when present.
OPTIONAL = {
    "discussion_pairs": "topic first second",
    "discussion_rosters": "topic members mode",
    "discussion_passes": "topic turn author user_line",
    "private_turns": "message agent chat request_id new_chat status attempt version",
    "private_operations": "message op_id step name object_id signature result",
    "chat_list_versions": "agent revision",
    "private_note_ids": "id agent key",
    "note_epochs": "agent generation",
    "card_reviews": "agent turns cursor",
    "game_usage": "room provider model action outcome retry elapsed_ms input_chars estimated_input_tokens "
                  "input_tokens output_tokens total_tokens",
    "wolf_lessons": "id instance body source room created edited",
    "wolf_lesson_versions": "lesson version body changed restored_from",
    "game_review_candidates": "room agent rev",
}


class BackupError(ValueError):
    """Expected errors only contain information safe for the local UI."""


def _require(condition, message):
    if not condition:
        raise BackupError(message)


def _safe_errors(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except BackupError:
            raise
        except sqlite3.Error:
            raise BackupError("数据库无法读取或核验失败，请检查文件和占用情况。") from None
        except OSError:
            raise BackupError("本机文件操作失败，请检查路径、权限及可用空间。") from None
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
            raise BackupError("备份内容无效，请检查角色档案和数据文件。") from None
    return wrapper


def _linked(path):
    try:
        attrs = path.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISLNK(attrs.st_mode) or
            bool(getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _local(path):
    """Reject network shares, alternate streams, symlinks and Windows junctions."""
    path = Path(path)
    _require(not path.drive.startswith("\\\\") and ".." not in path.parts and
             all(":" not in part for part in path.parts if part != path.anchor),
             "请使用本机目录，不支持网络共享和跳转路径。")
    path = path.absolute()
    for part in (*reversed(path.parents), path):
        _require(not _linked(part), "请选择本机普通目录和文件，不支持符号链接或目录联接。")
    return path


def _file(path):
    path = _local(path)
    _require(path.is_file(), "缺少本地数据库、角色档案或备份文件。")
    return path


def _root(db):
    return _local(_local(db).parent / "backups")


def _new_folder(path):
    path = _local(path)
    _require(not path.exists() and path.parent.is_dir(), "请选择父目录已存在的全新目录，禁止覆盖现有文件。")
    return path


def _json(data):
    def unique(items):
        obj = dict(items)
        _require(len(obj) == len(items), "档案或备份清单中存在重复字段。")
        return obj
    obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique)
    json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf8")
    return obj


def _profiles(path):
    profiles = _json(path.read_bytes())
    error = "角色档案缺失或格式错误，无法验证可恢复性。"
    _require(isinstance(profiles, dict) and profiles, error)
    for key, profile in profiles.items():
        _require(valid_member(key, profile), error)
        if profile.get("enabled", True):
            character.validate(character.fields(profile))
            tools = profile.get("task_tools")
            _require(isinstance(tools, list) and set(tools) <= {"create", "claim", "resolve"}, error)
    _require(any(p.get("enabled", True) for p in profiles.values()), error)
    return profiles


def _schema(c):
    _require([r[0] for r in c.execute("PRAGMA integrity_check")] == ["ok"], "数据库完整性检查未通过。")
    tables = {r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    error = "备份缺少工作区需要的表或字段。"
    _require(REQUIRED.keys() <= tables, error)
    _require(("private_turns" in tables) == ("private_operations" in tables), error)
    _require("wolf_lesson_versions" not in tables or "wolf_lessons" in tables, error)
    for name, columns in {**REQUIRED, **OPTIONAL}.items():
        if name in tables:
            actual = {r["name"] for r in c.execute(f"PRAGMA table_info({name})")}
            _require(set(columns.split()) <= actual, error)
    for name, expected in FOREIGN_KEYS.items():
        if name in tables:
            actual = {(r["from"], r["table"], r["to"] or "id")
                      for r in c.execute(f"PRAGMA foreign_key_list({name})")}
            _require(expected <= actual, "数据库缺少必要的外键约束。")
    _require(c.execute("PRAGMA foreign_key_check").fetchone() is None, "数据库外键关联检查未通过。")
    # Older copies may lack partial unique indexes. Startup must be able to rebuild them.
    checks = [
        ("进行中的任务", "SELECT 1 FROM tasks WHERE status='doing' AND owner IS NOT NULL GROUP BY owner"),
    ]
    if "wolf_lessons" in tables:
        checks.append(("旧对局自动经验", "SELECT 1 FROM wolf_lessons WHERE source='agent' GROUP BY room,instance"))
    if "private_turns" in tables:
        checks.append(("进行中的私聊", "SELECT 1 FROM private_turns WHERE status='running' GROUP BY agent"))
    for label, query in checks:
        _require(c.execute(query + " HAVING count(*)>1 LIMIT 1").fetchone() is None,
                 f"备份中存在重复的{label}，无法重建唯一索引。")
    return tables


def _private_receipts(c, tables):
    """Check the replay journal before it can resume any interrupted request."""
    error = "私聊操作回执与工作区不匹配。"
    invalid = c.execute("""SELECT 1 FROM private_turns t LEFT JOIN conversations a ON a.id=t.chat
        LEFT JOIN messages m ON m.id=t.message WHERE a.agent IS NOT t.agent OR m.chat IS NOT t.chat
        OR m.role IS NOT 'user' OR t.attempt<1 OR t.new_chat NOT IN (0,1)
        OR (t.status='completed') != EXISTS(
            SELECT 1 FROM private_operations o WHERE o.message=t.message AND o.name='finish') LIMIT 1""")
    _require(invalid.fetchone() is None, error)
    for turn in c.execute("SELECT request_id,attempt FROM private_turns"):
        _require(private_turns.valid_request_id(turn["request_id"]) and type(turn["attempt"]) is int, error)
    has_links = "reply_to" in {r["name"] for r in c.execute("PRAGMA table_info(messages)")}
    current, op_id, step, finished = None, 0, 0, False
    for op in c.execute("""SELECT t.agent,t.chat,o.* FROM private_operations o
                          JOIN private_turns t ON t.message=o.message ORDER BY o.message,o.op_id"""):
        agent, name, target = op["agent"], op["name"], op["object_id"]
        if op["message"] != current:
            current, op_id, step, finished = op["message"], 0, 0, False
        _require(not finished and type(op["op_id"]) is int and op["op_id"] == op_id+1
                 and type(op["step"]) is int and op["step"] > step and type(target) is int and target > 0, error)
        op_id, step = op["op_id"], op["step"]
        result = json.loads(op["result"])
        _require(private_turns.valid_receipt(name, op["signature"], result), error)
        if name in ("remember", "forget", "write_card"):
            _require("private_note_ids" in tables, error)
            row = c.execute("""SELECT n.rev FROM private_note_ids i JOIN notes n USING(agent,key)
                             WHERE i.id=? AND i.agent=?""", (target, agent)).fetchone()
            rev = result.get("rev")
            _require(row and type(rev) is int and 0 < rev <= row["rev"], error)
        elif name in ("finish", "checkpoint"):
            _require(type(result.get("rev")) is int and result["rev"] == target and c.execute(
                "SELECT 1 FROM states WHERE agent=? AND rev>=?", (agent, target)).fetchone(), error)
            if name == "finish":
                finished = True
                reply = result.get("message")
                column = "reply_to" if has_links else "NULL"
                answer = c.execute(f"SELECT {column} FROM messages WHERE id=? AND chat=? AND role='assistant'",
                                   (reply, op["chat"])).fetchone()
                _require(reply > current and answer and answer[0] in (None, current), error)
        elif name == "ack":
            _require(result.get("ack") == target and c.execute(
                "SELECT 1 FROM receipts WHERE agent=? AND post=?", (agent, target)).fetchone(), error)
        else:
            _require(name in ("create", "claim", "resolve", "post"), error)
            post = result.get("post")
            record = c.execute("SELECT task FROM posts WHERE id=? AND author=?", (post, agent)).fetchone()
            _require(type(post) is int and record, error)
            _require((post if name == "post" else record["task"]) == target, error)
            if name in ("create", "claim"):
                _require(result.get("task") == target, error)


def _relations(c, tables, profiles):
    owners = {
        "tasks": "owner", "posts": "author target", "receipts": "agent", "states": "agent",
        "notes": "agent", "card_meta": "agent", "card_events": "agent", "avatars": "agent",
        "conversations": "agent", "discussions": "speaker", "discussion_lines": "author",
        "private_turns": "agent", "chat_list_versions": "agent", "note_epochs": "agent",
        "card_reviews": "agent", "private_note_ids": "agent", "discussion_pairs": "first second",
        "game_review_candidates": "agent",
    }
    for table, columns in owners.items():
        if table in tables:
            for column in columns.split():
                for (agent,) in c.execute(f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL"):
                    if table == "discussion_lines" and agent == "我":
                        continue
                    _require(agent in profiles, "数据库中的成员缺少对应角色档案。")
    invalid = [
        """SELECT 1 FROM states s LEFT JOIN tasks t ON t.id=s.task
           WHERE s.task IS NOT NULL AND (t.id IS NULL OR t.owner IS NOT s.agent)""",
        """SELECT 1 FROM card_events e LEFT JOIN discussions d ON d.id=e.topic
           LEFT JOIN discussion_lines l ON l.id=e.line
           WHERE (e.topic IS NOT NULL AND d.id IS NULL) OR
                 (e.line IS NOT NULL AND (l.id IS NULL OR l.topic IS NOT e.topic OR l.author IS NOT e.agent))""",
    ]
    try:
        room_turns.validate_archive(c, profiles)
    except ValueError:
        raise BackupError("群聊成员、发言或讨论方式与来源不符。旧话题请核对原成员档案和配套本机扩展。") from None
    if "reply_to" in {r["name"] for r in c.execute("PRAGMA table_info(messages)")}:
        invalid.append("""SELECT 1 FROM messages r LEFT JOIN messages q ON q.id=r.reply_to
                          WHERE r.reply_to IS NOT NULL AND (q.chat IS NOT r.chat OR q.role IS NOT 'user'
                          OR q.id>=r.id OR r.role NOT IN ('assistant','error'))""")
    if "private_turns" in tables:
        _private_receipts(c, tables)
    if "wolf_lesson_versions" in tables:
        invalid.extend([
            """SELECT 1 FROM wolf_lesson_versions v GROUP BY lesson
               HAVING min(version)!=1 OR max(version)!=count(DISTINCT version)
                  OR count(*)!=count(DISTINCT version)""",
            """SELECT 1 FROM wolf_lesson_versions
               WHERE typeof(version)!='integer' OR typeof(body)!='text' OR typeof(changed)!='text'
                  OR (restored_from IS NOT NULL AND (typeof(restored_from)!='integer' OR restored_from<1
                      OR restored_from>=version OR body IS NOT (SELECT h.body FROM wolf_lesson_versions h
                      WHERE h.lesson=wolf_lesson_versions.lesson AND h.version=wolf_lesson_versions.restored_from)))""",
            """SELECT 1 FROM wolf_lessons l WHERE l.body IS NOT
               (SELECT v.body FROM wolf_lesson_versions v WHERE v.lesson=l.id ORDER BY version DESC LIMIT 1)""",
        ])
    for query in invalid:
        _require(c.execute(query + " LIMIT 1").fetchone() is None, "工作区记录关联不一致。")
    for (previous,) in c.execute("SELECT previous FROM card_events"):
        _require(isinstance(json.loads(previous), list), "历史角色档案无法读取。")


def _rooms(c, tables, profiles):
    """Verify both archive generations without starting a workspace or creating old tables."""
    try:
        counts = wolf_memory.verify_rooms(c, tables, profiles)
    except ValueError as exc:
        raise BackupError(str(exc)) from None
    if "game_review_candidates" in tables:
        import game_review
        try:
            game_review.validate(c, profiles, damaged=counts[1])
        except ValueError:
            raise BackupError("复盘建议与原局的公开结算或成员不符。") from None
    return counts


def _valid_usage(c, tables):
    if "game_usage" not in tables:
        return True
    try:
        return all(valid_measurement(row) for row in c.execute("SELECT * FROM game_usage"))
    except (sqlite3.Error, UnicodeError):
        return False


def _afterparty(c, tables, profiles, damaged):
    """Check cross-module bindings without constructing a live Workspace or resuming any operation."""
    import ap_actions
    import ap_feed
    import ap_host
    import discussion

    discussion.validate(c)
    required = set(ap_actions.ALL_TABLES + ap_feed.ALL_TABLES) | {
        "ap_host_requests", "game_review_candidates", "discussion_interviews"}
    if not tables.intersection(required):
        return  # Prior to AP1. The backup must remain byte-for-byte usable by its original version.
    _require(required <= tables, "散场记录、复盘或操作回执表不完整。")
    ap_host.validate_receipts(c)
    ap_feed.validate(c, ap_host.Context(c, profiles, restoring=True, damaged=damaged))
    ap_actions.validate(c)
    # These references intentionally outlive a forgotten memory, but must still
    # identify the same committed room or the same native interview.
    _require(not c.execute("""SELECT 1 FROM ap_feed_ended e LEFT JOIN wolf_rooms r ON e.room=r.id
                              WHERE e.removed=0 AND r.status IS NOT 'ended' LIMIT 1""").fetchone(),
             "散场索引缺少已结束的原局。")
    for row in c.execute("""SELECT a.request_key,h.request_id,h.operation
                            FROM ap_action_requests a LEFT JOIN ap_host_requests h ON h.room=a.room_id
                            WHERE a.action='invite.consume'"""):
        _require(row["operation"] == "game.new"
                 and ap_actions.request_key(row["request_id"]) == row["request_key"],
                 "已使用的邀约与开局回执不符。")
    # Feed and action writes share a request namespace. Stream the table
    # of user-visible receipt IDs and check the action primary key, without a cross join.
    for request_id, in c.execute("SELECT request_id FROM ap_feed_requests"):
        _require(not c.execute("SELECT 1 FROM ap_action_requests WHERE request_key=?",
                               (ap_actions.request_key(request_id),)).fetchone(),
                 "散场记录的操作编号重复。")
    for row in c.execute("""SELECT a.topic_id,a.mode,d.memory_id,d.source_rev,d.draft,
                            i.memory_id AS bound,i.rev,i.host,i.guest,i.prompt,l.body
                            FROM ap_action_requests a JOIN ap_action_drafts d ON d.id=a.item_id
                            LEFT JOIN discussion_interviews i ON i.topic=a.topic_id
                            LEFT JOIN discussion_lines l ON l.id=i.question_line
                            WHERE a.action='interview.start'"""):
        draft = json.loads(row["draft"])
        members, mode = room_turns.roster(c, row["topic_id"])
        _require((row["memory_id"], row["source_rev"]) == (row["bound"], row["rev"])
                 and members == draft["members"] and mode == row["mode"]
                 and row["host"] == draft.get("host", members[0]) and row["guest"] == draft.get("guest")
                 and draft["question"].strip() == (row["prompt"] or row["body"] or ""),
                 "采访凭据与保存的话题不符。")


def _verify_copy(folder, identity):
    profiles = _profiles(folder / PROFILES)
    entries = model_access.catalog(folder / PROFILES)
    missing = any(p.get("model_ref") is not None and
                  (not isinstance(p["model_ref"], str) or p["model_ref"] not in entries)
                  for p in profiles.values())
    profiles = model_access.resolve(profiles, entries)
    uri = (folder / DATABASE).as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as c:
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA trusted_schema=OFF")
        tables = _schema(c)
        _relations(c, tables, profiles)
        count, damaged = _rooms(c, tables, profiles)
        try:
            experiences.validate(c, profiles, set(damaged))
        except ValueError:
            raise BackupError("共同经历或关系记忆的来源、成员或内容不符。") from None
        try:
            _afterparty(c, tables, profiles, set(damaged))
            import ab6_store
            ab6_store.validate(c, tables, profiles, set(damaged))
            import away_store
            away_store.validate(c, tables)
        except ValueError:
            raise BackupError("散场操作、来源或任务凭据不完整。") from None
        warnings = []
        if missing:
            warnings.append("已保留角色档案，部分接入引用缺失，无法完整恢复。请修复绑定后重新备份。")
        if damaged:
            warnings.append("已保留异常房间原文，无法完整恢复。请试恢复更早的有效备份。")
        if not _valid_usage(c, tables):
            warnings.append("已保留异常用量记录，无法完整恢复。请试恢复更早的有效备份。")
    return dict(id=identity, rooms=count, profiles=len(profiles), tables=len(tables),
                verified=not warnings, damaged_rooms=damaged, warning="".join(warnings))


def _digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _manifest(folder):
    names = [DATABASE, PROFILES]
    if (folder / INTERFACES).exists():
        names.append(INTERFACES)
    return dict(version=2 if INTERFACES in names else 1,
                files={name: _digest(folder / name) for name in names})


def _sqlite_copy(source, destination):
    # Unlike file copying, SQLite's backup API sees committed WAL pages.
    deadline = time.monotonic() + 30
    def check_busy(status, remaining, total):
        if status in (5, 6) and time.monotonic() >= deadline:
            raise BackupError("数据库持续被占用，请稍后重试备份。")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=8)) as src, \
            closing(sqlite3.connect(destination)) as dst:
        src.backup(dst, pages=256, progress=check_busy, sleep=0.1)
        dst.execute("PRAGMA journal_mode=DELETE").fetchone()


@contextmanager
def _staging(destination=None):
    # Publish only after every check succeeds. No merge, inplace restore or file replacement.
    target = _new_folder(destination) if destination is not None else None
    with TemporaryDirectory(prefix=".agentboard-", dir=target.parent if target else None) as temp:
        folder = Path(temp) / "copy"
        folder.mkdir(mode=0o700)
        yield folder
        if target:
            folder.rename(_new_folder(target))


def _copy_pair(source, folder, *, legacy=False):
    for suffix in ("-wal", "-shm", "-journal"):
        _require(not _local(source / (DATABASE + suffix)).exists(),
                 "备份含数据库临时文件，请从原工作区重新创建独立备份。")
    manifest = _local(source / MANIFEST)
    if legacy:
        _require(not manifest.exists(), "已有备份清单，请使用标准核验方式。")
    else:
        contents = _json(_file(manifest).read_bytes())
        _require(isinstance(contents, dict) and type(contents.get("version")) is int and
                 contents["version"] in (1, 2), "备份清单版本无法识别。")
    has_directory = not legacy and contents["version"] == 2
    _require(_local(source / INTERFACES).exists() == has_directory, "接入目录与备份清单不符。")
    if has_directory:
        shutil.copyfile(_file(source / INTERFACES), folder / INTERFACES)
    for name in (DATABASE, PROFILES):
        shutil.copyfile(_file(source / name), folder / name)
    if not legacy:
        _require(contents == _manifest(folder), "备份文件与清单不符，请更换完整备份。")


@_safe_errors
def create_local_backup(db, profiles):
    """Snapshot the configured pair, run a temporary restore, then publish locally."""
    db, profiles = _file(db), _file(profiles)
    _require(not db.samefile(profiles), "数据库和角色档案需分别指定。")
    root = _root(db)
    root.mkdir(mode=0o700, exist_ok=True)
    identity = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f-") + uuid.uuid4().hex[:8]
    with _staging(root / identity) as folder:
        directory = _local(model_access.catalog_path(profiles))
        raw = profiles.read_bytes()
        entries = _file(directory).read_bytes() if directory.exists() else None
        _sqlite_copy(db, folder / DATABASE)
        _require(_file(profiles).read_bytes() == raw and
                 (_file(directory).read_bytes() if directory.exists() else None) == entries,
                 "备份期间角色档案有变动，请重试。")
        (folder / PROFILES).write_bytes(raw)
        if entries is not None:
            (folder / INTERFACES).write_bytes(entries)
        (folder / MANIFEST).write_text(json.dumps(_manifest(folder)), encoding="utf8")
        report = verify_backup(folder)
    return {**report, "id": identity}


@_safe_errors
def list_local_backups(db):
    root = _root(db)
    if not root.exists():
        return []
    return sorted((p.name for p in root.iterdir()
                   if BACKUP_ID.fullmatch(p.name) and not _linked(p) and p.is_dir()), reverse=True)


@_safe_errors
def trial_local_backup(db, backup_id):
    _require(isinstance(backup_id, str) and BACKUP_ID.fullmatch(backup_id), "无效的本机备份编号。")
    return verify_backup(_root(db) / backup_id)


@_safe_errors
def verify_backup(backup_dir, *, legacy=False):
    """Restore to a disposable directory. Never open the archived DB in place."""
    source = _local(backup_dir)
    with _staging() as folder:
        _copy_pair(source, folder, legacy=legacy)
        return _verify_copy(folder, source.name)


@_safe_errors
def restore_backup(backup_dir, destination, *, legacy=False):
    """Only a previously nonexistent directory may receive the validated pair."""
    source, target = _local(backup_dir), _new_folder(destination)
    _require(source not in target.parents, "恢复目录不能位于原备份内。")
    with _staging(target) as folder:
        _copy_pair(source, folder, legacy=legacy)
        report = _verify_copy(folder, source.name)
        _require(report["verified"], report["warning"])
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="AgentBoard 本机备份和恢复。副本含隐私，请勿公开。")
    commands = parser.add_subparsers(dest="action", required=True)
    create = commands.add_parser("create", help="在数据库同级 backups 目录创建并试恢复备份")
    create.add_argument("--db", type=Path, default=Path(__file__).with_name(DATABASE))
    create.add_argument("--profiles", type=Path, help="默认读取所选数据库同级的 profiles.json")
    for action, help_text in (("verify", "在临时目录试恢复"), ("restore", "仅恢复到全新目录")):
        command = commands.add_parser(action, help=help_text)
        command.add_argument("backup_dir", type=Path)
        if action == "restore":
            command.add_argument("destination", type=Path)
        command.add_argument("--legacy", action="store_true", help="仅读取可信、已关闭且没有清单的旧文件对")
    args = parser.parse_args(argv)
    try:
        if args.action == "create":
            report = create_local_backup(args.db, args.profiles or args.db.parent / PROFILES)
        elif args.action == "verify":
            report = verify_backup(args.backup_dir, legacy=args.legacy)
        else:
            report = restore_backup(args.backup_dir, args.destination, legacy=args.legacy)
    except BackupError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["verified"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
