"""Invite-only player gateway. Never dispatch a guest request to the host HTTP handler."""
import base64
import ipaddress
from dataclasses import dataclass
from collections import deque
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import gzip
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time
import sys

import segno
from board import encode,clean
from game_archive import projected_table, repeated_controller

ROOT=Path(__file__).resolve().parent
ASSETS={"/":("player.html","text/html"),"/player.js":("player.js","text/javascript"),
        "/player.css":("player.css","text/css")}
COOKIE="__Host-WolfSeat"


def bind_tunnel(proc):
    """Have Windows tear down the tunnel if the host window exits abruptly."""
    if sys.platform!="win32":
        return
    import ctypes as c
    from ctypes import wintypes as w
    kernel=c.WinDLL("kernel32",use_last_error=True)
    create=kernel.CreateJobObjectW
    create.restype=w.HANDLE
    set_info=kernel.SetInformationJobObject
    set_info.argtypes=[w.HANDLE,c.c_int,w.LPVOID,w.DWORD]
    assign=kernel.AssignProcessToJobObject
    assign.argtypes=[w.HANDLE,w.HANDLE]
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION starts with two LARGE_INTEGERs and LimitFlags.
    info=c.create_string_buffer(144 if c.sizeof(w.HANDLE)==8 else 112)
    w.DWORD.from_buffer(info,16).value=0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    job=create(None,None)
    if not job or not set_info(job,9,info,len(info)) or not assign(job,proc._handle):
        if job:
            kernel.CloseHandle(w.HANDLE(job))
        proc.terminate()
        raise OSError("无法管理隧道子进程")
    return lambda:kernel.CloseHandle(w.HANDLE(job))


def token():
    return secrets.token_urlsafe(32)


def qr(url):
    out=io.BytesIO()
    segno.make(url,micro=False,error="m").save(out,kind="png",scale=6,border=4)
    return "data:image/png;base64,"+base64.b64encode(out.getvalue()).decode()


FLAGS=getattr(subprocess,"CREATE_NO_WINDOW",0)


