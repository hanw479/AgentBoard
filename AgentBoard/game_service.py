"""Local table manager: isolated model calls, snapshot persistence and cancellation."""
from copy import deepcopy
from functools import partial
import sqlite3
import threading
from types import SimpleNamespace

from board import encode, number
from db_writes import require_one
from game_archive import (ArchiveError, MissingTableExtension, ROOM_COLUMNS, ROOM_HEADER,
                          dump_table, load_table, read_room, room_header, unresolved_seats)
from live import model_for
from game_registry import game_spec
# Keep the original engine aliases available to existing callers.
from werewolf import Table, DECKS
from millions import Table as MillionTable
from game_catalog import eligible, players, seats_for
from game_rules import play_tool, REVIEW_RULES
from model_protocol import matches
from openai_model import ChatError, OpenAIModel, checked_call
import bonds
import game_review
import member_context
import game_usage

# Use the same snapshot check before paying for a turn and in the atomic UPDATE.
# A damaged room can be superseded even if its original payload is still intact.
_SAVED_ROOM = """id=? AND id=(SELECT MAX(id) FROM wolf_rooms) AND game_type=? AND size=?
                 AND CAST(status AS BLOB) IS ? AND CAST(result AS BLOB) IS ?
                 AND CAST(data AS BLOB)=?"""


class ArchiveConflict(ValueError):
    """The stored room no longer matches the local table."""

    def __init__(self):
        super().__init__("房间存档已变更，已阻止覆盖。请重新打开工作区核对。")


class _NotSent(RuntimeError):
    """No request left the adapter. This is neither a bad move nor a billable call."""


def model_prompt(table):
    """Get this seat's view before trimming. Older payments may predate the ordinary window."""
    payload=table.prompt()
    if (payload.get("game_type")=="millions" and table.status=="playing"
            and len(payload["history"])>=40):
        payload["history"]=table.visible(payload["seat"])
    return payload


def _bid_history(payload):
    """Keep official evidence and the last eight public remarks, never summarize across seats."""
    seat=payload["seat"]
    visible=[r for r in payload["history"] if
             (r["ch"]=="public" and r["to"]==0) or (r["ch"]=="dm" and r["to"]==seat)]
    remarks=0
    kept=[]
    for row in reversed(visible):
        if row["ch"]=="dm":
            kept.append(row)
            continue
        if row["author"]:
            remarks+=1
            if remarks>8:
                continue
        elif (row["day"]!=payload["round"] and
              row["period"] not in ("亮牌结算","终局") and
              not (row["period"]=="答复买退" and "已支付" in row["text"])):
            continue
        kept.append(row)
    return reversed(kept)


def model_input(payload):
    """Compress the engine's seat projection. Never forward a legacy long-term persona."""
    body = dict(payload)
    body.pop("_identity", None)
    if "players" in body:
        body["players"] = []
        for player in payload["players"]:
            row = {k:v for k,v in player.items() if k not in ("peer", "instance")}
            if "agent" in row:
                row["agent"] = bool(row["agent"])
            body["players"].append(row)
    if "mind" in body:
        body["mind"] = {k:v for k,v in payload["mind"].items() if k in ("reads", "note", "day", "period")}
    if "history" in body:
        lines = _bid_history(body) if body.get("game_type") == "millions" else body["history"]
        body["history"] = [{k:v for k,v in row.items() if k not in ("ts", "channel")} for row in lines]
    return body


def _scope(table):
    agents = [p["agent"] for p in table.players if p["agent"]]
    members = list(dict.fromkeys(agents))
    social = getattr(table, "snapshot_version", 1) == 2 and getattr(table, "social", False) is True
    restricted = (len(members) < 2 or len(agents) != len(members) or any(p.get("peer") for p in table.players)
                  or len(agents) != len(table.players) and not social or table.status == "scoring")
    scope = dict(restricted=restricted, impressions=social and not restricted)
    if scope["impressions"]:
        # Resolve opinions against this deal, even after two profiles acquire the same name.
        scope["seat_labels"] = {p["agent"]: f"{p['id']} 号 · {p['name']}"
                                for p in table.players if p["agent"]}
    return members, scope


def _request(table, prepared, facts):
    if facts:
        payload = game_review.prompt(table, facts)
    else:
        payload = dict(model_prompt(table))
        for field in ("role_card", "shared_history"):
            if field in prepared.data:
                payload[field] = prepared.data[field]
    payload["_identity"] = prepared.identity
    return payload


