"""Seat real workspace members. Historical role keys belong to the archive reader."""
from collections import Counter

from board import valid_member
import character
from extensions import local
import member_context
import openai_model


_OFFICIAL = {"法官", "系统", "上帝", "港务局", "灯塔站"}
_LOBBY = {"empty", "mixed"}


def eligible(agent, profile):
    """A static check, with no connection file, adapter startup or model request."""
    if (not valid_member(agent, profile) or not profile.get("enabled", True)
            or agent in getattr(local, "non_table_members", ())):
        return False
    try:
        name = character.validate(character.fields(profile))["name"]
    except ValueError:
        return False
    if not name.isprintable():
        return False
    if profile.get("provider") == "openai":
        return openai_model.eligible(profile)
    if not local or not profile.get("provider"):
        return False
    try:
        return bool(local.table_eligible(agent, profile))
    except Exception:
        # A missing local adapter must not disclose its diagnostic or block roster repair.
        return False


def players(c, profiles):
    """Host lobby only. Do not return any model settings or character text."""
    available = {agent:p for agent,p in profiles.items() if eligible(agent, p)}
    return [dict(id=row["id"], name=row["name"], enabled=True, avatar=row.get("avatar", ""))
            for row in member_context.directory(c, available) if row["enabled"]]


def _host(name):
    if name == "":
        name = "我"
    if not isinstance(name, str) or not name.strip() or not name.isprintable() or len(name) > 16:
        raise ValueError("房主昵称需为 1 至 16 个可见字符")
    if name.strip() in _OFFICIAL:
        raise ValueError("这个昵称已保留，请换一个房主昵称")
    return dict(agent=None, name=name.strip())


def _distinguish(seats):
    # Only public seat numbers may disambiguate names. Never expose IDs or providers.
    names = Counter(p["name"] for p in seats)
    taken = set(names) | _OFFICIAL | {"房主", "我"}
    for number, seat in enumerate(seats, 1):
        name = seat["name"]
        if seat["agent"] is None:
            continue
        if names[name] > 1 or name in _OFFICIAL or name in ("房主", "我"):
            while name in taken:
                name = f"{number}号 · {name}"
            seat["name"] = name
            taken.add(name)


def seats_for(c, profiles, data, spec, online):
    choices = data.get("seats")
    if not isinstance(choices, list) or len(choices) not in spec.sizes:
        raise ValueError("请选择正确的席位数量")
    members = {p["id"]: p["name"] for p in players(c, profiles)}
    seats, used, peers = [], set(), set()
    missing = 0
    for choice in choices:
        if choice is None:
            if None in peers:
                raise ValueError("房主只能占一个席位")
            peers.add(None)
            seats.append(_host(data.get("host_name", "")))
        elif isinstance(choice, str) and choice.startswith("guest:"):
            key = choice[6:]
            if not key or online is None:
                raise ValueError("请先邀请在线朋友")
            if key in peers:
                raise ValueError("同一个朋友只能占一个席位")
            peers.add(key)
            guest = online.seat(key)
            seats.append(dict(agent=None, peer=key, name=guest["name"]))
        else:
            if isinstance(choice, dict) and set(choice) == {"agent"}:
                agent = choice["agent"]
            elif isinstance(choice, str) and choice not in _LOBBY and not choice.startswith("member:"):
                agent = choice
            else:
                raise ValueError("请明确选择工作台成员或邀请朋友，旧页面请刷新")
            if not isinstance(agent, str) or not agent:
                raise ValueError("请选择有效的工作台成员")
            if agent in used:
                raise ValueError("同一位工作台成员只能占一个席位")
            used.add(agent)
            if agent not in members:
                missing += 1
            else:
                seats.append(dict(agent=agent, name=members[agent]))
    if missing:
        raise ValueError(f"还缺 {missing} 位可用成员，请检查角色卡和模型连接、减少人数或邀请朋友")
    people = [p["name"] for p in seats if p["agent"] is None]
    if len(set(people)) != len(people):
        raise ValueError("真人昵称重复，请换一个昵称")
    _distinguish(seats)
    return seats
