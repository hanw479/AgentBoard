"""Cross-field checks after game_checks has validated types, seats and deck."""
from collections import Counter
import re

from werewolf import FOOL, HUNTER, SEER, WITCH, WOLF, top


def _check(ok):
    if not ok:
        raise ValueError("狼人杀存档无效")


def _actions(op, seats):
    return [[op, i] for i in seats]


def _records(d, roles):
    # Only judge messages have a defined format. Players may quote them verbatim.
    identities, checked, plans = [], [], []
    shown, dead = set(), set()
    brewed = inspected = False
    decision, pending_gun = None, 0
    spent, doses, ballots, dying = set(), {}, [], {}
    for row in d["log"]:
        ch, author, to, text = (row[k] for k in ("ch", "author", "to", "text"))
        today = row["day"] == d["day"]
        if author:
            if row["period"] == "夜晚":
                _check(ch == "wolves" and roles[author] == WOLF)
                if today:
                    plans.append(author)
            else:
                _check(ch == "public")
            continue
        if text.startswith("你的身份是"):
            _check(ch == "dm" and text == f"你的身份是{roles[to]}。")
            identities.append(to)
        elif text.startswith("查验 "):
            _check(ch == "dm" and roles[to] == SEER)
            target = int(text.split()[1])
            team = "狼人" if roles[target] == WOLF else "好人"
            _check(text == f"查验 {target} 号 · {team}")
            checked.append(target)
            inspected |= today
        elif text.startswith(("今晚", "女巫行动")):
            _check(ch == "dm" and roles[to] == WITCH)
            if today and text.startswith("今晚"):
                _check(decision is not None)
                _check(text == (f"今晚{decision} 号被袭击。" if decision else "今晚无人被袭击。"))
            brewed |= today and text.startswith("女巫行动")
            dose = re.match(r"^女巫行动 · (毒|解救) (\d+)", text)
            if dose:
                drug, target = dose.groups()
                _check(drug not in spent and int(target) != to)
                spent.add(drug)
                if today:
                    doses[drug] = int(target)
        elif text.startswith(("狼队成员为", "狼队决定")):
            _check(ch == "wolves")
            if today and text.startswith("狼队决定"):
                _check(decision is None and row["period"] == "夜晚")
                choice = re.fullmatch(r"狼队决定(?:袭击 (\d+) 号|空刀)。", text)
                _check(choice)
                decision = int(choice[1] or 0)
                _check(decision == d["knife"] and decision in top(Counter(k for _, k in ballots)))
        elif re.match(r"^\d+ 号(?:(?:选择刀口|放逐投票|选举警长|白痴)? · |倒下，原因)", text):
            _check(ch == "audit")
            if today:
                vote = re.match(r"^(\d+) 号(?:选择刀口|放逐投票|选举警长) · (?:(\d+)号|空刀|弃票)", text)
                if vote:
                    ballots.append([int(vote[1]), int(vote[2] or 0)])
                if " 号倒下，原因：" in text and not vote:
                    dying[int(text.split()[0])] = text.split("：")[1].rstrip("。")
        else:
            _check(ch != "dm")
            if text.startswith("出局："):
                dead.update(map(int, re.findall(r"(\d+)号", text)))
                _check(not pending_gun)
                dying.clear()
            elif today and text.startswith(("警长选举", "放逐投票")):
                ballots.clear()
            elif today and re.match(r"^\d+ 号猎人", text):
                hunter = int(text.split()[0])
                _check(ch == "public" and roles[hunter] == HUNTER and dying.get(hunter) in ("刀", "放逐"))
                if text == f"{hunter} 号猎人可在出局前开枪。":
                    _check(not pending_gun)
                    pending_gun = hunter
                else:
                    shot = re.fullmatch(r"\d+ 号猎人(?:带走 (\d+) 号|没有开枪)。", text)
                    _check(shot and pending_gun == hunter)
                    pending_gun = 0
                    if shot[1]:
                        target = int(shot[1])
                        _check(target in roles and target not in dying and target not in dead)
                        dying[target] = "枪"
            elif re.match(r"^\d+ 号翻开白痴牌", text):
                shown.add(int(text.split()[0]))
    _check(identities == list(roles) and checked == d["checked"])
    _check(d["save"] == ("解救" not in spent) and d["poison"] == ("毒" not in spent))
    _check(d["saved"] == ("解救" in doses) and d["toxin"] == doses.get("毒", 0))
    _check(not d["saved"] or doses["解救"] == d["knife"])
    if d["status"] == "playing":
        op, actor = d["queue"][0]
        _check((decision is None) == (op in ("plan", "kill")))
        _check(pending_gun == (actor if op == "gun" else 0))
        _check(ballots == d["votes"])
        _check(bool(dying) == (d["queue"][0][0] in ("gun", "badge", "last")))
        if dying:
            _check(set(dying) == set(d["dying"]))
            night = any(c in ("刀", "毒") for c in dying.values())
            _check(d["after"] == ("speeches" if night else "tomorrow"))
    _check(all(roles[i] == FOOL for i in shown))
    _check(shown == {p["id"] for p in d["players"] if p["shown"]})
    _check((d["log"][-1]["day"], d["log"][-1]["period"]) == (d["day"], d["period"]))
    return dead, plans, brewed, inspected