def play(team, controller, payload, cancel):
    profile = team.get(controller)
    if not eligible(controller, profile):
        raise RuntimeError("该游戏成员的模型服务已更改，请核对成员档案")
    action = payload["action"]
    review = action["op"] == "review"
    rules = REVIEW_RULES if review else game_spec(payload.get("game_type", "wolf")).rules
    # Only an approved projection reaches the adapter. It is never added to the table.
    identity = payload.get("_identity", "")
    messages = [dict(role="system", content=rules+"\n"+identity),
                dict(role="user", content=encode(model_input(payload)))]
    spec = play_tool(action, payload.get("settlements", ()))
    if isinstance(cancel, game_usage.Attempt):
        cancel.measure(messages[1]["content"])
    try:
        model = model_for(SimpleNamespace(team={controller:profile}, me=controller))
    except ValueError as exc:
        raise RuntimeError("模型设置不可用") from exc
    model.cancel = cancel
    model.on_text = lambda _:None
    verify = None
    if isinstance(cancel, game_usage.Attempt):
        model.on_usage = cancel.on_usage
        verify = getattr(cancel, "verify", None)
    try:
        response = checked_call(model, messages, [spec], verify)
    except ChatError as exc:
        # Cancellation can interrupt connect before the second verification runs.
        if verify is not None and cancel.is_set() and isinstance(model, OpenAIModel) and not model.calls:
            raise _NotSent("本次行动已取消。") from exc
        raise
    if not isinstance(response, dict) or response.get("name") != "play":
        raise ValueError("无效的游戏响应")
    args = response.get("arguments")
    if not isinstance(args, dict) or not matches(args, spec["parameters"]):
        raise ValueError("无效的游戏行动")
    return args


class StaleContext(RuntimeError):
    """The unlocked model call no longer has the same authorized inputs."""


class CopiedContext(StaleContext):
    """The reply echoed the contents of the authorized context."""


class UnresolvedSeat(ValueError):
    """Safe, public diagnosis for a missing controller, without exposing an ID."""


def _require_owners(table, profiles):
    seats = set(unresolved_seats(table, profiles))
    seats.update(p["id"] for p in table.players if p["agent"] and
                 not eligible(p["agent"], profiles.get(p["agent"])))
    if seats:
        labels = "、".join(str(i) for i in sorted(seats))
        raise UnresolvedSeat(f"请先恢复第 {labels} 席对应的原成员档案和本机扩展。原局已保留。")


def _apply(draft, seat, args, prepared, facts, profile):
    """Keep suggestions out of the engine, including its view and replay log."""
    texts = [args.get(k, "") for k in ("text", "note", "suggestion")]
    texts.extend(row["judgment"] for row in args.get("reads", ()))
    fields = [text for text in texts if text]
    if len(fields) > 1:
        fields.append("".join(fields))
    # Authorized as model input does not mean the whole memory can be
    # archived as speech, seat notes or a suggestion. Check split fields too.
    records = [row for key in ("role_card", "shared_history") for row in prepared.data.get(key, ())
               if isinstance(row, dict)]
    for key in ("role", "personality", "style"):
        value = profile.get(key, "").strip()
        if len(value) >= 4 and value in prepared.identity:
            records.append({"body":value})
    if any(member_context.copies(text, prepared) or bonds.copies(text, records, extra=prepared.identity)
           for text in fields):
        raise CopiedContext("回复复述了角色卡或记忆原文，已丢弃。请点击继续重试。")
    if not facts:
        draft.act(seat, **args)
        return None
    chosen = next((f for f in facts if f["round"] == number(args.get("round"))), None)
    if args.get("choice") != "review" or chosen is None:
        raise ValueError("请选择可核验的结算轮次")
    text = game_review.transferable(args.get("suggestion"), draft)
    draft.act(seat, "review")
    return (draft.player(seat)["agent"], chosen, text) if text else None


def _begin(c):
    if not c.in_transaction:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("BEGIN IMMEDIATE")


