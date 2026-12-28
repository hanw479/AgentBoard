"""百万美金 · 雾港竞标。每桌独立，所有可恢复状态都保存在 vars(table) 中。"""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import random
import secrets

from werewolf import _display_name, _local_mind, _new_seats, _remember, _review_prompt, _skip_reviews


RNG = random.SystemRandom()
ROLES = {
    "领航": "若全港只有你获聘，额外获得 2 百万。",
    "鉴宝": "若本轮热门是鉴宝，获聘时除热门奖励外再得 2 百万。",
    "护航": "落选时收回全部报价。",
    "报务": "若本轮至少两人退席，获聘时额外获得 2 百万。",
    "经纪": "若本轮成功买退他人，获聘时额外获得 2 百万。",
}
CONTRACTS = (
    ("雾钟礁引航", 9, "领航"),
    ("沉灯拍卖行验货", 10, "鉴宝"),
    ("北堤运冰船队", 11, "护航"),
    ("月弧沙洲测绘", 12, "领航"),
    ("潮痕窑瓷器清点", 13, "鉴宝"),
    ("赤尾浮桥押运", 14, "护航"),
    ("白塔电台复航信号", 15, "报务"),
    ("星砂码头联营", 12, "经纪"),
)
TITLES = dict(seal="密封申报", negotiate="公开谈判", respond="答复买退",
              final="密封终选", review="赛后复盘")
SPEECH = {"negotiate", "respond"}


def _new_preferences(players, round_number):
    return {str(p["id"]): dict(round=round_number, enabled=False, ceiling=0, version=0)
            for p in players if not p["agent"]}


def validate_preferences(data):
    """Pre-preference rooms have no such field. Never silently enable an invalid rule."""
    if "preferences" not in data and data.get("snapshot_version") != 2:
        return
    prefs = data["preferences"]
    humans = {str(p["id"]) for p in data["players"] if not p["agent"]}
    if not isinstance(prefs, dict) or set(prefs) != humans:
        raise ValueError("报价偏好席位无效")
    for pref in prefs.values():
        if (not isinstance(pref, dict) or set(pref) != {"round", "enabled", "ceiling", "version"}
                or type(pref["round"]) is not int or pref["round"] != data["round"]
                or type(pref["enabled"]) is not bool
                or type(pref["ceiling"]) is not int or not 0 <= pref["ceiling"] <= 3
                or type(pref["version"]) is not int or not 0 <= pref["version"] < 2**53):
            raise ValueError("报价偏好存档无效")