def _night(d, live, roles, plans, brewed, inspected):
    wolves = [i for i in live if roles[i] == WOLF]
    ballots = d["votes"]
    _check(wolves and plans == wolves[:len(plans)] and not inspected)
    _check([i for i, _ in ballots] == wolves[:len(ballots)])
    _check(all(not target or target in live for _, target in ballots))
    if len(ballots) < len(wolves):
        _check(not ballots or plans == wolves)
        _check(not (d["knife"] or d["toxin"] or d["saved"] or brewed))
        return (_actions("plan", wolves[len(plans):]) + _actions("kill", wolves[len(ballots):])
                + [["knife", 0]])
    _check(plans == wolves and d["knife"] in top(Counter(k for _, k in ballots)))
    queue = []
    for i in live:
        if roles[i] == WITCH and not brewed and (d["poison"] or (d["save"] and d["knife"] not in (0, i))):
            queue.append(["brew", i])
    queue.extend(_actions("check", [i for i in live if roles[i] == SEER]))
    return queue + [["dawn", 0]]


def _speakers(d):
    # Each speech stage starts immediately after a judge announcement.
    spoken = []
    for row in reversed(d["log"]):
        if not row["author"] or row["ch"] != "public":
            break
        spoken.append(row["author"])
    return spoken[::-1]


def _pending_speeches(d, op, order):
    spoken = _speakers(d)
    _check(order[:len(spoken)] == spoken)
    return _actions(op, order[len(spoken):])


def _ballot(d, live):
    kind, candidates, votes = d["kind"], d["candidates"], d["votes"]
    election = kind == "elect"
    if election:
        _check(d["sheriff"] and d["day"] == 1 and not d["chief"])
        _check(_campaign(d, live) == [["election", 0]])
        pool, voters = d["runners"], d["electors"]
        _check(len(pool) > 1 and voters and set(pool).isdisjoint(voters))
    else:
        pool = live
        voters = [p["id"] for p in d["players"] if p["alive"] and not p["shown"]]
    _check(len(set(pool)) == len(pool) and set(pool + voters) <= set(live))
    if d["again"]:
        _check(len(candidates) > 1 and set(candidates) <= set(pool))
        if not election:
            voters = [i for i in voters if i not in candidates]
        _check(d["revote"] == [kind, candidates, voters])
    else:
        _check(candidates == pool)
    _check([i for i, _ in votes] == voters[:len(votes)])
    _check(all(not k or k in candidates for _, k in votes))
    if len(votes) < len(voters):
        return _actions(kind, voters[len(votes):]) + [["tally", 0]]
    counts = Counter()
    for i, k in votes:
        if k:
            counts[k] += 1.5 if i == d["chief"] else 1
    leaders = top(counts)
    _check(len(leaders) > 1 and not d["again"])
    if not election:
        voters = [i for i in voters if i not in leaders]
    _check(d["revote"] == [kind, leaders, voters])
    return _pending_speeches(d, "duel", leaders) + [["revote", 0]]


def _campaign(d, live):
    """Rebuild the pending election actions from judge records, not the queue head."""
    signed, candidates, spoken, choices = [], [], [], []
    order = None
    for row in d["log"]:
        if row["author"]:
            if order is not None:
                _check(not choices and row["ch"] == "public")
                spoken.append(row["author"])
            continue
        text = row["text"]
        if text.startswith("上警名单及发言顺序："):
            _check(order is None and signed == live and row["ch"] == "public")
            order = list(map(int, re.findall(r"(\d+)号", text)))
            _check(len(order) > 1 and sorted(order) == candidates)
        elif text.startswith("最终候选人："):
            _check(choices == order and row["ch"] == "public")
            _check(list(map(int, re.findall(r"(\d+)号", text))) == d["runners"])
            break
        elif row["ch"] == "audit":
            choice = re.fullmatch(r"(\d+) 号 · (上警|不上警|继续竞选|退水)", text)
            if not choice:
                continue
            seat, action = int(choice[1]), choice[2]
            if order is None:
                _check(action in ("上警", "不上警"))
                signed.append(seat)
                if action == "上警":
                    candidates.append(seat)
            else:
                _check(action in ("继续竞选", "退水") and spoken == order)
                choices.append(seat)
                if action == "退水":
                    candidates.remove(seat)
    if order is None:
        _check(signed == live[:len(signed)] and candidates == d["runners"])
        return _actions("run", live[len(signed):]) + [["campaign", 0]]
    _check(order[:len(spoken)] == spoken and order[:len(choices)] == choices)
    _check(d["electors"] == [i for i in live if i not in order])
    _check(d["runners"] == [i for i in order if i in candidates])
    return (_actions("campaign", order[len(spoken):]) +
            _actions("drop", order[len(choices):]) + [["election", 0]])