def lan_interface():
    # Only active physical adapters with a private IPv4 address, never a VPN or VM.
    ps=Path(os.environ.get("SystemRoot",""))/"System32/WindowsPowerShell/v1.0/powershell.exe"
    query="""Get-NetAdapter -Physical | Where-Object Status -eq 'Up' |
    ForEach-Object { Get-NetIPAddress -InterfaceIndex $_.ifIndex -AddressFamily IPv4 -AddressState Preferred -ErrorAction SilentlyContinue } |
    ForEach-Object { "$($_.IPAddress)/$($_.PrefixLength)" }"""
    result=subprocess.run([str(ps),"-NoProfile","-NonInteractive","-Command",query],
                          capture_output=True,timeout=15,creationflags=FLAGS)
    for line in result.stdout.decode("ascii","ignore").splitlines():
        try:
            addr=ipaddress.IPv4Interface(line.strip())
        except ValueError:
            continue
        if any(addr.network.subnet_of(ipaddress.ip_network(cidr)) for cidr in
               ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
            return addr
    raise OSError("LAN unavailable")


@dataclass
class Route:
    name: str
    state: str="starting"
    origin: str=""
    ms: int|None=None
    proc: object=None
    failures: int=0

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        if self.state!="failed":
            self.state="closed"


def probe(origin,check):
    """Measure a fresh HTTPS GET of the actual player page, including TLS setup."""
    binary=str(Path(os.environ["SystemRoot"])/"System32"/"curl.exe") if os.name=="nt" else "curl"
    start=time.monotonic()
    try:
        res=subprocess.run([binary,"-q","--compressed","--silent","--fail","--max-time","14","--max-filesize","65536",
                            origin+"/?probe="+secrets.token_hex(6)],capture_output=True,timeout=16,creationflags=FLAGS)
        if res.returncode==0 and (b"<!--"+check.encode()+b"-->") in res.stdout and b"<script nonce=" in res.stdout:
            return max(1,round((time.monotonic()-start)*1000))
    except (OSError,subprocess.TimeoutExpired):
        pass
    return None


class Guests(ThreadingHTTPServer):
    request_queue_size=32
    def server_bind(self):
        if os.name=="nt":
            import socket
            self.allow_reuse_address=False
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

    network=None

    def verify_request(self,request,client_address):
        return not self.network or ipaddress.ip_address(client_address[0]) in self.network

    def get_request(self):
        sock,addr=super().get_request()
        sock.settimeout(10)
        return sock,addr


class PlayerHandler(BaseHTTPRequestHandler):
    server_version="Player"
    sys_version=""
    def log_message(self,*args):
        pass

    def reply(self,data,status=200,mime="application/json",session=None,nonce=None):
        raw=data if isinstance(data,bytes) else encode(data).encode()
        self.send_response(status)
        if (len(raw)>850 and "gzip" in self.headers.get("Accept-Encoding","")
                and not session and self.path!="/join"):
            raw=gzip.compress(raw,compresslevel=4)
            self.send_header("Content-Encoding","gzip")
            self.send_header("Vary","Accept-Encoding")
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Cache-Control","private, no-store")
        source=f"'nonce-{nonce}'" if nonce else "'self'"
        self.send_header("Content-Security-Policy",f"default-src 'none'; script-src {source}; style-src {source}; "
                         "connect-src 'self'; img-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        if not self.server.network:
            self.send_header("Strict-Transport-Security","max-age=86400")
        self.send_header("Content-Length",str(len(raw)))
        if session:
            self.send_header("Set-Cookie",f"{COOKIE}={session}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=86400")
        self.end_headers()
        self.wfile.write(raw)

    def allowed(self,probe=False):
        app=self.server.gateway
        scheme="http://" if self.server.network else "https://"
        target=scheme+self.headers.get("Host","").lower()
        with app.ws.lock:
            if app.http is not self.server:
                return False
            if probe and app.phase=="verifying":
                return any(r.origin==target and r.state in ("verifying","tested") for r in app.routes.values())
            return app.origin==target and app.phase=="ready"

    def do_GET(self):
        path=self.path.split("?",1)[0]
        if not self.allowed(probe=path=="/"):
            return self.reply({},403)
        if not self.server.network and self.headers.get("X-Forwarded-Proto")=="http":
            return self.reply({},403)
        if path=="/ping":
            return self.reply({"service":"wolf-player","check":self.server.check})
        if path not in ASSETS:
            return self.reply({},404)
        name,mime=ASSETS[path]
        body=(ROOT/"web"/name).read_bytes()
        if path=="/":
            # One response avoids two additional round trips on shared tunnels.
            nonce=secrets.token_hex(16)
            css=(ROOT/"web/player.css").read_bytes()
            js=(ROOT/"web/player.js").read_bytes()
            body=body.replace(b'<link rel="stylesheet" href="/player.css">',f'<style nonce="{nonce}">'.encode()+css+b'</style>')
            body=body.replace(b'<script defer src="/player.js"></script>',b'')
            body=body.replace(b'</body>',f'<script nonce="{nonce}">'.encode()+js+b'</script></body>')
            body+=b"<!--"+self.server.check.encode()+b"-->"
            return self.reply(body,mime=mime,nonce=nonce)
        self.reply(body,mime=mime)

    def do_POST(self):
        app=self.server.gateway
        try:
            size=int(self.headers.get("Content-Length",0))
            if not 0<size<=8192 or self.headers.get("Transfer-Encoding"):
                return self.reply({},400)
            # Drain bounded request bodies before replying, including on rejected routes.
            # Windows may otherwise reset the connection before the error is delivered.
            body=self.rfile.read(size)
            if (not self.allowed() or self.headers.get("X-Forwarded-Proto")=="http"
                    or self.headers.get("Origin")!=app.origin
                    or self.headers.get_content_type()!="application/json"):
                return self.reply({},403)
            if self.path not in ("/join","/poll","/move","/preference"):
                return self.reply({},404)
            data=json.loads(body)
            if not isinstance(data,dict):
                raise ValueError("无效请求")
            cookie=SimpleCookie()
            cookie.load(self.headers.get("Cookie",""))
            session=cookie[COOKIE].value if COOKIE in cookie else ""
            if self.server.network:
                session=self.headers.get("X-Seat","")
            with app.ws.lock:
                if not self.allowed():
                    raise PermissionError
                if self.path=="/join":
                    session=app.join(data,session)
                result=app.poll(session,data if self.path=="/move" else None,
                                preference=data if self.path=="/preference" else None)
                ms=data.get("latency")
                if type(ms) is int and 0<ms<=60000:
                    app.members[app.sessions[session]]["ms"]=ms
                waited=0
                if self.path=="/poll" and data.get("version")==result["version"]:
                    if data.get("wait") is True:
                        # Condition.wait releases the workspace lock so moves never queue behind polls.
                        start=time.monotonic()
                        remaining=6
                        while remaining>0:
                            notified=app.changed.wait(timeout=remaining)
                            if not self.allowed():
                                raise PermissionError
                            result=app.poll(session)
                            # A private move for another seat must not end this long poll.
                            if not notified or data.get("version")!=result["version"]:
                                break
                            remaining=6-(time.monotonic()-start)
                        waited=round((time.monotonic()-start)*1000)
                    if data.get("version")==result["version"]:
                        result={"same":True}
                if waited:
                    result["waited"]=waited
                if self.path!="/join" and data.get("sync")==1:
                    app.delta(session,data,result)
            joining=self.path=="/join" and "signup" not in data
            if self.server.network and joining:
                result["session"]=session
            self.reply(result,session=session if joining and not self.server.network else None)
        except PermissionError:
            self.reply({"error":"请通过房主的有效邀请重新加入。"},401)
        except (ValueError,TypeError,OverflowError,RecursionError,CookieError) as err:
            msg=str(err) if type(err) is ValueError and len(str(err))<90 else "请求无效"
            self.reply({"error":msg},400)
        except (ConnectionError, TimeoutError):
            pass
        except Exception:
            self.reply({"error":"本次操作未确认，请刷新后核对。"},500)


class Online:
    def __init__(self,ws):
        self.ws=ws
        self.changed=threading.Condition(ws.lock)
        self.receipts={}
        self.receipt_times={}
        self.last_provider=self.previous_provider=""
        self.changed_at=0
        self.joins={}
        self.recovering=False
        self.http=None
        self.routes={}
        self.mode="auto"
        self.origin=""
        self.phase="off"
        self.note=""
        self.invite=""
        self.members={}
        self.sessions={}
        self.reclaim={}
        self.attempts=deque()
        self.generation=0
        self.provider="auto"
        self.boot=0
        self.restore()

    def active(self):
        t=self.ws.games.table
        return t if t and t.status!="ended" and not repeated_controller(t) else None

    def restore(self):
        t=self.active()
        if t:
            for p in t.players:
                if p.get("peer"):
                    self.members.setdefault(p["peer"],dict(name=p["name"],seen=0))

    def connected(self,key):
        return (self.phase=="ready" and key in self.members and self.members[key]["seen"]>0
                and time.monotonic()-self.members[key]["seen"]<55)

    def guest_ready(self,key):
        """A heartbeat is presence only. The guest must opt into this next deal."""
        return self.connected(key) and not self.active() and self.members[key].get("ready") is True

    def seat(self,key):
        if not self.connected(key):
            raise ValueError("朋友不在线，请等待重连或重新安排席位")
        if not self.guest_ready(key):
            raise ValueError("请等朋友在玩家页报名下一局，或重新安排席位")
        return dict(agent=None,peer=key,name=self.members[key]["name"])

    def require_connected(self,t):
        if any(p["alive"] and p.get("peer") and not self.connected(p["peer"]) for p in t.players):
            raise ValueError("请等远程玩家重新上线，必要时发送该席的专属重连链接")

    def signal(self):
        with self.changed:
            self.changed.notify_all()

    def dealt(self):
        # Called only after a new room commits, including when a guest sat out.
        self.receipts.clear()
        self.receipt_times.clear()
        for member in self.members.values():
            member.pop("draft_id",None)
            self._clear_signup(member)
        self.signal()
        self.invite=token()
        self.reclaim.clear()

    def diagnostics(self,peer=None):
        # Public seat numbers only. A waiting guest has no access to the table.
        t=self.active()
        pending=[]
        if t and t.status=="playing" and (peer is None or t.human(peer)):
            pending=[p["id"] for p in t.players if p.get("peer") and p["alive"] and not self.connected(p["peer"])]
        receipt=(self.receipt_times.get(peer,0) if peer is not None else max(self.receipt_times.values(),default=0))
        if peer is None and t and getattr(t, "game_type", "wolf") == "wolf":
            # With only one guest, even the latest aggregate time identifies a night role.
            receipt = 0
        return dict(provider=self.last_provider or self.provider,previousProvider=self.previous_provider,
                    changedAt=self.changed_at,pendingSeats=pending,receiptAt=receipt)

    def info(self):
        t=self.active()
        # A timestamp attributed to a particular seat would identify its secret night action.
        hidden=t and getattr(t,"game_type","wolf")=="wolf"
        members=[dict(id=k,name=v["name"],live=self.connected(k),ready=self.guest_ready(k),
                      ms=v.get("ms") if self.connected(k) else None,
                      seat=t.human(k) if t else 0,receiptAt=0 if hidden else self.receipt_times.get(k,0))
                 for k,v in self.members.items()]
        lines=[dict(name=r.name,state=r.state,ms=r.ms) for r in self.routes.values()]
        if self.provider=="lan" and lines:
            times=sorted(m["ms"] for m in members if m["ms"])
            lines[0]["ms"]=round((times[(len(times)-1)//2]+times[len(times)//2])/2) if times else None
        return dict(phase=self.phase,mode=self.mode,lines=lines,provider=self.provider,note=self.note,members=members,locked=bool(t),
                    reconnect=self.recovering,network=self.diagnostics(),
                    url=self.link(self.invite) if self.phase=="ready" and not t else "",
                    check=self.http.check if self.http else "")

    def link(self,key):
        return self.origin+"/#"+key

    @staticmethod
    def _clear_signup(member):
        for field in ("ready","signup","last_signup"):
            member.pop(field,None)

    def _signup(self,data,session):
        peer=self.sessions.get(session)
        if not peer or peer not in self.members:
            raise PermissionError
        member=self.members[peer]
        stamp,ready=data["signup"],data.get("ready")
        if (set(data)!={"signup","ready"} or type(ready) is not bool or self.active()
                or not self.connected(peer) or not isinstance(stamp,str) or not stamp):
            raise ValueError("请刷新玩家页，确认当前报名状态")
        # An identical lost response can be retried, but not after a later change.
        if member.get("last_signup")==stamp and member["ready"] is ready:
            return session
        if member.get("signup")!=stamp:
            raise ValueError("报名状态已变化，请重新确认")
        member.update(ready=ready,last_signup=stamp,signup=secrets.token_hex(12))
        self.signal()
        return session

    def join(self,data,old=""):
        now=time.monotonic()
        while self.attempts and self.attempts[0]<now-60:
            self.attempts.popleft()
        if self.phase!="ready" or len(self.attempts)>=100:
            raise ValueError("暂时无法加入，请稍后重试")
        self.attempts.append(now)
        if "signup" in data:
            return self._signup(data,old)
        key=data.get("invite","")
        if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",key):
            raise PermissionError
        # A lost /join reply must not consume a second seat or a recovery ticket.
        nonce=data.get("joinId")
        if nonce is not None:
            if not isinstance(nonce,str) or not re.fullmatch(r"[a-f0-9]{48}",nonce):
                raise PermissionError
            existing=self.joins.get(nonce)
            if existing and existing[0]==key and existing[1] in self.sessions and now<existing[2]:
                return existing[1]
        recovering=self.reclaim.get(key)
        if recovering and recovering[1]>now:
            peer=recovering[0]
            self.revoke(peer)
            self.members[peer].pop("ms",None)
        else:
            if self.active() or not secrets.compare_digest(key,self.invite):
                raise PermissionError
            if old in self.sessions:
                return old
            if len(self.members)>=12:
                raise ValueError("等候区已满")
            name=clean(data.get("name"),16)
            if not name.isprintable():
                raise ValueError("昵称含不可显示的字符")
            # Member names are private until seated. The host disambiguates them by seat.
            taken={"我","房主","法官","系统","上帝","港务局","灯塔站"} | {v["name"] for v in self.members.values()}
            if name in taken:
                raise ValueError("昵称已占用，请换一个")
            peer=secrets.token_hex(12)
            self.members[peer]=dict(name=name,seen=now,ready=True)
        session=token()
        self.sessions[session]=peer
        if nonce:
            self.joins[nonce]=(key,session,now+120)
        self.signal()
        return session

    def revoke(self,peer):
        self._clear_signup(self.members[peer])
        self.sessions={s:p for s,p in self.sessions.items() if p!=peer}
        self.joins={k:v for k,v in self.joins.items() if v[1] in self.sessions}
        self.signal()
        self.reclaim={k:v for k,v in self.reclaim.items() if v[0]!=peer}

    def poll(self,session,move=None,*,preference=None):
        peer=self.sessions.get(session)
        if not peer or peer not in self.members or self.phase!="ready":
            raise PermissionError
        player=self.members[peer]
        player["seen"]=time.monotonic()
        games=self.ws.games
        t=games.table
        seat=t.human(peer) if t else 0
        if preference is not None:
            if not seat:
                raise PermissionError
            if move is not None or getattr(t,"game_type","wolf")!="millions":
                raise ValueError("当前无法调整报价偏好")
            command={k:preference.get(k) for k in ("room","round","version","enabled")}
            games.change(dict(action="preference",**command),peer=peer)
        if move is not None:
            if isinstance(move.get("text"),str):
                move["text"].encode("utf8")
            if not seat:
                raise PermissionError
            action_id=move.get("moveId")
            if action_id is not None and (not isinstance(action_id,str) or not re.fullmatch("[a-f0-9]{32}",action_id)):
                raise ValueError("行动编号无效，请刷新页面")
            command=dict(action="move",room=move.get("room"),rev=move.get("rev"),
                         choice=move.get("choice"),text=move.get("text",""))
            for field in ("note","reads"):
                if field in move:
                    command[field]=move[field]
            previous=self.receipts.get(peer)
            if action_id and previous and action_id==previous[0]:
                if command!=previous[1]:
                    raise ValueError("本次行动已确认，请同步后核对")
            else:
                games.change(command,peer=peer)
                self.receipt_times[peer]=int(time.time()*1000)
                if action_id:
                    self.receipts[peer]=(action_id,command)
        game=projected_table(t.view(peer=peer)) if seat else None
        if game:
            # A per-deal draft namespace, independent of the secret session and peer ID.
            if "draft_id" not in player:
                player["draft_id"]=secrets.token_hex(12)
            # Only fixed, public reasons cross the player boundary.
            game["error"]=""
            if game["paused"]:
                if t.error.startswith("连续三天无人出局"):
                    game["error"]="连续三天无人出局，等待房主继续。"
                elif t.error.startswith("远程玩家"):
                    game["error"]="有玩家离线，等待房主继续。"
                else:
                    game["error"]="对局已暂停，请等待房主继续。"
        waiting_phase=t.status if t else "lobby"
        live_count=sum(self.connected(k) for k in self.members)
        revision=game["rev"] if seat else waiting_phase
        version=f"{games.id if seat else 0}:{seat}:{revision}:{len(self.members)}:{live_count}"
        network=self.diagnostics(peer)
        if network["pendingSeats"]:
            version+=":s"+",".join(map(str,network["pendingSeats"]))
        if game and game.get("preference"):
            version+=":p"+str(game["preference"]["version"])
        result=dict(name=player["name"],room=games.id if seat else 0,version=version,network=network,
                    draftId=player.get("draft_id","") if seat else "",
                    game=game,waiting=len(self.members),waitingPhase=waiting_phase,liveCount=live_count)
        if not self.active():
            if "signup" not in player:
                player["signup"]=secrets.token_hex(12)
            result.update(ready=self.guest_ready(peer),signup=player["signup"])
            result["version"]+=":r"+player["signup"]
        return result

    def delta(self,session,data,result):
        # Only slice the already filtered log. On reveal the visible history changes
        # from a seat-specific subset to the complete record and must be replaced.
        game=result.get("game")
        count=data.get("after")
        if (game and data.get("baseRoom")==result["room"] and data.get("baseSeat")==game["me"]
                and data.get("revealed") is bool(game["result"]) and type(count) is int
                and 0<count<=len(game["logs"])):
            result["offset"]=count
            game["logs"]=game["logs"][count:]
        previous=self.receipts.get(self.sessions[session])
        if previous:
            result["confirmed"]=previous[0]

    def change(self,data):
        action=data.get("action")
        with self.ws.lock:
            if action=="start":
                if self.phase not in ("starting","verifying","ready"):
                    self.launch(data.get("provider","auto"))
            elif action=="stop":
                self.stop()
            elif action=="rotate" and not self.active():
                self.invite=token()
            elif action=="kick" and not self.active():
                peer=data.get("peer")
                if not isinstance(peer,str) or peer not in self.members:
                    raise ValueError("成员不在等候区")
                self.revoke(peer)
                del self.members[peer]
                self.invite=token()
            elif action in ("ticket","qr") and self.phase=="ready":
                if action=="ticket":
                    peer=data.get("peer")
                    if not isinstance(peer,str) or peer not in self.members:
                        raise ValueError("该席位不存在")
                    self.reclaim={k:v for k,v in self.reclaim.items() if v[0]!=peer}
                    key=token()
                    self.reclaim[key]=(peer,time.monotonic()+600)
                elif not self.active():
                    key=self.invite
                else:
                    raise ValueError("开局后请使用专属重连链接")
                link=self.link(('back-' if action=='ticket' else '')+key)
                return dict(url=link,qr=qr(link))
            else:
                raise ValueError("当前不可执行此操作")
            return self.info()


    def pause_remote(self):
        with self.ws.lock:
            t=self.active()
            if t and t.status=="playing" and not t.paused and any(p.get("peer") and p["alive"] for p in t.players):
                self.ws.games.pause_offline()

    def stop(self):
        self.generation+=1
        self.phase="off"
        self.recovering=False
        self.origin=self.invite=self.note=""
        self.reclaim.clear()
        self.sessions.clear()
        self.joins.clear()
        self.signal()
        self.members.clear()
        self.restore()
        http=self.http
        self.http=None
        for route in self.routes.values():
            route.close()
        self.routes={}
        if http:
            def close():
                http.shutdown()
                http.server_close()
            threading.Thread(target=close,daemon=True).start()
        self.pause_remote()

    def lost(self):
        # Replacing the endpoint changes its origin. Never migrate session cookies.
        if self.mode=="auto" and not self.recovering:
            names={k:dict(name=v["name"],seen=0) for k,v in self.members.items()}
            self.launch("auto",recovering=True)
            self.members.update(names)
            self.note="隧道断开，正在重新选线。新地址就绪后请发送专属重连链接。"
        else:
            self.fail("隧道已断开。重新开启后请重新分享链接。")

    def launch(self,provider,recovering=False):
        if provider not in ("auto","cloudflare","localrun","lan"):
            raise ValueError("未知的联机方式")
        self.stop()
        self.recovering=recovering
        self.provider=self.mode=provider
        names=("cloudflare","localrun") if provider=="auto" else (provider,)
        self.routes={k:Route(k) for k in names}
        self.phase="starting"
        self.boot=time.monotonic()
        self.first_ok=None
        self.note="正在识别局域网网卡…" if provider=="lan" else "正在连接并实测玩家页，请保持电脑在线。"
        self.invite=token()
        self.spawn(self.prepare,self.generation,provider)

    @staticmethod
    def spawn(fn,*args):
        threading.Thread(target=fn,args=args,daemon=True,name="wolf-"+fn.__name__).start()

    def prepare(self,generation,provider):
        lan=provider=="lan"
        try:
            addr=lan_interface() if lan else None
            http=Guests((str(addr.ip) if addr else "127.0.0.1",0),PlayerHandler)
        except (OSError,subprocess.TimeoutExpired):
            with self.ws.lock:
                if generation==self.generation:
                    self.fail("未找到可用的局域网 IPv4 地址，请检查 Wi-Fi 或网线。" if lan else "玩家服务未能启动。")
            return
        with self.ws.lock:
            if generation!=self.generation:
                http.server_close()
                return
            self.http=http
            http.gateway=self
            http.network=addr.network if addr else None
            http.check=secrets.token_hex(10)
            self.spawn(http.serve_forever)
            if lan:
                route=self.routes["lan"]
                route.origin=f"http://{addr.ip}:{http.server_port}"
                self.select(route)
            else:
                for route in self.routes.values():
                    self.spawn(self.run_tunnel,http,generation,route)
            self.spawn(self.watchdog,generation)

    def fail(self,message):
        routes=self.routes
        self.stop()
        self.routes=routes
        self.phase="failed"
        self.note=message

    def select(self,route):
        for other in self.routes.values():
            if other is not route:
                other.close()
        # Even the same provider issues a new address on a fresh launch.
        if self.last_provider:
            self.previous_provider=self.last_provider
            self.changed_at=int(time.time()*1000)
        self.last_provider=self.provider=route.name
        self.origin=route.origin
        self.phase=route.state="ready"
        self.note=""

    def decide(self,now):
        routes=list(self.routes.values())
        available=[r for r in routes if r.state=="tested"]
        if available:
            if self.first_ok is None:
                self.first_ok=now
            # A congested relay can be first to register but slow for every action.
            # Give the second link one short startup window in that case.
            grace=3
            if len(available)==1 and available[0].name=="localrun" and (available[0].ms>2000 or self.recovering):
                grace=max(3,min(50,55-(self.first_ok-self.boot)))
            if now-self.first_ok>=grace or all(r.state in ("tested","failed") for r in routes):
                self.select(min(available,key=lambda r:r.ms))
            else:
                self.note=("首条线路较慢，正等待另一条线路完成测试，最多再等 50 秒。" if grace>3 else
                           "已有可用线路，正在比较玩家页加载时间…")
        elif all(r.state=="failed" for r in routes):
            self.fail("线路均未连接成功，请检查网络或更换联机方式。")
        elif now-self.boot>1200:
            self.fail("公网验证超时，请重新连接。")

    def watchdog(self,generation):
        while True:
            time.sleep(.5)
            with self.ws.lock:
                if self.generation!=generation:
                    return
                now=time.monotonic()
                if self.phase!="ready":
                    for route in self.routes.values():
                        if route.state=="starting" and now-self.boot>125:
                            route.state="failed"
                            route.close()
                    self.decide(now)
                    continue
                t=self.active()
                if t and not t.paused and t.status=="playing":
                    if any(p.get("peer") and p["alive"] and now-self.members[p["peer"]]["seen"]>120
                           for p in t.players):
                        self.pause_remote()

    def verify(self,http,generation,route):
        while True:
            ms=probe(route.origin,http.check)
            with self.ws.lock:
                if generation!=self.generation or route.state in ("closed","failed"):
                    return
                route.ms=ms
                route.failures=0 if ms is not None else route.failures+1
                if self.phase=="ready":
                    route.state="unstable" if ms is None else "ready"
                    self.note="公网回测暂时失败，正在重试。可同时查看玩家实际延迟。" if ms is None else ""
                    if route.failures>=5 and not any(self.connected(k) for k in self.members):
                        self.lost()
                        return
                elif ms is not None:
                    route.state="tested"
                    self.decide(time.monotonic())
                elif time.monotonic()-self.boot>30:
                    self.note="正在等待公网地址生效。可继续等待或取消后改用局域网。"
            time.sleep(15 if ms is not None else 7)
            with self.ws.lock:
                if generation!=self.generation or route.state in ("closed","failed"):
                    return

    def run_tunnel(self,http,generation,route):
        provider=route.name
        args=[str(ROOT/"bin"/"cloudflared.exe"),"tunnel","--no-autoupdate","--protocol","http2",
              "--edge","region1.v2.argotunnel.com:7844","--edge","region2.v2.argotunnel.com:7844",
              "--no-prechecks","--metrics","127.0.0.1:0","--url",f"http://127.0.0.1:{http.server_port}"]
        if provider=="localrun":
            args=[str(Path(os.environ["SystemRoot"])/"System32"/"OpenSSH"/"ssh.exe"),"-T","-F","none","-o","BatchMode=yes",
                  "-o","IdentityAgent=none","-o","IdentitiesOnly=yes","-o","IdentityFile=none","-o","PreferredAuthentications=none",
                  "-o","UserKnownHostsFile=localhost_run_hosts","-o","StrictHostKeyChecking=yes","-o","HostKeyAlgorithms=ssh-ed25519",
                  "-o","ExitOnForwardFailure=yes","-o","ConnectTimeout=14","-o","ServerAliveInterval=30","-o","ServerAliveCountMax=3",
                  "-R",f"80:127.0.0.1:{http.server_port}","nokey@localhost.run"]
        close_job=None
        try:
            with subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT,cwd=ROOT/"bin",creationflags=FLAGS) as proc:
                close_job=bind_tunnel(proc)
                with self.ws.lock:
                    if generation!=self.generation or route.state!="starting":
                        proc.terminate()
                        return
                    route.proc=proc
                for raw in proc.stdout:
                    line=raw.decode(errors="replace")
                    with self.ws.lock:
                        if generation!=self.generation or route.state in ("closed","failed"):
                            return
                        if provider=="localrun":
                            match=re.search(r"https://[a-z0-9-]+(?:\.app)?\.lhr\.life\b",line)
                            if not match or "tunneled with tls" not in line:
                                continue
                            if route.origin and route.origin!=match.group(0):
                                proc.terminate()
                                break
                            route.origin=match.group(0)
                        else:
                            match=re.search(r"https://[a-z0-9-]+\.trycloudflare\.com\b",line)
                            if match and not route.origin:
                                route.origin=match.group(0)
                            if "Registered tunnel connection" not in line:
                                continue
                        if route.origin and route.state=="starting":
                            route.state=self.phase="verifying"
                            self.spawn(self.verify,http,generation,route)
        except OSError:
            pass
        finally:
            if close_job:
                close_job()
            with self.ws.lock:
                if generation==self.generation and route.state!="closed":
                    route.state="failed"
                    if self.phase=="ready" and self.provider==provider:
                        self.lost()
                    elif self.phase!="ready":
                        self.decide(time.monotonic())
