"""Local AgentBoard UI. Only loopback clients and same-origin writes are accepted."""
import argparse
from contextlib import closing, contextmanager
from importlib import import_module

import ab6_contract
import chat_pages
import private_turns
import model_access
import openai_model
import character
import growth
import bonds
import experiences
import ap_host
import ab6_host
import away_host
import portraits
from extensions import local
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
import threading
from urllib.parse import urlsplit, parse_qs
import uuid
import webbrowser

from board import Board, PROFILES, encode, rows, number, first_agent, read_profiles, read_raw_profiles, valid_member_id
from live import ROOT, model_for
from model_protocol import parse_json
from discussion import Discussion
from game_service import Games
from game_catalog import eligible as table_eligible
from game_registry import GAMES, CAMPAIGNS
from member_context import review_key
from online import Online
from live_text import LiveText

FIELDS = {"model": "", "steps": 8, "timeout": 120,
          "instructions": "", "task_tools": []}
WEB_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations(
 id INTEGER PRIMARY KEY, agent TEXT NOT NULL, title TEXT NOT NULL,
 updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS messages(
 id INTEGER PRIMARY KEY, chat INTEGER NOT NULL REFERENCES conversations,
 role TEXT NOT NULL, body TEXT NOT NULL, ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS by_chat ON messages(chat,id);
"""


def settings_fields(provider):
    if local and local.uses_effort(provider):
        return dict(FIELDS, effort="low")
    return FIELDS


def settings(values, active, provider=None):
    expected = set(settings_fields(provider))
    if not isinstance(values, dict) or set(values) != expected:
        raise ValueError("参数不完整")
    for key, lo, hi in (("steps", 1, 32), ("timeout", 10, 600)):
        if type(values[key]) is not int or not lo <= values[key] <= hi:
            raise ValueError(f"{key} 应在 {lo} 至 {hi} 之间")
    model = values["model"]
    if not isinstance(model, str) or (model or active) and not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,99}", model):
        raise ValueError("请填写有效的模型 ID")
    if not isinstance(values["instructions"], str) or len(values["instructions"]) > 800:
        raise ValueError("补充指令最多 800 字")
    tools = values["task_tools"]
    if not isinstance(tools, list) or any(t not in ("create","claim","resolve") for t in tools):
        raise ValueError("无效的任务权限")
    return values


def _review_origins(c, agent, events, notes=()):
    """Annotate only the exact accepted version, including paged card history."""
    originals = {(e["key"], e["rev"]): e for e in events["items"]
                 if e["agent"] == agent and e["topic"] is None and e["line"] is None}
    current = {(n["key"], n["rev"]): n for n in notes if n["writer"] == "agent"}
    if not originals and not current:
        return
    for key, rev, room, turn, kind in c.execute("""
            SELECT r.saved_key,r.saved_rev,r.room,r.round,g.game_type
            FROM game_review_candidates r JOIN wolf_rooms g ON g.id=r.room
            WHERE r.agent COLLATE BINARY=? AND r.request_id IS NOT NULL AND g.status='ended'""", (agent,)):
        if key != review_key(room, turn):
            continue
        for versions in (originals, current):
            if (key, rev) in versions:
                versions[key, rev]["review_origin"] = dict(room=room, round=turn, game_type=kind)


def _inbox_reader():
    """Partial installs and the earlier workbench must remain usable."""
    path = ROOT / "arcade_inbox.py"
    if not path.is_file() or path.resolve() != path:
        return None
    try:
        module = import_module("arcade_inbox")
        if Path(module.__file__).resolve() == path and callable(module.handle):
            return module.handle
    except Exception:
        # As with AB6, a broken optional install must not prevent startup.
        return None


_INBOX = _inbox_reader()


def _inbox_scope(command, enabled):
    """Only pass local owner queries to the reader. C validates search and paging."""
    if (not isinstance(command, dict) or command.keys() != {"action", "payload"}
            or not isinstance(command["payload"], dict)):
        raise ab6_contract.Fault()
    payload = command["payload"]
    if command["action"] == "inbox.list":
        if (payload.keys() - {"source", "participants", "q", "limit", "cursor"}
                or payload.get("source", "all") not in ("mine", "group", "dm", "all")):
            raise ab6_contract.Fault()
        members = payload.get("participants", [])
        if not isinstance(members, list):
            raise ab6_contract.Fault()
        if len(members) > 16:
            raise ab6_contract.Fault("limit")
    elif command["action"] == "inbox.detail":
        key = payload.get("key")
        if (payload.keys() - {"key", "cursor", "limit"} or not isinstance(key, dict)
                or not ab6_contract.positive(key.get("id")) or key.get("source") not in ("mine", "group", "dm")):
            raise ab6_contract.Fault()
        mine = key["source"] == "mine"
        if key.keys() != ({"source", "id", "member"} if mine else {"source", "id"}):
            raise ab6_contract.Fault()
        members = [key["member"]] if mine else []
    else:
        raise ab6_contract.Fault()
    if not all(valid_member_id(member) for member in members) or len(set(members)) != len(members):
        raise ab6_contract.Fault()
    if not enabled.issuperset(members):
        raise ab6_contract.Fault("forbidden")


class Workspace:
    def __init__(self, db, profiles=PROFILES):
        self.db, self.profiles = db, profiles
        self.lock = threading.RLock()
        self.running = {}
        self.pending_failures = {}
        self.live = LiveText()
        self._preview_sources = {}
        Board(db, first_agent(self.config()), profiles)
        with self.conn() as c:
            c.executescript(WEB_SCHEMA)
            private_turns.initialize(c)
            chat_pages.initialize(c)
        self.room = Discussion(self)
        self.afterparty = ap_host.Afterparty(self)
        self.games = Games(self)
        self.ab6 = ab6_host.Host(self)
        self.campaigns = mount_campaigns(db, self.config)
        for campaign in self.campaigns.values():
            campaign.workspace_lock = self.lock
        self.online = Online(self)
        self.away = away_host.Host(self)

    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.db, timeout=8)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def config(self):
        return read_profiles(self.profiles)

    @contextmanager
    def _configuration_write(self):
        # Serialize with role edits, including saves by a second workspace process.
        with self.lock, model_access.writing(self.profiles):
            with self.conn() as c:
                c.execute("BEGIN IMMEDIATE")
                before = self.config()
                yield
                self.away.role_changed(c, before, self.config())
            self.ab6.refresh_authority()

    def access(self, command):
        if not isinstance(command, dict):
            raise ValueError("设置请求无效")
        action = command.get("action")
        if action == "permissions":
            return model_access.permissions(self.profiles, command)
        if action in ("get", "catalog"):
            return model_access.Directory(self.profiles).handle(command)
        with self._configuration_write():
            if action == "tools":
                return model_access.permissions(self.profiles, command)
            return model_access.Directory(self.profiles).handle(command)

    def save(self, agent, values):
        """Compatibility for local Python callers with an unmanaged legacy role."""
        with self._configuration_write():
            profiles = read_raw_profiles(self.profiles)
            if agent not in profiles:
                raise ValueError("未知成员")
            p = profiles[agent]
            if "model_ref" in p:
                raise ValueError("请在角色设置中重新载入接入参数")
            keep_card = isinstance(values, dict) and "instructions" not in values
            if keep_card:
                values = {**values, "instructions": p.get("instructions", "")}
            updates = settings(values, p.get("enabled", True), p.get("provider"))
            if keep_card:
                del updates["instructions"]
            p.update(updates)
            if p.get("provider") and p["provider"] != "openai":
                if not local:
                    raise ValueError("此成员使用的本机扩展未安装，已保留原配置。")
                local.validate(agent, p)
            return self._store(profiles)

    def _store(self, profiles):
        model_access.store(self.profiles, profiles)
        return {"saved": True}

    def save_card(self, agent, values, base):
        with self._configuration_write():
            profiles = read_raw_profiles(self.profiles)
            if agent not in profiles:
                raise ValueError("未知成员")
            profile = profiles[agent]
            # Check only optional fields the client saw or is replacing. A legacy
            # seven-field save cannot clear them or overwrite a concurrent change.
            optional = {key for key in character.OPTIONAL for card in (base, values)
                        if isinstance(card, dict) and key in card}
            if base != character.fields(profile, optional=optional):
                raise ValueError("角色卡已在别处更新，请先复制草稿，再撤销更改以加载新版")
            updated = character.validate(values)
            for key in values:
                profile.pop(key, None)
            profile.update(updated)
            return self._store(profiles)

    def preview(self, key, event, records=()):
        """Called under the workspace lock. Authorize each draft on first use and after edits."""
        if not event or not records:
            self._preview_sources.pop(key, None)
        else:
            versions = {r["id"]: r["rev"] for r in records}
            if self._preview_sources.get(key) != versions:
                with self.conn() as c:
                    if not bonds.current(c, records):
                        return
                self._preview_sources[key] = versions
        self.live.publish(key, event)

    def bonds(self, data, *, writing=False):
        with self.lock:
            with self.conn() as c:
                c.execute("PRAGMA foreign_keys=ON")
                c.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
                if not writing:
                    return experiences.preview(c, self.config(), data)
                if not isinstance(data, dict):
                    raise ValueError("记忆操作格式无效")
                private = (data.get("kind") == "impression" if data.get("action") == "save" else
                           type(data.get("id")) is int and 0 < data["id"] < 2**63 and bool(c.execute(
                               "SELECT 1 FROM bond_memories WHERE id=? AND kind='impression'",
                               (data["id"],)).fetchone()))
                result, removed, scheduled = self.afterparty.change_memory(c, data)
            self.afterparty.revision += 1
            if private:
                self.ab6.private_edits += 1
            if removed:
                self.invalidate_memories(removed)
            if scheduled:
                self.afterparty.notify()
            return result

    def invalidate_memories(self, removed):
        self.ab6.cards.clear()
        for key, versions in list(self._preview_sources.items()):
            if removed.intersection(versions):
                self.preview(key, None)
        self.afterparty.cancel_invalid()

    def memory(self, data):
        with self.lock:
            b = Board(self.db, data["agent"], self.profiles)
            if data.get("action") == "delete":
                return b._delete_note(data.get("key"), data.get("rev"), True)
            if data.get("action") != "save":
                raise ValueError("无效的记忆操作")
            return b._save_note(data.get("key"), data.get("body"), data.get("source") or "用户设定",
                                data.get("rev", 0), data.get("scope", "private"), "user")

    def undo_merge(self, request):
        with self.lock, self.conn() as c:
            if set(request) != {"action", "agent", "event"} or request["action"] != "undo":
                raise ValueError("无效的记忆撤销请求")
            if request["agent"] not in self.config():
                raise ValueError("未知成员")
            c.execute("BEGIN IMMEDIATE")
            return growth.undo(c, request["agent"], number(request["event"]))

    def avatar(self, agent, value):
        image = portraits.decode(value) if value is not None else None
        with self.lock:
            with self.conn() as c:
                if agent not in self.config():
                    raise ValueError("未知成员")
                if image is None:
                    changed = c.execute("DELETE FROM avatars WHERE agent=?", (agent,)).rowcount
                else:
                    changed = c.execute("INSERT OR REPLACE INTO avatars VALUES(?,?,?)",
                                        (agent, uuid.uuid4().hex, image)).rowcount
            if changed:
                self.ab6.directory_epoch = uuid.uuid4().hex
                if agent in self.ab6.workers.members:
                    self.ab6.workers.invalidate()
        return {"saved":True}

    def backup(self, request=None):
        # Never accept a database path or overwrite the active workspace via HTTP.
        import backup
        with self.lock:
            if request is None:
                return {"backups": backup.list_local_backups(self.db)}
            if request.get("agent") not in self.config():
                raise ValueError("未知成员")
            action = request.get("action")
            if action == "create" and set(request) == {"agent","action"}:
                return backup.create_local_backup(self.db, self.profiles)
            if action == "trial" and set(request) == {"agent","action","id"} and isinstance(request["id"], str):
                return backup.trial_local_backup(self.db, request["id"])
            raise ValueError("无效的备份操作")

    def inbox(self, command):
        if _INBOX is None:
            return ab6_contract.fail("unavailable")
        try:
            with self.lock:
                profiles = self.config()
                enabled = frozenset(k for k, p in profiles.items() if p.get("enabled", True))
                _inbox_scope(command, enabled)
                # Never call state() here. Chat reads can flush a pending
                # failure and missing room IDs can resolve to the latest room.
                uri = Path(self.db).resolve().as_uri() + "?mode=ro"
                with closing(sqlite3.connect(uri, uri=True, timeout=1)) as c:
                    c.row_factory = sqlite3.Row
                    c.execute("PRAGMA query_only=ON")
                    c.execute("BEGIN")
                    try:
                        result = _INBOX(c, command, actor="我", enabled=enabled)
                    finally:
                        c.rollback()
                # A second workbench may have replaced the profile file.
                if self.config() != profiles:
                    return ab6_contract.fail("conflict")
                return result
        except ab6_contract.Fault as exc:
            return ab6_contract.fail(exc.code)
        except (OSError, sqlite3.Error):
            return ab6_contract.fail("storage")
        except Exception:
            # Adapter errors can include private content or paths.
            return ab6_contract.fail("unavailable")

    def state(self, agent, chat, view, take=80, *, before=0, after=0, full=False, version=""):
        with self.lock, self.conn() as c:
            team = self.config()
            if agent is None:
                agent = first_agent(team)
            if agent not in team:
                raise ValueError("未知成员")
            agents = {}
            for key, profile in team.items():
                provider = profile.get("provider", "")
                member = dict(name=profile.get("name", key), enabled=profile.get("enabled", True))
                if view in ("games", "afterparty"):
                    member["tableEligible"] = table_eligible(key, profile)
                if view not in ("games", "afterparty"):
                    member["available"] = (openai_model.eligible(profile) if provider == "openai"
                                           else bool(local and provider and profile.get("model")))
                elif view == "afterparty" and model_access.unavailable(profile):
                    # AP1 permits some non-table characters to be interviewed. Only
                    # report the additional denial when the current binding requires it.
                    member["available"] = False
                look = model_access.artwork(key, profile, local)
                if look.get("portrait") not in FILES:
                    look.pop("portrait", None)
                member.update(look)
                agents[key] = member
            if view == "chat":
                private_turns.flush_failure(self, agent)
                c.execute("BEGIN")
            for row in c.execute("SELECT agent,version FROM avatars"):
                if row["agent"] in agents:
                    agents[row["agent"]]["avatar"] = row["version"]
            if view == "afterparty":
                # A lightweight revision signal. Polling cannot create tasks, mark
                # posts read, or issue a game or model command.
                fields = ("name", "enabled", "avatar", "portrait", "tableEligible", "available")
                directory = {key: {k: member[k] for k in fields if k in member}
                             for key, member in agents.items()}
                return dict(agent=agent, agents=directory, revision=self.afterparty.revision,
                            tableSizes={g.key:g.sizes for g in GAMES.values()})
            if view == "chat":
                page = chat_pages.page(c, agent, chat, take, before=before, after=after, full=full,
                                       version=version, agents=agents, running=self.running.copy())
                if page.get("same"):
                    return page
            data = {"agent": agent, "agents": agents, "running": self.running.copy(),
                    "chats": rows(c.execute("SELECT * FROM conversations WHERE agent=? "
                                            "ORDER BY updated DESC,id DESC", (agent,)))}
            if view == "games":
                data["items"]=[]
            elif view == "room":
                c.execute("BEGIN")
                data.update(self.room.state(c, chat, take, anchor=before))
                if data["room"]:
                    data["bond_lines"] = experiences.markers(c, data["room"]["id"], data["items"])
                    data["event_id"], data["event_count"] = c.execute(
                        "SELECT max(id),count(*) FROM card_events WHERE topic=?",
                        (data["room"]["id"],)).fetchone()
            elif view == "chat":
                data.update(page)
                private_turns.annotate(c, agent, chat, data["items"] + data.get("patches", []))
            elif view == "board":
                data["items"] = rows(c.execute("SELECT * FROM posts ORDER BY id DESC LIMIT 200"))[::-1]
            elif view == "tasks":
                data["items"] = rows(c.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT 200"))
            elif view == "card":
                board = Board(self.db, agent, self.profiles)
                c.execute("BEGIN")
                data["events"] = growth.history(c,agent=agent)
                data["bonds"] = experiences.history(c, agents, agent)
                if "relationship_story" in self.ab6.features:
                    data["ab6_card"] = self.ab6.card_pass(agent, team)
                data["card"] = character.fields(board.team[agent], optional=character.OPTIONAL)
                data["prompts"] = {
                    "private":{"system":board.chat_system(), "memory":board.card_context(c)},
                    "group":{"system":board.chat_system(group=True), "memory":board.card_context(c, True)}}
                data["items"] = rows(c.execute("""SELECT n.*,coalesce(m.scope,'recall') scope,
                    coalesce(m.writer,'legacy') writer FROM notes n LEFT JOIN card_meta m USING(agent,key)
                    WHERE n.agent=? AND n.body IS NOT NULL
                    ORDER BY CASE WHEN m.writer='user' THEN 0 WHEN m.scope IS NOT NULL THEN 1 ELSE 2 END,
                    n.updated DESC,n.rowid DESC""",(agent,)))
                _review_origins(c, agent, data["events"], data["items"])
                row = c.execute("SELECT * FROM states WHERE agent=?", (agent,)).fetchone()
                data["checkpoint"] = dict(row) if row else None
            elif view == "memory":
                data["items"] = rows(c.execute("SELECT * FROM notes WHERE agent=? AND body IS NOT NULL "
                                               "ORDER BY updated DESC,rowid DESC LIMIT 200", (agent,)))
                row = c.execute("SELECT * FROM states WHERE agent=?", (agent,)).fetchone()
                data["checkpoint"] = dict(row) if row else None
            else:
                raise ValueError("未知视图")
            return data

    def send(self, agent, chat, text, request_id=None, *, resume=False, expected_attempt=None):
        if type(resume) is not bool:
            raise ValueError("无效的继续标志")
        return private_turns.send(self, agent, chat, text, request_id, resume=resume,
                                  expected_attempt=expected_attempt)

    def reply(self, board, chat, text, history, request_id):
        return private_turns.reply(self,board,chat,text,history,request_id,model_for)


def campaign_files(games, reserved):
    files = {}
    for game in games:
        for suffix, mime in ((".html", "text/html"), (".js", "text/javascript"),
                             (".css", "text/css"), (".svg", "image/svg+xml")):
            url = game.page if suffix == ".html" else game.page + suffix
            if url in reserved or url in files:
                raise ValueError("战役页面与已有入口冲突")
            files[url] = (game.key + suffix, mime)
    return files


def mount_campaigns(db, config, *, standalone=False):
    return {g.endpoint: g.factory(db, config, standalone=standalone) for g in CAMPAIGNS.values()}


FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
         "/online.js": ("online.js","text/javascript"), "/online.css": ("online.css","text/css"),
         "/cast.js": ("cast.js","text/javascript"), "/cast.css": ("cast.css","text/css"),
         "/millions.js": ("millions.js","text/javascript"), "/millions.css": ("millions.css","text/css"),
         "/games.js": ("games.js","text/javascript"), "/games.css": ("games.css","text/css"),
         "/growth.js": ("growth.js","text/javascript"), "/growth.css": ("growth.css","text/css"),
         "/cards.js": ("cards.js", "text/javascript"), "/cards.css": ("cards.css", "text/css"),
         "/style.css": ("style.css", "text/css")}


if local:
    _images = ROOT / "local_addons" / "web"
    for _url, _image in local.portraits.items():
        if (not re.fullmatch(r"/(?:crew/)?[A-Za-z0-9_-]+\.png", _url) or _url in FILES
                or _image != _images / _url.lstrip("/") or _image.resolve() != _image or not _image.is_file()):
            raise ValueError("本机扩展中的头像路径无效")
        FILES[model_access.image_url(_url)] = (_image, "image/png")

# Older processes keep their route table in memory while reading HTML from
# disk. Only a host that serves these modules should request them in its page.
_EXTENSIONS = ("model_access", "beacon", "usage", "maintenance", "room", "bonds", "ap_reactions", "ap_panel")
for _module in _EXTENSIONS:
    FILES[f"/{_module}.js"] = (_module + ".js", "text/javascript")
    FILES[f"/{_module}.css"] = (_module + ".css", "text/css")
_HOST_TAG = b'<meta name="agentboard-host" content="classic">'
FILES["/ap_host.js"] = ("ap_host.js", "text/javascript")
_HOST_ASSETS = b"\n".join(
    f'<link rel="stylesheet" href="/{name}.css"><script src="/{name}.js" defer></script>'.encode("ascii")
    for name in _EXTENSIONS
) + b'\n<script src="/ap_host.js" defer></script>'


def _arcade_assets():
    names = ("arcade_shell", "arcade_home", "arcade_messages", "arcade_relations", "arcade_host")
    paths = (ROOT / "web" / (name + suffix) for name in names for suffix in (".css", ".js"))
    if _INBOX is None or not all(p.is_file() and p.resolve() == p for p in paths):
        return ()
    return names


for _module in (*ab6_host.assets(), *away_host.assets(), *_arcade_assets()):
    FILES[f"/{_module}.js"] = (_module + ".js", "text/javascript")
    FILES[f"/{_module}.css"] = (_module + ".css", "text/css")
    _HOST_ASSETS += (f'\n<link rel="stylesheet" href="/{_module}.css">'
                     f'<script src="/{_module}.js" defer></script>').encode("ascii")

CAMPAIGN_FILES = campaign_files(CAMPAIGNS.values(), FILES)
FILES.update(CAMPAIGN_FILES)


class CampaignHost:
    """Optional loopback entry while a previous AgentBoard process is in use."""
    def __init__(self, db, profiles=PROFILES):
        def config():
            return read_profiles(profiles)
        self.campaigns = mount_campaigns(db, config, standalone=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data, status=200, mime="application/json", *, view_version=None, relation_version=None):
        body = data if isinstance(data, bytes) else encode(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime if mime.startswith("image/") else mime+"; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if view_version:
            self.send_header("X-AB6-View", view_version)
        if relation_version:
            self.send_header("X-AB6-Relation", relation_version)
        self.send_header("Cache-Control", "private, max-age=86400" if mime=="image/jpeg" else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        try:
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            # The owner changed pages and aborted a read. Never attempt a
            # second error response on a disconnected socket.
            self.close_connection = True

    def stream(self, workspace, q):
        view = q.get("view")
        agent = q.get("agent")
        chat = number(int(q.get("chat", 0)))
        if view not in ("room", "chat") or agent not in workspace.config():
            raise ValueError("无效的会话")
        if view == "chat":
            with workspace.conn() as c:
                if not c.execute("SELECT 1 FROM conversations WHERE id=? AND agent=?", (chat,agent)).fetchone():
                    raise ValueError("会话不属于此成员")
        key = (view, chat, agent if view == "chat" else "")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            for event in workspace.live.listen(key):
                line = ": alive" if event is None else "data: " + encode(event)
                self.wfile.write((line+"\n\n").encode())
                self.wfile.flush()
        except (ConnectionError, OSError):
            pass

    def handle_api(self, writing):
        host = f"127.0.0.1:{self.server.server_port}"
        workspace = self.server.workspace
        url = urlsplit(self.path)
        campaign = getattr(workspace, "campaigns", {}).get(url.path)
        upload = (getattr(workspace, "campaigns", {}).get("/api/campaign")
                  if writing and url.path == "/api/campaign/worldbook" and not url.query else None)
        try:
            if writing:
                size = int(self.headers.get("Content-Length", 0))
                limit = upload.book_limit if upload else 500000 if url.path == "/api/avatar" else 64000
                if limit < size <= 128000 and not self.headers.get("Transfer-Encoding"):
                    # Reply before discarding a small overrun. Closing with unread data
                    # can otherwise reset a Windows socket before the caller sees 400.
                    self.close_connection = True
                    self.respond({"error": "请求长度无效"}, 400)
                    self.connection.settimeout(0.25)
                    try:
                        self.rfile.read(size)
                    except OSError:
                        pass  # The rejection is already sent. This connection cannot be reused.
                    return
                if (self.headers.get("Transfer-Encoding") or not 0 < size <= limit
                        or upload and (self.headers.get("Content-Encoding")
                                       or len(self.headers.get_all("Content-Length", [])) != 1)):
                    raise ValueError("请求长度无效")
                # Unread request bytes can reset a Windows connection before the 403/404 arrives.
                body = self.rfile.read(size)
            if self.headers.get("Host") != host or (writing and (
                    self.headers.get("Origin") != "http://"+host or
                    self.headers.get_content_type() != "application/json")):
                return self.respond({"error": "只接受本机页面请求"}, 403)
            if upload:
                # Only this same-origin endpoint accepts a larger, raw World Info
                # file. Preserve duplicate keys and the byte-level source digest.
                if len(body) != size:
                    raise ValueError("世界书传输不完整，请重新选择文件")
                return self.respond(upload.upload_book(body))
            if isinstance(workspace, CampaignHost) and campaign is None and url.path not in CAMPAIGN_FILES:
                return self.respond({"error": "未找到"}, 404)
            if url.path == "/api/cast":
                return self.respond({"error": "桌游已改用工作台角色卡，请刷新页面。"}, 410)
            if writing:
                if url.path == "/api/inbox":
                    if not isinstance(workspace, Workspace):
                        return self.respond({"error": "未找到"}, 404)
                    if (self.client_address[0] != "127.0.0.1" or any(
                            len(self.headers.get_all(name, [])) != 1 for name in ("Host", "Origin", "Content-Type"))):
                        return self.respond({"error": "只接受本机页面请求"}, 403)
                    if (self.path != url.path or len(body) != size
                            or self.headers.get_all("Content-Encoding") or self.headers.get_all("Transfer-Encoding")
                            or self.headers.get_all("X-AB6-Card") or self.headers.get_all("X-AB6-Relation")
                            or self.headers.get_all("Content-Length") != [str(size)]
                            or self.headers.get_content_charset("utf-8") != "utf-8"):
                        raise ValueError("请求参数无效，请刷新后重试。")
                    try:
                        command = parse_json(body.decode("utf-8"))
                    except ValueError:
                        raise ValueError("请提供有效的 JSON 请求。") from None
                    return self.respond(workspace.inbox(command))
                if url.path in ("/api/game-usage", "/api/model-access", "/api/ab6", "/api/away", "/api/afterparty", "/api/game", "/api/bonds", "/api/room", "/api/card"):
                    if (len(body) != size or self.headers.get("Content-Encoding")
                            or len(self.headers.get_all("Content-Length", [])) != 1 or url.query):
                        raise ValueError("请求参数无效，请刷新后重试。")
                    try:
                        data = parse_json(body)
                    except ValueError:
                        raise ValueError("请提供有效的 JSON 请求。") from None
                else:
                    data = json.loads(body)
                if url.path == "/api/game-usage":
                    if (not isinstance(data, dict) or data.keys() != {"room", "god"}
                            or type(data["god"]) is not bool):
                        raise ValueError("用量查询无效")
                    return self.respond(workspace.games.statistics(number(data["room"]), data["god"]))
                if url.path == "/api/model-access":
                    return self.respond(workspace.access(data))
                if url.path == "/api/ab6":
                    proofs = self.headers.get_all("X-AB6-Card", [])
                    if len(proofs) > 1:
                        raise ValueError("角色卡视角无效")
                    proof = proofs[0] if proofs else None
                    versions = self.headers.get_all("X-AB6-Relation", [])
                    if len(versions) > 1 or versions and not re.fullmatch("[a-f0-9]{64}", versions[0]):
                        raise ValueError("关系版本无效")
                    relation = {"expected": versions[0] if versions else None}
                    # Never extend the workspace lock over archive discovery or socket writes.
                    if isinstance(data, dict) and data.get("action") == "campaign_album.candidates":
                        return self.respond(workspace.ab6.handle(data, card_pass=proof, relation=relation))
                    with workspace.lock:
                        result = workspace.ab6.handle(data, card_pass=proof, relation=relation)
                        mark = workspace.ab6.view_version(card=proof is not None and result["ok"])
                    return self.respond(result, view_version=mark,
                                        relation_version=relation.get("version") if result["ok"] else None)
                if url.path == "/api/away":
                    return self.respond(workspace.away.handle(data))
                if url.path == "/api/afterparty":
                    return self.respond(workspace.afterparty.handle(data))
                if url.path == "/api/game" and isinstance(data, dict) and data.get("action") == "new":
                    return self.respond(workspace.games.change(data))
                if campaign is not None and isinstance(data, dict):
                    return self.respond(campaign.change(data))
                if not isinstance(data, dict) or not isinstance(data.get("agent"), str):
                    raise ValueError("缺少成员")
                if url.path == "/api/events":
                    return self.respond(workspace.undo_merge(data))
                if url.path == "/api/backup":
                    return self.respond(workspace.backup(data))
                if url.path == "/api/online":
                    return self.respond(workspace.online.change(data))
                if url.path == "/api/game":
                    return self.respond(workspace.games.change(data))
                if url.path == "/api/bonds":
                    return self.respond(workspace.bonds(data, writing=True))
                if url.path == "/api/room":
                    if (data.get("action") == "interview"
                            or data.keys() & {"transaction", "interview", "source", "host", "guest", "question"}):
                        raise ValueError("请从已确认的共同经历发起采访。")
                    if data["agent"] not in workspace.config():
                        raise ValueError("未知成员")
                    if "threshold" in data and data["threshold"] is None:
                        raise ValueError("自由聊天需要有效的发言门槛")
                    if {"members", "mode", "threshold"} & data.keys():
                        if ("first" in data or "second" in data or not isinstance(data.get("members"), list)
                                or not isinstance(data.get("mode", "round"), str)):
                            raise ValueError("请使用有序的群聊成员名单和有效的讨论方式")
                    return self.respond(workspace.room.change(data.get("action"), data.get("topic", 0),
                                        data.get("text", ""), data.get("budget", 6), data.get("first", ""),
                                        data.get("unlimited", False), data.get("rounds"), data.get("second"),
                                        data.get("members"), data.get("mode"), data.get("threshold")))
                if url.path == "/api/send":
                    return self.respond(workspace.send(data["agent"], data.get("chat"), data.get("text"),
                                                       data.get("request_id"), resume=data.get("resume",False),
                                                       expected_attempt=data.get("expected_attempt")))
                if url.path == "/api/avatar" and "image" in data:
                    return self.respond(workspace.avatar(data["agent"],data["image"]))
                if url.path == "/api/card":
                    return self.respond(workspace.save_card(data["agent"], data.get("values"), data.get("base")))
                if url.path == "/api/memory":
                    return self.respond(workspace.memory(data))
                if url.path == "/api/settings":
                    # The old panel may update only a still-unmanaged profile.
                    if "model_ref" in workspace.config().get(data["agent"], {}):
                        return self.respond({"error": "设置已更新，请从角色设置重新载入。"}, 409)
                    if isinstance(data.get("values"), dict) and "instructions" in data["values"]:
                        raise ValueError("请在角色卡中保存补充指令")
                    return self.respond(workspace.save(data["agent"], data.get("values")))
            elif url.path == "/api/bonds":
                args = parse_qs(url.query, keep_blank_values=True, strict_parsing=True)
                if any(len(v) != 1 for v in args.values()):
                    raise ValueError("经历查询参数重复")
                return self.respond(workspace.bonds({k: v[0] for k, v in args.items()}))
            elif url.path == "/api/backup":
                return self.respond(workspace.backup())
            elif campaign is not None:
                params = parse_qs(url.query, keep_blank_values=True)
                if any(len(values) != 1 for values in params.values()):
                    raise ValueError("战役查询参数重复")
                q = {k: v[0] for k, v in params.items()}
                if "avatar" in q:
                    if set(q) != {"avatar", "v"}:
                        raise ValueError("成员头像查询参数无效")
                    image = campaign.thumbnail(q["avatar"], q["v"])
                    if not isinstance(image, bytes) or not image.startswith(portraits.PNG):
                        return self.respond({"error": "未找到"}, 404)
                    return self.respond(image, mime="image/png")
                if "checkpoint" in q:
                    if set(q) != {"id", "checkpoint"}:
                        raise ValueError("存档点查询参数无效")
                    return self.respond(campaign.checkpoint(q["id"], number(int(q["checkpoint"]))))
                return self.respond(campaign.state(q.get("id", ""), q.get("reveal") == "1"))
            elif url.path == "/api/game-catalog":
                return self.respond({"games": [dict(g.public(), **workspace.games.cast(game_type=g.key))
                                                for g in GAMES.values()],
                                     "campaigns": [g.public() for g in CAMPAIGNS.values()]})
            elif url.path == "/api/game":
                q = {k:v[0] for k,v in parse_qs(url.query).items()}
                with workspace.lock:
                    info = workspace.games.state(number(int(q.get("room", 0)), 0),
                                                 q.get("god") == "1", include_usage=False)
                    info["online"]=workspace.online.info()
                return self.respond(info)
            elif url.path in ("/api/avatar","/api/events"):
                q = {k:v[0] for k,v in parse_qs(url.query).items()}
                with workspace.conn() as c:
                    if url.path == "/api/avatar":
                        row = c.execute("SELECT image FROM avatars WHERE agent=? AND version=?",
                                        (q.get("agent"),q.get("v"))).fetchone()
                        if row:
                            return self.respond(row["image"],mime="image/png")
                        return self.respond({"error":"未设置头像"},404)
                    topic = number(int(q["topic"])) if "topic" in q else None
                    before = number(int(q["before"])) if "before" in q else None
                    c.execute("BEGIN")
                    events = growth.history(c,q.get("agent"),topic,before)
                    if not topic and q.get("agent"):
                        _review_origins(c, q["agent"], events)
                    return self.respond(events)
            elif url.path in FILES:
                filename, mime = FILES[url.path]
                page = (ROOT/"web"/filename).read_bytes()
                if url.path == "/":
                    page = page.replace(_HOST_TAG, _HOST_ASSETS, 1)
                return self.respond(page, mime=mime)
            elif url.path in ("/api/state", "/api/stream"):
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                if url.path == "/api/stream":
                    return self.stream(workspace, q)
                if q.get("full", "0") not in ("0","1"):
                    raise ValueError("无效的导出标志")
                with workspace.lock:
                    result = workspace.state(
                        q.get("agent"), number(int(q.get("chat", 0)),0), q.get("view", "chat"),
                        number(int(q.get("take", 80))), before=number(int(q.get("before", 0)),0),
                        after=number(int(q.get("after", 0)),0), full=q.get("full")=="1", version=q.get("version",""))
                    mark = None
                    if q.get("ab6") in ("public", "card"):
                        mark = workspace.ab6.view_version(card=q["ab6"] == "card" and "ab6_card" in result)
                return self.respond(result, view_version=mark)
            self.respond({"error": "未找到"}, 404)
        except ap_host.AutomationChanged as exc:
            self.respond({"error": str(exc)}, 409)
        except (ValueError, OverflowError) as exc:
            self.respond({"error": str(exc)}, 400)
        except (OSError, sqlite3.Error):
            self.respond({"error": "本地文件读写失败，请检查权限和数据库状态。"}, 500)

    def do_GET(self):
        self.handle_api(False)

    def do_POST(self):
        self.handle_api(True)


def initialize_profiles(root, *, standalone=False):
    """Bootstrap only a brand-new default workspace. A restore needs its original IDs."""
    target = root / "profiles.json"
    if target.exists() or target.is_symlink():
        return
    if any(root.glob("project.db*")):
        if standalone:
            # Existing offline campaigns remain accessible without a profile.
            return
        raise ValueError("检测到已有工作区，请恢复配套的 profiles.json。")
    sample = root / "profiles.example.json"
    if sample.is_symlink():
        raise ValueError("离线成员样例不能是链接。")
    raw = sample.read_bytes()
    team = parse_json(raw.decode("utf-8-sig"))
    first_agent(team)
    if any(set(p) != {"name", "task_tools"} or not isinstance(p["name"], str)
           or not p["name"].strip() or not isinstance(p["task_tools"], list)
           or any(t not in ("create", "claim", "resolve") for t in p["task_tools"])
           for p in team.values()):
        raise ValueError("首次启动只能使用不含模型连接的离线成员样例。")
    # Publish one complete file. Never replace a profile created concurrently.
    temporary = NamedTemporaryFile(dir=root, prefix=".profiles-", suffix=".json", delete=False)
    try:
        with temporary as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        if os.name == "nt":
            os.rename(temporary.name, target)  # Windows refuses an existing destination.
        else:
            os.link(temporary.name, target)
    except FileExistsError:
        pass
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="AgentBoard 本地界面")
    parser.add_argument("--port", type=int, help="工作台默认 8765，单独跑团默认自动分配本机端口")
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--campaigns-only", action="store_true", help="只启动本机跑团入口，不打开工作台数据库或联机服务")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--profiles", type=Path, help="指定独立的成员档案，默认优先使用数据库同目录的 profiles.json")
    args = parser.parse_args()
    default_workspace = args.db is None and args.profiles is None
    args.db = args.db or ROOT / "project.db"
    sibling = args.db.with_name("profiles.json")
    # A restored project.db is always paired with its own file. Keep the old
    # default for a standalone, differently named scratch DB with no sibling.
    profiles = args.profiles or (sibling if sibling.exists() or args.db.name == "project.db" else PROFILES)
    port = args.port if args.port is not None else (0 if args.campaigns_only else 8765)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        if args.open and not args.campaigns_only and args.db == ROOT / "project.db" and not args.profiles:
            import urllib.request
            url = f"http://127.0.0.1:{port}/"
            with urllib.request.urlopen(url+"api/state", timeout=3) as res:
                state = json.load(res)
                if state.get("agent") in state.get("agents", {}):
                    webbrowser.open(url)
                    return
        raise
    with server:
        if default_workspace:
            initialize_profiles(ROOT, standalone=args.campaigns_only)
        server.workspace = (CampaignHost if args.campaigns_only else Workspace)(args.db, profiles)
        url = f"http://127.0.0.1:{server.server_port}/" + ("trpg" if args.campaigns_only else "")
        print(f"AgentBoard  {url}   Ctrl+C 停止服务", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            for service in server.workspace.campaigns.values():
                service.shutdown()
            if not args.campaigns_only:
                server.workspace.afterparty.shutdown()
                server.workspace.games.shutdown()
                server.workspace.ab6.workers.shutdown()
                with server.workspace.lock:
                    server.workspace.online.stop()


if __name__ == "__main__":
    main()