def _day(d, live, roles):
    op, actor = d["queue"][0]
    chief = d["chief"]
    if op in ("vote", "elect", "duel"):
        return _ballot(d, live)
    if op in ("run", "campaign", "drop"):
        _check(d["sheriff"] and d["day"] == 1 and not chief)
        return _campaign(d, live)
    if op in ("gun", "badge", "last"):
        dying = d["dying"]
        _check(len(set(dying)) == len(dying) and actor in dying)
        remaining = [i for i in dying if i in live]
        _check(remaining == dying[-len(remaining):] and (op == "last" or remaining == dying))
        if op == "gun":
            _check(roles[actor] == HUNTER and actor != d["toxin"])
            return [["gun", actor], ["transfer", 0]]
        queue = [["badge", chief]] if chief in dying else []
        if d["after"] == "tomorrow" or d["day"] == 1:
            queue += _actions("last", remaining)
        return queue + [["settle", 0]]
    if op == "direction":
        return [["direction", chief]]
    if op == "reveal":
        _check(roles[actor] == FOOL and not d["players"][actor - 1]["shown"])
        return [["reveal", actor]]
    _check(op == "talk")
    order = next(r["text"] for r in reversed(d["log"]) if not r["author"] and r["text"].startswith("发言顺序："))
    order = list(map(int, re.findall(r"(\d+)号", order)))
    _check(sorted(order) == live)
    return _pending_speeches(d, "talk", order) + [["exile", 0]]


def _awards(d):
    agents = [p["id"] for p in d["players"] if p["agent"]]
    ratings = d["ratings"]
    _check(d["period"] == "终局" and d["result"])
    _check([i for i, _, _ in ratings] == agents[:len(ratings)])
    _check(all(best in agents and worst in agents for _, best, worst in ratings))
    if d["status"] == "scoring":
        _check(d["report_end"] == len(d["log"]) - 1 and d["summary"] is None)
        _check(len(ratings) < len(agents))
        _check(d["queue"] == _actions("award", agents[len(ratings):]) + [["scores", 0]])
    else:
        _check(d["status"] == "ended" and not d["queue"] and len(ratings) == len(agents))
        if not agents:
            _check(d["summary"] is None)
            return
        scores = []
        for index, title in ((1, "MVP"), (2, "背锅位")):
            counts = Counter(row[index] for row in ratings)
            scores.append(dict(title=title, winners=top(counts),
                               counts={str(i): counts[i] for i in agents}))
        _check(d["summary"]["ratings"] == ratings and d["summary"]["scores"] == scores)


def _validate(d):
    roles = {p["id"]: p["role"] for p in d["players"]}
    if d.get("snapshot_version") == 2 or "view_offsets" in d:
        offsets = d["view_offsets"]
        _check(isinstance(offsets, list) and len(offsets) == len(roles) + 1)
        _check(all(type(n) is int and 0 < d["rev"] + n < 2**53 for n in offsets))
    dead, plans, brewed, inspected = _records(d, roles)
    if d["status"] != "playing":
        # The host may end play midway through any action, including last words.
        return _awards(d)
    _check(not d["result"] and not d["ratings"] and d["summary"] is None)
    live = [p["id"] for p in d["players"] if p["alive"]]
    op = d["queue"][0][0]
    if op == "last":
        dead.update(_speakers(d))
    _check(set(roles) - set(live) == dead)
    _check(not d["chief"] or d["sheriff"] and d["chief"] in live)
    _check(all(not i or i in live for _, i in d["queue"]))
    if d["period"] == "夜晚":
        _check(d["start_count"] == len(live))
        expected = _night(d, live, roles, plans, brewed, inspected)
    else:
        _check(d["period"] == "白天")
        expected = _day(d, live, roles)
    _check(d["queue"] == expected)


def validate_wolf(data):
    """Reject a damaged position without disclosing any part of the snapshot."""
    try:
        _validate(data)
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, StopIteration):
        raise ValueError("狼人杀存档无效") from None
