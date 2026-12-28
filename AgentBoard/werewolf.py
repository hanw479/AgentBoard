"""One serializable local Werewolf table. All authority belongs to the referee."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import random
import secrets

RNG = random.SystemRandom()
WOLF, VILLAGER, SEER, WITCH, HUNTER, FOOL = "狼人", "村民", "预言家", "女巫", "猎人", "白痴"
DECKS = {n: [WOLF]*(4 if n==12 else 3)+[VILLAGER]*(3 if n==9 else 4)+
         [SEER,WITCH,HUNTER]+([FOOL] if n==12 else []) for n in (9,10,12)}
TITLES = dict(plan="狼队密谈",kill="选择刀口",brew="女巫用药",check="预言家查验",
              run="报名上警",campaign="竞选发言",drop="退水",elect="选举警长",
              duel="平票发言",direction="决定发言顺序",talk="白天发言",vote="放逐投票",
              gun="猎人开枪",badge="处理警徽",reveal="是否翻牌",last="遗言",award="赛后评选")
PUBLIC = {"talk","campaign","duel","direction","gun","badge","last"}
SPEECH = {"plan","talk","campaign","duel","last"}


def nums(seats):
    return "、".join(f"{i}号" for i in seats) or "无"


def top(votes):
    if not votes:
        return []
    peak=max(votes.values())
    return sorted(i for i,n in votes.items() if n==peak)


def _brief(value,limit):
    """Keep optional table notes short, single-line and safe to encode as UTF-8."""
    if not isinstance(value,str):
        return ""
    line=" ".join(value.split())
    return "".join(c for c in line if c.isprintable())[:limit].strip()


def _empty_mind():
    return dict(reads=[], note="", day=0, period="")


def _new_seats(seats):
    """Only a new deal requires unique member IDs. Old tables resume by seat number."""
    players, members, peers = [], set(), set()
    for i, seat in enumerate(seats, 1):
        if not isinstance(seat, dict) or "agent" not in seat:
            raise ValueError("请为每个席位指定玩家")
        if seat.keys() - {"agent", "name", "peer"}:
            raise ValueError("席位配置已更新，请刷新后重新选择成员")
        agent, peer = seat["agent"], seat.get("peer")
        if agent is None:
            if peer is not None and (not isinstance(peer, str) or not peer.strip()):
                raise ValueError("无效的远程玩家")
            if peer in peers:
                raise ValueError("本人或同一位朋友只能占一个席位")
            peers.add(peer)
        else:
            if (not isinstance(agent, str) or not agent or agent != agent.strip()
                    or "\x00" in agent or agent == "我" or peer is not None):
                raise ValueError("无效的成员席位")
            if agent in members:
                raise ValueError("同一位成员只能占一个席位")
            members.add(agent)
        name = seat.get("name", "我" if agent is None and peer is None else f"玩家{i}")
        if not isinstance(name, str) or not name.strip() or not name.isprintable():
            raise ValueError("无效的玩家昵称")
        player = dict(id=i, agent=agent, name=name, alive=True)
        if peer:
            player["peer"] = peer
        players.append(player)
    return players, {str(p["id"]): _empty_mind() for p in players}


def _legacy_mind(seat):
    """Preserve pre-mind archives on disk without importing their profiles into play."""
    persona=seat.get("persona") if seat.get("agent") else None
    lessons=seat.get("lessons") if seat.get("agent") else None
    traits={k:_brief(persona.get(k),500) for k in ("personality","style")} if isinstance(persona,dict) else {}
    past=[_brief(s,160) for s in lessons[-8:]] if isinstance(lessons,list) else []
    return dict(_empty_mind(), persona=traits, lessons=[s for s in past if s], lesson="")


def _local_mind(mind):
    """Only game-local fields may leave the archive, including for old seats."""
    reads = [dict(target=r["target"], suspicion=r["suspicion"], judgment=r["judgment"])
             for r in mind["reads"]]
    return dict(reads=reads, note=mind["note"], day=mind["day"], period=mind["period"])


def _remember(table, i, day, period, reads, note):
    mind = table.minds[str(i)]
    updated = {}
    for item in reads if isinstance(reads, list) else []:
        if not isinstance(item, dict):
            continue
        target, score, judgment = item.get("target"), item.get("suspicion"), item.get("judgment", "")
        if (type(target) is int and 1 <= target <= len(table.players) and target != i and
                type(score) is int and 0 <= score <= 100 and isinstance(judgment, str)):
            updated[target] = dict(target=target, suspicion=score, judgment=_brief(judgment, 60))
    note = _brief(note, 120)
    if updated:
        known = {r["target"]: r for r in mind["reads"]}
        known.update(updated)
        mind["reads"] = [known[k] for k in sorted(known)]
    if note:
        mind["note"] = note
    if updated or note:
        mind.update(day=day, period=period)


def _review_prompt(table):
    """The host attaches verified public results. Do not start from a private seat view."""
    action = table.request()
    action.pop("turn_key", None)
    players = [dict(id=p["id"], name=_display_name(p), agent=bool(p["agent"])) for p in table.players]
    return dict(game_type=table.game_type, seat=action["id"], action=action, players=players, history=[])


def _skip_reviews(table):
    if table.status != "scoring":
        raise ValueError("当前没有待完成的复盘")
    remaining = len(table.queue)
    if getattr(table, "snapshot_version", 1) == 1:
        # Existing v1 archives require a marker on each skipped seat.
        for _, i in table.queue:
            table.minds[str(i)].update(lesson="", lesson_status="skipped")
    table.queue.clear()
    table.paused, table.error = False, ""
    table.status, table.period = "ended", "终局"
    return remaining


def _display_name(p):
    if not p["agent"] and not p.get("peer") and p["name"]=="我":
        return "房主"
    return p["name"]


class Table:
    def __init__(self, seats, sheriff=False, win="屠边"):
        if (not isinstance(seats, (list, tuple)) or len(seats) not in DECKS or
                type(sheriff) is not bool or win not in ("屠边","屠城")):
            raise ValueError("请选择有效的板子和胜利条件")
        self.snapshot_version, self.game_type, self.social = 2, "wolf", False
        self.players, self.minds = _new_seats(seats)
        deck=DECKS[len(seats)].copy()
        RNG.shuffle(deck)
        for player, role in zip(self.players, deck):
            player.update(role=role, shown=False)
        self.day=1
        self.win=win
        self.sheriff=sheriff
        self.chief=0
        self.save=self.poison=True
        self.result=""
        self.log=[]
        self.votes=[]
        self.ratings=[]
        self.summary=None
        self.queue=[]
        self.period="夜晚"
        self.checked=[]
        self.status="playing"
        self.rev=1
        # Seat zero is the host when spectating. Internal rev still fences all writes.
        self.view_offsets=[0]*(len(self.players)+1)
        self.turn_key=secrets.token_hex(12)
        self.error=""
        self.paused=False
        self.stale=0
        self.say(f"欢迎入座。{len(seats)} 人暗牌 · {win} · "+("有警长" if sheriff else "无警长")+"。请查看法官私信。")
        for p in self.players:
            self.dm(p["id"],"你的身份是"+p["role"]+"。")
        self.say("狼队成员为 "+nums(self.live(WOLF)),"wolves")
        self.add("night")
        self.advance()

    @classmethod
    def load(cls, data):
        data=deepcopy(data)
        table=cls.__new__(cls)
        table.__dict__.update(data)
        if data.get("snapshot_version") == 2:
            return table
        if "view_offsets" not in data:
            # Legacy saves counted hidden moves. Start a fresh client revision range.
            table.view_offsets=[(1 << 40)-table.rev]*(len(table.players)+1)
        if not hasattr(table,"turn_key"):
            table.turn_key=secrets.token_hex(12)
        saved=data.get("minds") or {}
        table.minds={}
        for p in table.players:
            seat=str(p["id"])
            table.minds[seat]=saved.get(seat) or _legacy_mind(p)
            p.pop("persona",None)
            p.pop("lessons",None)
        return table

    def player(self,i):
        return self.players[i-1]

    def live(self,role=None):
        return [p["id"] for p in self.players if p["alive"] and (not role or p["role"]==role)]

    def agents(self):
        return [p["id"] for p in self.players if p["agent"]]

    def say(self,text,ch="public",author=0,to=0):
        self.log.append(dict(ch=ch,author=author,to=to,text=text,day=self.day,period=self.period,
                             ts=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")))

    def dm(self,i,text):
        self.say(text,"dm",to=i)

    def add(self,op,seats=None):
        for i in [0] if seats is None else seats:
            self.queue.append([op,i])

    def advance(self):
        # No player action can be accepted unless it is at the head of this queue.
        while self.queue:
            op,i=self.queue[0]
            if i:
                if op=="award" or self.player(i)["alive"]:
                    return
                self.queue.pop(0)
                continue
            self.queue.pop(0)
            getattr(self,"step_"+op)()

    def step_night(self):
        self.period="夜晚"
        self.start_count=len(self.live())
        self.say(f"第 {self.day} 夜 · 天黑请闭眼。")
        self.knife=self.toxin=0
        self.saved=False
        self.votes=[]
        wolves=self.live(WOLF)
        self.add("plan",wolves)
        self.add("kill",wolves)
        self.add("knife")

    def step_knife(self):
        leaders=top(Counter(i for _,i in self.votes))
        self.knife=RNG.choice(leaders)
        self.say("狼队决定"+(f"袭击 {self.knife} 号。" if self.knife else "空刀。"),"wolves")
        for w in self.live(WITCH):
            if self.save:
                self.dm(w,"今晚"+(f"{self.knife} 号被袭击。" if self.knife else "无人被袭击。"))
            if self.poison or (self.save and self.knife and self.knife!=w):
                self.add("brew",[w])
        self.add("check",self.live(SEER))
        self.add("dawn")

    def step_dawn(self):
        self.period="白天"
        self.say("天亮了。")
        if self.sheriff and self.day==1:
            self.runners=[]
            self.say("先竞选警长，暂不公布夜间结果。")
            self.add("run",self.live())
            self.add("campaign")
        else:
            self.add("report")

    def step_campaign(self):
        RNG.shuffle(self.runners)
        self.say("上警名单及发言顺序："+nums(self.runners))
        self.electors=[i for i in self.live() if i not in self.runners]
        if len(self.runners)>1:
            self.add("campaign",self.runners)
            self.add("drop",self.runners)
        self.add("election")

    def step_election(self):
        self.say("最终候选人："+nums(self.runners))
        if len(self.runners)==1:
            self.chief=self.runners[0]
            self.say(f"{self.chief} 号当选警长。")
            self.add("report")
        elif not self.runners or not self.electors:
            self.say("无人参选或无人可投，本局无警长。")
            self.add("report")
        else:
            self.ballot("elect",self.runners,self.electors)

    def step_report(self):
        deaths={}
        if self.knife and not self.saved:
            deaths[self.knife]="刀"
        if self.toxin:
            deaths[self.toxin]="毒"
        self.say(("昨夜倒下："+nums(sorted(deaths))+"。") if deaths else "昨夜是平安夜。")
        self.resolve_deaths(deaths,"speeches")

    def resolve_deaths(self,deaths,after):
        # Simultaneous deaths must not reveal knife vs poison through last words.
        # A later hunter shot still appends its target after this group.
        self.dying=sorted(deaths)
        self.after=after
        for i,cause in deaths.items():
            self.say(f"{i} 号倒下，原因：{cause}。","audit")
            if self.player(i)["role"]==HUNTER and cause in ("刀","放逐"):
                self.say(f"{i} 号猎人可在出局前开枪。")
                self.add("gun",[i])
        self.add("transfer")

    def step_transfer(self):
        if self.chief in self.dying:
            self.add("badge",[self.chief])
        if self.after=="tomorrow" or self.day==1:
            self.add("last",self.dying)
        self.add("settle")

    def step_settle(self):
        for i in self.dying:
            self.player(i)["alive"]=False
        if self.dying:
            self.say("出局："+nums(sorted(self.dying))+"。")
        good=[i for i in self.live() if self.player(i)["role"]!=WOLF]
        villagers=self.live(VILLAGER)
        if not self.live(WOLF):
            self.finish("好人阵营获胜" if good else "双方同归于尽，平局")
        elif not good or (self.win=="屠边" and (not villagers or len(good)==len(villagers))):
            self.finish("狼人阵营获胜")
        else:
            self.add(self.after)

    def step_speeches(self):
        if self.chief:
            self.add("direction",[self.chief])
        else:
            self.speak_order(RNG.choice(self.live()),1)

    def speak_order(self,start,delta):
        order=[(start-1+i*delta)%len(self.players)+1 for i in range(len(self.players))]
        order=[i for i in order if self.player(i)["alive"]]
        self.say("发言顺序："+nums(order))
        self.add("talk",order)
        self.add("exile")

    def step_exile(self):
        self.ballot("vote",self.live(),[i for i in self.live() if not self.player(i)["shown"]])

    def ballot(self,kind,candidates,voters,again=False):
        self.kind,self.candidates,self.again=kind,candidates,again
        self.votes=[]
        self.say(("警长选举" if kind=="elect" else "放逐投票")+(" · 复投" if again else "")+"。投票结束后统一公布。")
        self.add(kind,voters)
        self.add("tally")

    def step_tally(self):
        counts=Counter()
        for i,k in self.votes:
            if k:
                counts[k]+=1.5 if i==self.chief else 1
        leaders=top(counts)
        self.say("投票结果 · "+"，".join(f"{i}→{k or '弃票'}" for i,k in self.votes)+
                 ("。票数："+"，".join(f"{k}号 {v:g}票" for k,v in sorted(counts.items())) if counts else "。无人得票"))
        election=self.kind=="elect"
        if len(leaders)>1 and not self.again:
            self.say("平票 PK："+nums(leaders))
            self.add("duel",leaders)
            voters=self.electors if election else [i for i in self.live() if i not in leaders and not self.player(i)["shown"]]
            self.add("revote")
            self.revote=[self.kind,leaders,voters]
            return
        target=leaders[0] if len(leaders)==1 else 0
        if election:
            self.chief=target
            self.say(f"{target} 号当选警长。" if target else "本局无警长。")
            self.add("report")
        elif not target:
            self.say("本轮无人被放逐。")
            self.add("tomorrow")
        else:
            self.say(f"{target} 号被投票放逐。")
            p=self.player(target)
            if p["role"]==FOOL and not p["shown"]:
                self.add("reveal",[target])
            else:
                self.resolve_deaths({target:"放逐"},"tomorrow")

    def step_revote(self):
        self.ballot(*self.revote,again=True)

    def step_tomorrow(self):
        self.stale=self.stale+1 if self.start_count==len(self.live()) else 0
        if self.stale==3:
            self.paused=True
            self.error="连续三天无人出局，已暂停以节省额度。可继续对局。"
            self.stale=0
        self.day+=1
        self.add("night")


    def finish(self,result):
        self.queue=[]
        self.paused=False
        self.error=""
        self.status="scoring"
        self.period="终局"
        self.result=result
        self.say(result+"。身份揭晓："+ "，".join(f"{p['id']}号 {p['role']}" for p in self.players))
        self.report_end=len(self.log)
        if not self.agents():
            self.say("全局行为日志已公示。全真人对局不进行 Agent 评选。")
            self.status="ended"
            return
        self.say("全局行为日志已公示。所有 Agent 席各投一票 MVP 和一票背锅位，可自投。")
        self.add("award",self.agents())
        self.add("scores")

    def step_scores(self):
        agents=self.agents()
        scores=[]
        titles=[]
        for index,label in ((1,"MVP"),(2,"背锅位")):
            counts=Counter(row[index] for row in self.ratings)
            winners=top(counts)
            titles.append(label+" · "+nums(winners)+f"（{counts[winners[0]]} 票）")
            scores.append(dict(title=label,winners=winners,counts={str(i):counts[i] for i in agents}))
        self.summary=dict(scores=scores,ratings=self.ratings)
        self.say("评选结果："+ "，".join(titles)+"。\n每席投票（MVP / 背锅位）\n"+
                 "，".join(f"{i}号 → {m} / {b}" for i,m,b in self.ratings))
        self.status="ended"

    def options(self):
        op,i=self.queue[0]
        others=[k for k in self.live() if k!=i]
        def choices(seats):
            return {str(k):f"{k}号 · "+_display_name(self.player(k)) for k in seats}
        if op in SPEECH:
            opts={"say":"发送","skip":"跳过"}
            if op in ("talk","duel") and self.player(i)["role"]==WOLF and not (op=="duel" and self.kind=="elect"):
                opts["boom"]="自爆"
            return opts
        if op=="kill":
            return {**choices(self.live()),"0":"空刀"}
        if op=="brew":
            opts={"pass":"不用药"}
            if self.save and self.knife and self.knife!=i:
                opts["save"]=f"解救 {self.knife} 号"
            if self.poison:
                opts.update({"p"+k:"毒 "+v for k,v in choices(others).items()})
            return opts
        if op=="check":
            return choices([k for k in others if k not in self.checked] or others)
        if op in ("vote","elect"):
            return {**choices(self.candidates),"0":"弃票"}
        if op=="run":
            return {"yes":"上警","no":"不上警"}
        if op=="drop":
            return {"no":"继续竞选","yes":"退水"}
        if op=="direction":
            return {"1":"顺时针","-1":"逆时针"}
        if op in ("gun","badge"):
            return {**choices([k for k in others if k not in self.dying]),"0":"不开枪" if op=="gun" else "撕警徽"}
        if op=="reveal":
            return {"yes":"翻牌免于放逐并失去投票权","no":"不翻牌，接受放逐"}
        if op=="award":
            return choices(self.agents())
        raise ValueError("未知阶段")

    def request(self):
        op,i=self.queue[0]
        return dict(id=i,op=op,title=TITLES[op],options=self.options(),speech=op in SPEECH)

    def act(self,i,choice,text="",second="",*,reads=None,note=""):
        if (not self.queue or self.paused or type(i) is not int or self.queue[0][1]!=i or
                (self.queue[0][0]!="award" and not self.player(i)["alive"])):
            raise ValueError("尚未轮到此席")
        op=self.queue[0][0]
        opts=self.options()
        if not isinstance(choice,str) or choice not in opts:
            raise ValueError("无效行动")
        if op=="award" and (not isinstance(second,str) or second not in opts):
            raise ValueError("请分别选择两项奖项的 Agent 席位")
        if op in SPEECH and choice=="say":
            if not isinstance(text,str) or not 0<len(text.strip())<=500:
                raise ValueError("请填写 1 至 500 字的发言")
            if any("\ud800"<=c<="\udfff" for c in text):
                raise ValueError("发言含无效字符")
        day,period=self.day,self.period
        log_start=len(self.log)
        self.queue.pop(0)
        if op=="award":
            self.ratings.append([i,int(choice),int(second)])
        elif op in SPEECH:
            if choice=="boom":
                self.queue=[]
                self.say(f"{i} 号狼人自爆，白天发言结束。")
                self.resolve_deaths({i:"自爆"},"tomorrow")
            else:
                body=text.strip() if choice=="say" else "（跳过）"
                self.say(("遗言 · " if op=="last" else "")+body,"wolves" if op=="plan" else "public",i)
                if op=="last":
                    self.player(i)["alive"]=False
        elif op in ("vote","elect","kill"):
            self.votes.append([i,int(choice)])
            self.say(f"{i} 号{TITLES[op]} · {opts[choice]}","audit")
        elif op=="brew":
            if choice=="save":
                self.save=False
                self.saved=True
            elif choice!="pass":
                self.poison=False
                self.toxin=int(choice[1:])
            self.dm(i,"女巫行动 · "+opts[choice])
        elif op=="check":
            target=int(choice)
            self.checked.append(target)
            self.dm(i,f"查验 {target} 号 · "+("狼人" if self.player(target)["role"]==WOLF else "好人"))
        elif op in ("run","drop"):
            if choice=="yes":
                if op=="run":
                    self.runners.append(i)
                else:
                    self.runners.remove(i)
            self.say(f"{i} 号 · "+opts[choice],"audit")
        elif op=="direction":
            self.say(f"{i} 号警长选择{opts[choice]}发言。")
            self.speak_order((i-1+int(choice))%len(self.players)+1,int(choice))
        elif op=="gun":
            if choice!="0":
                self.dying.append(int(choice))
            self.say(f"{i} 号猎人"+("带走 "+choice+" 号。" if choice!="0" else "没有开枪。"))
        elif op=="badge":
            self.chief=int(choice)
            self.say(f"警徽交给 {choice} 号。" if self.chief else "警徽已撕毁。")
        elif op=="reveal":
            self.say(f"{i} 号白痴 · {opts[choice]}","audit")
            if choice=="yes":
                self.player(i)["shown"]=True
                self.say(f"{i} 号翻开白痴牌，保留发言权，失去投票权。")
                self.add("tomorrow")
            else:
                self.resolve_deaths({i:"放逐"},"tomorrow")
        self.advance()
        # Players vote with revealed identities. Keep their original assessments.
        if op != "award":
            _remember(self,i,day,period,reads,note)
        # A pause or spectator toggle does not move the action queue.
        self.turn_key=secrets.token_hex(12)
        self._hide_private_steps(op,i,log_start)
        self.rev+=1

    def view_revision(self,seat):
        return self.rev+self.view_offsets[seat]

    def _hide_private_steps(self,op,actor,log_start):
        # Count a change once for each observer who can see it. Pauses and resumes
        # increment rev outside act() and therefore invalidate every old submission.
        if self.result or op in PUBLIC or not self.queue or self.queue[0][0] in PUBLIC:
            return
        changes=self.log[log_start:]
        if any(row["ch"]=="public" for row in changes):
            return
        for seat in range(len(self.view_offsets)):
            if seat in (actor,self.queue[0][1]):
                continue
            if not any(self._visible_to(row,seat) for row in changes):
                self.view_offsets[seat]-=1

    def _visible_to(self,row,i):
        return (row["ch"]=="public" or (row["ch"]=="dm" and row["to"]==i) or
                (row["ch"]=="wolves" and i and self.player(i)["role"]==WOLF))

    def visible(self,i,god=False):
        allowed = {"ch", "author", "to", "text", "day", "period", "ts"}
        return [{k: v for k, v in r.items() if k in allowed}
                for r in self.log if god or self._visible_to(r,i)]

    def roster(self,i,god=False,*,remote=False):
        wolf=i and self.player(i)["role"]==WOLF
        return [dict(id=p["id"], alive=p["alive"], shown=p["shown"],
                     name=_display_name(p) if remote else p["name"],
                     agent=bool(p["agent"]) if remote else p["agent"],
                     role=p["role"] if god or p["id"]==i or p["shown"] or
                     (wolf and p["role"]==WOLF) else "") for p in self.players]

    def human(self,peer=None):
        return next((s["id"] for s in self.players if not s["agent"] and s.get("peer")==peer),0)

    def view(self,god=False,peer=None):
        me=self.human(peer)
        god=god is True and peer is None
        if peer is not None and not me:
            raise ValueError("尚未分配席位")
        reveal=god or bool(self.result)
        action=self.request() if self.queue else None
        public=action and action["op"] in PUBLIC
        my_turn=action and me==action["id"]
        if my_turn:
            action["turn_key"]=self.turn_key
        if my_turn or reveal or public:
            stage=action["title"] if action else "已结束"
            actor=action["id"] if action else 0
        else:
            stage="夜间行动" if self.period=="夜晚" else "等待全员行动"
            actor=0
        roster=self.roster(me,reveal,remote=peer is not None)
        state=dict(day=self.day,period=self.period,phase=stage,actor=actor,me=me,
                    status=self.status,paused=self.paused,error=self.error if peer is None else "",rev=self.view_revision(me),
                    players=roster,logs=self.visible(me,reveal),chief=self.chief,
                    sheriff=self.sheriff,win=self.win,action=action if my_turn else None,
                    result=self.result,summary=deepcopy(self.summary),report_end=getattr(self,"report_end",0),
                    rated=len(self.ratings),total=len(self.agents()))
        if me:
            state["my_mind"]=_local_mind(self.minds[str(me)])
        if god:
            state["minds"]={key:_local_mind(m) for key,m in self.minds.items()}
        return state

    def prompt(self):
        action=self.request()
        i=action["id"]
        if not self.player(i)["alive"] and action["op"]!="award":
            raise ValueError("出局席位禁止接收对局信息")
        lines=self.visible(i,bool(self.result))
        if self.result:
            lines=lines[:self.report_end]
        else:
            # Pin the player's private results even after many public messages.
            lines=[r for r in lines[:-40] if r["ch"]=="dm"]+lines[-40:]
        roster=self.roster(i,bool(self.result),remote=True)
        return dict(seat=i,players=roster,day=self.day,period=self.period,
                    deck=dict(Counter(DECKS[len(self.players)])),win=self.win,sheriff=self.sheriff,
                    chief=self.chief,action=action,history=lines,result=self.result,
                    mind=_local_mind(self.minds[str(i)]))