class Table:
    def __init__(self, seats, no_repeat=False, random_leader=False):
        if not isinstance(seats, (list, tuple)) or not 3 <= len(seats) <= 8 or type(no_repeat) is not bool:
            raise ValueError("雾港竞标需要 3 至 8 个席位和有效的禁连职选项")
        if type(random_leader) is not bool:
            raise ValueError("无效的随机主持选项")
        self.snapshot_version, self.game_type, self.social = 2, "millions", False
        self.players, self.minds = _new_seats(seats)
        for player in self.players:
            player.update(cash=6, role="")
        self.rounds = 6
        self.round = 0
        self.no_repeat = no_repeat
        self.random_leader = random_leader
        self.roles = dict(list(ROLES.items())[:3 + (len(seats) >= 5) + (len(seats) >= 7)])
        cards = [dict(name=name, pool=pool, bonus=bonus) for name, pool, bonus in CONTRACTS
                 if bonus in self.roles]
        self.deck = RNG.sample(cards, self.rounds)
        self.status, self.paused, self.error = "playing", False, ""
        self.result, self.summary = "", None
        self.rev = 1
        self.turn_key = secrets.token_hex(12)
        self.log = []
        self.ledger = []
        self.report_end = self.rated = 0
        self.leader = RNG.randint(1, len(self.players)) if random_leader else 1
        self._start_round()

    @classmethod
    def load(cls, data):
        table = cls.__new__(cls)
        table.__dict__.update(deepcopy(data))
        if "preferences" not in data:
            table.preferences = _new_preferences(table.players, table.round)
        return table

    @property
    def contract(self):
        return self.deck[self.round - 1]

    def player(self, i):
        if type(i) is not int or not 1 <= i <= len(self.players):
            raise ValueError("无效的席位")
        return self.players[i - 1]

    def human(self, peer=None):
        return next((p["id"] for p in self.players if not p["agent"] and p.get("peer") == peer), 0)

    def set_preference(self, i, round_number, version, enabled):
        """A seat's switch is independent of the turn, including an outstanding offer."""
        if self.player(i)["agent"] or self.status != "playing":
            raise ValueError("仅对局中的真人席可设置报价偏好")
        pref = self.preferences[str(i)]
        if (type(round_number) is not int or round_number != self.round
                or type(version) is not int or version != pref["version"]):
            raise ValueError("轮次或报价偏好已变化，请刷新后重试")
        if type(enabled) is not bool:
            raise ValueError("无效的报价偏好")
        pref.update(enabled=enabled, version=version + 1)

    def agents(self):
        return [p["id"] for p in self.players if p["agent"]]

    def say(self, text, author=0, to=0):
        ch = "dm" if to else "public"
        self.log.append(dict(ch=ch, channel=ch, author=author, to=to, text=text, day=self.round,
                             period=self.period, ts=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")))

    def _active(self):
        order = self.players[self.leader - 1:] + self.players[:self.leader - 1]
        return [p["id"] for p in order if not p["withdrawn"]]

    def _phase(self, op):
        self.period = TITLES[op]
        self.queue = [[op, i] for i in self._active()]

    def _start_round(self):
        if self.round:
            self.leader = self.leader % len(self.players) + 1
        self.round += 1
        self.preferences = _new_preferences(self.players, self.round)
        self.offer = None
        self.counts = {}
        for p in self.players:
            # cash 始终是能动用的余额。公开总资产还要加回密封托管，避免通过差额猜价。
            p.update(previous=p["role"] if self.no_repeat else "", role="", bid=None,
                     opening=p["cash"], escrow=0, withdrawn=False, submitted=False, bought=False)
        self._phase("seal")
        card = self.contract
        self.say(f"第 {self.round} 轮 · {card['name']}，委托金 {card['pool']} 百万，"
                 f"热门职位为{card['bonus']}。由 {self.leader} 号主持，请依次密封申报。")
        if self.no_repeat and self.round > 1:
            self.say("本轮不得连任。上轮职位为" + "，".join(f"{p['id']} 号{p['previous']}" for p in self.players) + "。")

    def options(self):
        if not self.queue:
            return {}
        op, i = self.queue[0]
        p = self.player(i)
        if op == "seal":
            return {f"{role}:{bid}": f"{role} · 报价 {bid} 百万"
                    for role in self.roles if role != p["previous"]
                    for bid in range(min(2, p["cash"]) + 1)}
        if op == "respond":
            offer = self.offer
            return {"accept": f"接受 {offer['from']} 号的 {offer['amount']} 百万并退席",
                    "reject": "拒绝并留场"}
        if op == "review":
            return {"review": "完成个人复盘"}
        opts = {"stay": "留场", "withdraw": "退席并取回报价"}
        if op == "negotiate":
            for k in self._active():
                if k != i:
                    for amount in range(1, min(3, p["cash"]) + 1):
                        opts[f"offer:{k}:{amount}"] = f"出 {amount} 百万请 {k} 号退席"
        elif op == "final" and p["cash"] and p["bid"] < 3:
            opts["raise"] = "留场并密封追加 1 百万"
        return opts

    def request(self):
        if not self.queue:
            raise ValueError("当前没有待执行的行动")
        op, i = self.queue[0]
        return dict(op=op, id=i, title=TITLES[op], options=self.options(),
                    speech=op in SPEECH, turn_key=self.turn_key)

    def _withdraw(self, p):
        p["cash"] += p["escrow"]
        p["escrow"] = 0
        p["withdrawn"] = True
        self.queue = [turn for turn in self.queue if turn[1] != p["id"]]

    def _respond(self, p, choice):
        offer, self.offer = self.offer, None
        source, amount, target = offer["from"], offer["amount"], p["id"]
        if choice == "accept":
            payer = self.player(source)
            payer["cash"] -= amount
            payer["bought"] = True
            p["cash"] += amount
            self._withdraw(p)
            self.say(f"{target} 号接受买退。{source} 号已支付 {amount} 百万，{target} 号退席并收回报价。")
        else:
            pref = self.preferences.get(str(target))
            if pref:
                # 自动拒绝的金额不超过既有上限，只有手动拒绝才能提高上限。
                pref["ceiling"] = max(pref["ceiling"], amount)
            self.say(f"{target} 号拒绝了 {source} 号的买退提议。")

    def act(self, i, choice, text="", second="", *, reads=None, note=""):
        self._apply(i, choice, text, second, reads=reads, note=note)
        self.rev += 1
        self.turn_key = secrets.token_hex(12)

    def _apply(self, i, choice, text="", second="", *, reads=None, note=""):
        """Apply the rules to a live draft or an isolated replay of a saved ledger."""
        if not self.queue or self.paused or type(i) is not int or self.queue[0][1] != i:
            raise ValueError("尚未轮到此席")
        op = self.queue[0][0]
        p = self.player(i)
        if op != "review" and p["withdrawn"]:
            raise ValueError("退席后本轮不能再行动")
        if not isinstance(choice, str) or choice not in self.options() or second != "":
            raise ValueError("无效行动")
        if not isinstance(text, str) or (op not in SPEECH and text):
            raise ValueError("仅谈判和答复时可附带发言")
        if len(text) > 500 or any(not c.isprintable() and c not in "\t\n\r" for c in text):
            raise ValueError("发言最多 500 字，且不得包含无效字符")

        self.queue.pop(0)
        if op == "review":
            self.rated += 1
            if not self.queue:
                self.status, self.period = "ended", "终局"
                self.say("所有模型席已完成个人复盘。")
        else:
            _remember(self, i, self.round, self.period, reads, note)
            if text.strip():
                self.say(text.strip(), author=i)
            if op == "seal":
                role, raw = choice.split(":")
                bid = int(raw)
                p.update(role=role, bid=bid, escrow=bid, cash=p["cash"] - bid, submitted=True)
                self.say(f"你申报了{role}，已托管 {bid} 百万。", to=i)
            elif op == "respond":
                self._respond(p, choice)
            elif choice == "withdraw":
                self._withdraw(p)
                self.say(f"{i} 号主动退席，收回报价。")
            elif op == "negotiate" and choice.startswith("offer:"):
                target, amount = map(int, choice.split(":")[1:])
                self.offer = {"from": i, "to": target, "amount": amount}
                self.say(f"{i} 号出价 {amount} 百万，请 {target} 号退席。")
                pref = self.preferences.get(str(target))
                if pref and pref["enabled"] and amount <= pref["ceiling"]:
                    self.period = TITLES["respond"]
                    self._respond(self.player(target), "reject")
                else:
                    self.queue.insert(0, ["respond", target])
            elif op == "negotiate":
                self.say(f"{i} 号决定留场。")
            else:
                if choice == "raise":
                    p["cash"] -= 1
                    p["escrow"] += 1
                    p["bid"] += 1
                self.say(f"你选择留场，最终报价 {p['bid']} 百万。", to=i)
            self._advance(op)

    def _advance(self, op):
        # 每阶段只排一次席。买退只能插入一次即时答复，答复不会产生新的提议。
        active = self._active()
        if len(active) == 1:
            self.queue.clear()
            self.say(f"只剩 {active[0]} 号在场，自动留场。")
            self._settle()
        elif self.queue:
            self.period = TITLES[self.queue[0][0]]
        elif op == "seal":
            counts = Counter(p["role"] for p in self.players)
            self.counts = {r: counts[r] for r in self.roles}
            self._phase("negotiate")
            self.say("申报人数 · " + "，".join(f"{r} {n} 人" for r, n in self.counts.items()) + "。")
        elif op in SPEECH:
            self._phase("final")
            self.say("谈判结束，请依次终选。留场者的最终报价将在亮牌时公布。")
        else:
            self._settle()

    def _settle(self):
        self.period = "亮牌结算"
        card = self.contract
        active = [p for p in self.players if not p["withdrawn"]]
        retired = len(self.players) - len(active)
        hired = set()
        for role in self.roles:
            group = [p for p in active if p["role"] == role]
            if not group:
                continue
            highest = max(p["bid"] for p in group)
            top = [p["id"] for p in group if p["bid"] == highest]
            if len(top) == 1:
                hired.add(top[0])
        share = card["pool"] // len(hired) if hired else 0
        remainder = card["pool"] - share * len(hired)
        rows, lines = [], []
        for p in self.players:
            i, role, bid = p["id"], p["role"], p["bid"]
            # 亮牌前只有买退会改变含托管的总资产，已退席的报价已全额退回。
            trade = p["cash"] + p["escrow"] - p["opening"]
            details = dict(share=0, hot=0, skill=0, cost=0, trade=trade)
            if p["withdrawn"]:
                outcome, role, bid = "退席", "", None
            elif i in hired:
                outcome = "获聘"
                hot = role == card["bonus"]
                extra = ((role == "领航" and len(hired) == 1) or
                         (role == "鉴宝" and hot) or
                         (role == "报务" and retired >= 2) or
                         (role == "经纪" and p["bought"]))
                details.update(share=share, hot=int(hot), skill=2 if extra else 0, cost=-bid)
            else:
                outcome = "落选"
                details["cost"] = 0 if role == "护航" else -min(1, bid)
            delta = sum(details.values())
            p["cash"] = p["opening"] + delta
            p["escrow"] = 0
            rows.append(dict(id=i, role=role, bid=bid, outcome=outcome, delta=delta,
                             cash=p["cash"], details=details))
            label = f"{role}报 {bid}，" if role else ""
            lines.append(f"{i} 号{label}{outcome}，净变动 {delta:+d}，资产 {p['cash']}")
        self.ledger.append(dict(round=self.round, contract=card.copy(), share=share, rows=rows))
        self.say(f"第 {self.round} 轮 · {len(hired)} 人获聘，每人分得 {share} 百万，"
                 f"{remainder} 百万回港。\n" + "\n".join(lines))
        if self.round < self.rounds:
            self._start_round()
            return

        ranking = sorted((dict(id=p["id"], cash=p["cash"]) for p in self.players),
                         key=lambda r: -r["cash"])
        peak = ranking[0]["cash"]
        winners = [r["id"] for r in ranking if r["cash"] == peak]
        self.summary = dict(winners=winners, ranking=ranking)
        names = "、".join(f"{i} 号" for i in winners)
        self.result = f"{names}以 {peak} 百万" + ("并列获胜" if len(winners) > 1 else "获胜")
        self.period = "终局"
        self.say(self.result + "。")
        self.report_end = len(self.log)
        self.queue = [["review", i] for i in self.agents()]
        if self.queue:
            self.status, self.period = "scoring", TITLES["review"]
        else:
            self.status = "ended"

    def skip_review(self):
        """房主可结束剩余个人复盘，六轮结算和已经提交的复盘保持不变。"""
        remaining = _skip_reviews(self)
        self.say(f"房主提前结束复盘，跳过了剩余 {remaining} 个模型席的个人复盘。")

    def finish(self, result):
        """主持人提前结束时退还未结算的报价，已成交的买退仍有效。"""
        if self.status != "playing":
            raise ValueError("对局已结算")
        for p in self.players:
            p["cash"] += p["escrow"]
            p["escrow"] = 0
        self.queue.clear()
        self.offer = None
        self.paused, self.error = False, ""
        self.status, self.period, self.result = "ended", "终局", result
        self.say(result)
        self.report_end = len(self.log)

    def visible(self, i, god=False):
        return [row.copy() for row in self.log if god or row["ch"] == "public" or row["to"] == i]

    def _snapshot(self, i, *, god=False, remote=False):
        # 使用白名单构造视图，绝不直接拷贝含余额、托管额和联机凭证的原始玩家。
        players = []
        revealed = len(self.ledger) == self.round
        for p in self.players:
            show = god or p["id"] == i or (revealed and not p["withdrawn"])
            players.append(dict(id=p["id"], name=_display_name(p) if remote else p["name"],
                                agent=bool(p["agent"]) if remote else p["agent"],
                                alive=True, cash=p["cash"] + p["escrow"], withdrawn=p["withdrawn"],
                                submitted=p["submitted"], previous=p["previous"],
                                role=p["role"] if show else "", bid=p["bid"] if show else None))
        return dict(game_type=self.game_type, round=self.round, rounds=self.rounds,
                    day=self.round, period=self.period, leader=self.leader, no_repeat=self.no_repeat,
                    contract=self.contract.copy(), roles=self.roles.copy(), counts=self.counts.copy(),
                    offer=self.offer.copy() if self.offer else None, players=players,
                    phase=self.period if self.queue else "已结束", actor=self.queue[0][1] if self.queue else 0,
                    me=i, status=self.status, result=self.result, summary=deepcopy(self.summary),
                    action=self.request() if self.queue and self.queue[0][1] == i else None,
                    chief=0, sheriff=False, win="六轮后总资产最高者获胜，可并列")

    def view(self, god=False, peer=None):
        me = self.human(peer)
        if peer is not None and not me:
            raise ValueError("尚未分配席位")
        god = god is True and peer is None
        state = self._snapshot(me, god=god, remote=peer is not None)
        logs = self.visible(me, god)
        # 复盘分界取本席可见记录中的位置，避免通过私信条数推断密封行动。
        end = len(logs) - (len(self.log) - self.report_end) if self.report_end else 0
        state.update(logs=logs, ledger=deepcopy(self.ledger), paused=self.paused, error=self.error if peer is None else "",
                     rev=self.rev, rated=self.rated, total=len(self.agents()), report_end=end)
        if me:
            state["my_mind"] = _local_mind(self.minds[str(me)])
            state["preference"] = self.preferences[str(me)].copy()
        if god:
            state["minds"] = {key: _local_mind(m) for key, m in self.minds.items()}
        return state

    def prompt(self):
        if not self.queue:
            raise ValueError("当前没有待执行的行动")
        if self.queue[0][0] == "review":
            return _review_prompt(self)
        i = self.queue[0][1]
        payload = self._snapshot(i, remote=True)
        payload["action"].pop("turn_key")
        lines = self.visible(i)
        if self.status == "playing":
            # 常规行动保留最近消息、本人私信和各轮的公开结算，不重复发送完整账本。
            lines = [r for r in lines[:-40] if r["ch"] == "dm" or r["period"] == "亮牌结算"] + lines[-40:]
        payload.update(seat=i, mind=_local_mind(self.minds[str(i)]), history=lines)
        return payload