class Games:
    def __init__(self,ws):
        self.ws=ws
        self.table=None
        self.id=0
        self.damaged={}
        self.unavailable={}
        self.saved=None
        self._saved_header=(None,None)
        self.worker=None
        self.cancel=threading.Event()
        with ws.conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS wolf_rooms(
                id INTEGER PRIMARY KEY,created TEXT DEFAULT CURRENT_TIMESTAMP, size INTEGER,
                status TEXT, result TEXT, data TEXT NOT NULL, game_type TEXT NOT NULL DEFAULT 'wolf')""")
            if "game_type" not in {row["name"] for row in c.execute("PRAGMA table_info(wolf_rooms)")}:
                c.execute("ALTER TABLE wolf_rooms ADD COLUMN game_type TEXT NOT NULL DEFAULT 'wolf'")
            game_review.initialize(c)
            self.usage=game_usage.Usage(c)
            row=c.execute(f"SELECT {ROOM_COLUMNS} FROM wolf_rooms ORDER BY id DESC LIMIT 1").fetchone()
            if row:
                self.id=row["id"]
                self.table=self._read(row)
                if self.table and self.table.status!="ended":
                    # Do not rewrite an archive just because the service restarted.
                    self.saved=row["data"]
                    # Preserve NULL in older rooms until the next successful save.
                    self._saved_header=(row["status"],row["result"])
                    self.table.paused=True
                    self.table.rev+=1

    def _read(self,row):
        self.damaged.pop(row["id"],None)
        self.unavailable.pop(row["id"],None)
        try:
            return read_room(row)
        except MissingTableExtension as exc:
            self.unavailable[row["id"]]=str(exc)
        except ArchiveError as exc:
            self.damaged[row["id"]]=str(exc)
        return None

    def cast(self, *, game_type="wolf"):
        game_spec(game_type)
        with self.ws.lock,self.ws.conn() as c:
            return dict(players=players(c, self.ws.config()))

    def _saved_params(self,t):
        return self.id,getattr(t,"game_type","wolf"),len(t.players),*self._saved_header,self.saved

    def _remember_save(self,t,raw):
        self.saved=raw
        self._saved_header=(t.status.encode("utf8"),t.result.encode("utf8"))

    def store(self,c,t):
        raw=dump_table(t)
        cursor=c.execute(f"UPDATE wolf_rooms SET status=?,result=?,data=? WHERE {_SAVED_ROOM}",
                         (t.status,t.result,raw,*self._saved_params(t)))
        if cursor.rowcount!=1:
            raise ArchiveConflict()
        host = getattr(self.ws, "afterparty", None)
        if host is not None and t.status == "ended" and self._saved_header[0] != b"ended":
            host.on_ended(c, self.id)
        return raw.encode("utf8")

    def _check_snapshot(self, c, table):
        if not c.in_transaction:
            c.execute("BEGIN")
        if not c.execute(f"SELECT 1 FROM wolf_rooms WHERE {_SAVED_ROOM}",
                         self._saved_params(table)).fetchone():
            raise ArchiveConflict()

    def _verify_dispatch(self, table, rev, cancel, seat, agent, prepared):
        # The read transaction and workspace lock must end before any network I/O.
        with self.ws.lock:
            if (cancel is not self.cancel or cancel.is_set() or table is not self.table or table.rev != rev
                    or table.paused or not table.queue or table.queue[0][1] != seat
                    or table.player(seat)["agent"] != agent):
                raise _NotSent("当前行动已变化，请核对席位后继续。")
            try:
                with self.ws.conn() as c:
                    self._check_snapshot(c, table)
                    self._recheck(c, prepared)
            except (ArchiveConflict, UnresolvedSeat) as exc:
                raise _NotSent(str(exc)) from exc
            except StaleContext as exc:
                raise _NotSent("成员档案或记忆权限已变化，本次请求未发送。请核对后继续。") from exc
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise _NotSent("法官已暂停，请检查本地存储和配置。") from exc

    def _recheck(self, c, prepared):
        profiles = self.ws.config()
        members, scope = _scope(self.table)
        _require_owners(self.table, profiles)
        if not member_context.current(c, profiles, prepared, members, **scope):
            raise StaleContext()

    def commit(self,draft,*,prepared=None,suggestion=None):
        # Called under ws.lock. A failed commit must leave the previous turn available
        # for the player's original retry, including the last ballot and private notes.
        with self.ws.conn() as c:
            _begin(c)
            if prepared is not None:
                self._recheck(c, prepared)
            saved=self.store(c,draft)
            if suggestion:
                game_review.record(c, self.id, *suggestion)
            if draft.status == "ended" and self.table.status == "scoring":
                game_review.seal(c, self.id, saved)
        self._remember_save(draft,saved)
        self.table.__dict__=vars(draft)
        if hasattr(self.ws,"online"):
            self.ws.online.signal()

    def state(self,selected=0,god=False):
        with self.ws.lock,self.ws.conn() as c:
            rooms=[room_header(row) for row in c.execute(f"SELECT {ROOM_HEADER} FROM wolf_rooms ORDER BY id DESC")]
            table=self.table
            if selected and selected!=self.id:
                row=c.execute(f"SELECT {ROOM_COLUMNS} FROM wolf_rooms WHERE id=?",(selected,)).fetchone()
                if not row:
                    raise ValueError("房间不存在")
                table=self._read(row)
            for room in rooms:
                if room["id"] in self.damaged:
                    room.update(status="damaged",result="")
                elif room["id"] in self.unavailable:
                    room.update(requires_extension=True,result="")
            room_id=selected or self.id
            # In a one-model room even a total of zero can identify that seat's role.
            hidden = (room_id in self.damaged or room_id in self.unavailable or
                      (god is not True and table and getattr(table, "game_type", "wolf") == "wolf"
                       and table.status == "playing"))
            # The length of a negotiation prompt can reveal the bidder's cash,
            # and hence the hidden price. Keep operational counts available.
            limited = god is not True and table is not None and table.status == "playing"
            usage = dict(rows=[],hidden=True) if hidden else self.usage.summary(c,room_id,limited=limited)
            state=dict(rooms=rooms,current=self.id,room=room_id,game=table.view(god) if table else None,
                       usage=usage, reviews=[])
            if table and table.status=="ended":
                try:
                    state["reviews"]=game_review.pending(c, room_id, table, self.ws.config())
                except (OSError, ValueError):
                    # A missing profile cannot make the public replay unavailable.
                    state["review_error"]="暂时无法核对复盘来源，请检查成员配置。"
            elif table and table.paused:
                try:
                    _require_owners(table, self.ws.config())
                except UnresolvedSeat as exc:
                    state["game"]["error"]=str(exc)
                except (OSError, ValueError):
                    state["game"]["error"]="请恢复原成员档案和本机扩展后继续，存档已保留。"
            if room_id in self.damaged:
                state["archive_error"]=self.damaged[room_id]
            elif room_id in self.unavailable:
                state["archive_error"]=self.unavailable[room_id]
            return state

    def _new(self, data):
        allowed = {"action", "agent", "room", "rev", "seats", "game_type", "host_name", "win", "sheriff",
                   "no_repeat", "random_leader", "current", "request_id", "invite", "social"}
        if set(data) - allowed:
            raise ValueError("开局参数已更新，请刷新页面后使用工作台成员")
        host = getattr(self.ws, "afterparty", None)
        if host is None and ("request_id" in data or "invite" in data):
            raise ValueError("开局回执服务不可用，请刷新后重试")
        if "invite" in data:
            invite = data["invite"]
            if (not {"request_id", "current"} <= data.keys() or not isinstance(invite, dict)
                    or set(invite) != {"id", "rev"}):
                raise ValueError("请重新确认邀约与当前房间")
            number(invite["id"])
            number(invite["rev"])
        social = data.get("social", False)
        if type(social) is not bool:
            raise ValueError("请确认本局的记忆设置")
        with self.ws.conn() as c:
            _begin(c)
            # Retried invitations must resolve before the active-room check,
            # even after the game has ended or another tab opened a later one.
            if host is not None:
                replay = host.replay_game(c, data)
                if replay is not None:
                    return replay
            if "current" in data and number(data["current"], 0) != self.id:
                raise ArchiveConflict()
            if self.table and self.table.status != "ended":
                raise ValueError("请先完成当前房间")
            latest = c.execute(f"SELECT {ROOM_COLUMNS} FROM wolf_rooms ORDER BY id DESC LIMIT 1").fetchone()
            if (latest["id"] if latest else 0) != self.id:
                raise ArchiveConflict()
            if latest and latest["status"] != b"ended":
                try:
                    read_room(latest)
                except MissingTableExtension:
                    raise
                except ArchiveError:
                    pass  # Only genuinely damaged rooms can be superseded.
                else:
                    raise ArchiveConflict()
            spec = game_spec(data.get("game_type","wolf"))
            seats = seats_for(c, self.ws.config(), data, spec, getattr(self.ws, "online", None))
            if host is not None:
                host.check_game(c, data, seats)
            t = spec.create(seats, data)
            t.social = social and not any(p.get("peer") for p in seats)
            raw = dump_table(t)
            inserted = c.execute("INSERT INTO wolf_rooms(size,status,result,data,game_type) VALUES(?,?,?,?,?)",
                                 (len(seats), t.status, t.result, raw, spec.key))
            new_id = require_one(inserted).lastrowid
            if host is not None:
                host.record_game(c, data, seats, new_id)
        self.id, self.table = new_id, t
        self._remember_save(t, raw.encode("utf8"))
        if hasattr(self.ws,"online"):
            self.ws.online.dealt()
        self.start()
        return {"room":new_id}

    def change(self,data,*,peer=None):
        with self.ws.lock:
            action=data.get("action")
            t=self.table
            if peer is not None and action not in ("move","preference"):
                raise ValueError("玩家只能提交自己的行动")
            if data.keys() & {"instance", "instances", "lesson", "lessons", "persona"}:
                raise ValueError("桌游已经改用工作台角色卡，请刷新后重试")
            if action=="new":
                return self._new(data)
            if action=="confirm_review":
                with self.ws.conn() as c:
                    _begin(c)
                    return game_review.confirm(c, self.ws.config(), data)
            if self.id in self.damaged:
                raise ValueError(self.damaged[self.id])
            if self.id in self.unavailable:
                raise ValueError(self.unavailable[self.id])
            if not t or t.status=="ended" or number(data.get("room"))!=self.id:
                raise ValueError("当前房间已变化")
            if action!="pause":
                _require_owners(t, self.ws.config())
            t=deepcopy(t)
            if action=="preference":
                i=t.human(peer)
                if not i or getattr(t,"game_type","wolf")!="millions":
                    raise ValueError("仅竞标对局中的本人可以设置报价偏好")
                # Keep the current turn valid. An in-flight AI copies this live table after returning.
                t.set_preference(i,data.get("round"),data.get("version"),data.get("enabled"))
            elif action=="move":
                seat=t.human(peer)
                revision=t.view_revision(seat) if isinstance(t,Table) else t.rev
                if number(data.get("rev"))!=revision or not t.queue or t.queue[0][1]!=seat:
                    raise ValueError("行动已过期或未轮到你")
                t.act(t.queue[0][1],data.get("choice"),data.get("text",""),data.get("second",""),
                      reads=data.get("reads"),note=data.get("note",""))
            elif action=="pause":
                if data.get("offline"):
                    t.error="远程玩家连接中断。请检查在线名单，必要时发送专属重连链接，待玩家上线后继续。"
                t.paused=True
                t.rev+=1
            elif action=="resume" and t.paused:
                if t.status=="playing" and any(s.get("peer") and s["alive"] for s in t.players):
                    self.ws.online.require_connected(t)
                t.paused=False
                t.error=""
                t.rev+=1
            elif action=="finish" and t.status=="playing":
                t.finish(game_spec(getattr(t,"game_type","wolf")).early_end)
                t.rev+=1
            elif action=="skip_review" and game_spec(getattr(t,"game_type","wolf")).skippable:
                t.skip_review()
                t.rev+=1
            else:
                raise ValueError("当前状态不支持此操作")
            try:
                self.commit(t)
            except ArchiveConflict as exc:
                # Even a queued or in-flight worker must stop using this snapshot.
                self.cancel.set()
                self._pause_local(str(exc))
                raise
            if action in ("pause","finish","skip_review"):
                self.cancel.set()
            self.start()
            return {"room":self.id}

    def pause_offline(self):
        """Called under the workspace lock for a playing table with remote seats."""
        # A storage fault must not leave a model request running without its players.
        self.cancel.set()
        try:
            self.change(dict(action="pause",room=self.id,offline=True))
        except ArchiveConflict:
            # change() already stopped the table with the more specific conflict message.
            return
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError, RecursionError):
            self._pause_local("远程玩家连接中断。本机已暂停，但未能写入存档。请检查本地存储和在线名单后再继续。")

    def _pause_local(self,message):
        """Stop this worker under ws.lock without another write to a suspect archive."""
        self.table.paused=True
        self.table.error=message
        self.table.rev+=1
        if hasattr(self.ws,"online"):
            self.ws.online.signal()

    def start(self):
        t=self.table
        if not t or self.worker or t.paused or not t.queue or not t.player(t.queue[0][1])["agent"]:
            return
        try:
            self.worker=threading.Thread(target=self.loop,daemon=True,name="game-referee")
            self.worker.start()
        except (RuntimeError, OSError):
            self.worker=None
            self._pause_local("暂时无法启动法官，稍后点击继续。")

    def loop(self):
        retried=None
        try:
            while True:
                # A resumed turn can fail before it owns an Attempt. Never consult
                # the previous turn's cancellation while handling that failure.
                cancel=None
                with self.ws.lock:
                    t=self.table
                    rev=t.rev
                    if t.paused or not t.queue:
                        return
                    i=t.queue[0][1]
                    a=t.player(i)["agent"]
                    if not a:
                        return
                    team=self.ws.config()
                    retry=retried==(t,rev)
                    # Check the room before *each* paid call, in the same read
                    # snapshot as the seat's authorized view. Never hold it in play().
                    with self.ws.conn() as c:
                        self._check_snapshot(c, t)
                        _require_owners(t, team)
                        review = t.queue[0][0] == "review"
                        facts = game_review.options(t, team, a) if review else []
                        if not review or facts:
                            members, scope = _scope(t)
                            prepared = member_context.prepare(c, team, a, members,
                                    scene="review" if review else "game", **scope)
                            payload = _request(t, prepared, facts)
                    if review and not facts:
                        # No settled round, or an ambiguous legacy seat. Do not pay
                        # a model just to advance an empty review queue.
                        draft = deepcopy(t)
                        draft.act(i, "review")
                        self.commit(draft)
                        continue
                    self.cancel=cancel=game_usage.Attempt(self.id,team[a],payload["action"]["op"],retry)
                try:
                    failure=None
                    try:
                        cancel.verify = partial(self._verify_dispatch, t, rev, cancel, i, a, prepared)
                        args=play(team,a,payload,cancel)
                    except (ValueError, RuntimeError, OSError, KeyError) as exc:
                        failure=exc
                    finally:
                        cancel.verify = None
                        cancel.stop_timer()
                    with self.ws.lock:
                        if isinstance(failure, _NotSent):
                            cancel.set()
                            if t is self.table and t.rev == rev and cancel is self.cancel:
                                self._pause_local(str(failure))
                            return
                        if cancel.is_set() or t.rev!=rev or t is not self.table:
                            cancel.set()
                            continue
                        # The call has returned. A later pause/finish cannot
                        # retroactively change a failed receipt to cancelled.
                        self.cancel=threading.Event()
                        if failure is None:
                            draft=deepcopy(t)
                            try:
                                suggestion = _apply(draft, i, args, prepared, facts, team[a])
                            except ValueError as exc:
                                failure=exc
                            else:
                                # Persistence errors must never replay a valid model move.
                                self.commit(draft, prepared=prepared, suggestion=suggestion)
                                cancel.succeed()
                                continue
                        if isinstance(failure,ValueError) and not retry:
                            with self.ws.conn() as c:
                                self._recheck(c, prepared)
                            retried=(t,rev)
                            continue
                        reason="返回的行动不符合规则" if isinstance(failure,ValueError) else "调用失败，请检查登录、模型设置和网络"
                        if "超过" in str(failure):
                            reason="响应超时，请检查网络和超时设置"
                        draft=deepcopy(t)
                        draft.error=f"玩家模型{reason}。点击继续重试。"
                        draft.paused=True
                        draft.rev+=1
                        self.commit(draft, prepared=prepared)
                        return
                except (StaleContext, UnresolvedSeat) as exc:
                    with self.ws.lock:
                        cancel.set()
                        if t is self.table and t.rev == rev:
                            self._pause_local(str(exc) if isinstance(exc, (UnresolvedSeat, CopiedContext)) else
                                "成员档案或记忆权限已变化，本次回复已丢弃。请核对后继续。")
                    return
                finally:
                    if not isinstance(failure, _NotSent):
                        self.usage.save(self.ws,cancel)
        except Exception as exc:
            with self.ws.lock:
                # A cancelled adapter may fail after the host has resumed or dealt again.
                if t is not self.table or t.rev!=rev or (cancel is not None and cancel.is_set()):
                    return
                self._pause_local(str(exc) if isinstance(exc,(ArchiveConflict, UnresolvedSeat)) else "法官已暂停，请检查本地存储和配置。")
        finally:
            with self.ws.lock:
                self.worker=None
                self.start()

