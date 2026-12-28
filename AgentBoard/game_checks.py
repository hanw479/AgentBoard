"""Validation of persisted game fields shared by the referee and the offline backup tool."""
from collections import Counter

import millions
import werewolf
from auction_checks import validate_auction
from wolf_checks import validate_wolf

RECOVERY = "原文已保留，此房间只读。可另开新局，或在本机试恢复此前的有效备份。"
INVALID = "房间存档字段缺失或无效。"


class ArchiveError(ValueError):
    """Only constant, non-sensitive messages may cross the host API boundary."""


def _require(ok, message=INVALID):
    if not ok:
        raise ArchiveError(message + RECOVERY)


def _fields(obj, **spec):
    _require(isinstance(obj, dict))
    for key, expected in spec.items():
        _require(key in obj and type(obj[key]) is expected)


def _seat(value, size, *, zero=False):
    _require(type(value) is int and (0 if zero else 1) <= value <= size)


def check_wolf(data):
    _fields(data, day=int, win=str, sheriff=bool, chief=int, save=bool, poison=bool,
            votes=list, ratings=list, checked=list, stale=int, knife=int, toxin=int,
            saved=bool, start_count=int)
    size = len(data["players"])
    _require(size in werewolf.DECKS and data["day"] > 0 and data["win"] in ("屠边", "屠城"))
    for player in data["players"]:
        _fields(player, role=str, shown=bool)
    _require(Counter(p["role"] for p in data["players"]) == Counter(werewolf.DECKS[size]))
    for key in ("chief", "knife", "toxin"):
        _seat(data[key], size, zero=True)
    for key in ("checked", "candidates", "runners", "electors", "dying"):
        for n in data.get(key, []):
            _seat(n, size)
    for voter, target in data["votes"]:
        _seat(voter, size)
        _seat(target, size, zero=True)
    for voter, best, worst in data["ratings"]:
        for n in (voter, best, worst):
            _seat(n, size)
    pending = {op for op, seat in data["queue"]}
    if "run" in pending:
        _fields(data, runners=list)
    if "election" in pending:
        _fields(data, runners=list, electors=list)
    if pending & {"vote", "elect", "duel", "revote"}:
        _fields(data, kind=str, candidates=list, again=bool)
        _require(data["kind"] in ("vote", "elect"))
        if data["kind"] == "elect":
            _fields(data, electors=list)
    if "revote" in pending:
        kind, candidates, voters = data["revote"]
        _require(kind == data["kind"] and isinstance(candidates, list) and isinstance(voters, list))
        for n in candidates + voters:
            _seat(n, size)
    if pending & {"transfer", "settle"}:
        _fields(data, dying=list, after=str)
        _require(data["after"] in ("speeches", "tomorrow"))
    for index, (op, seat) in enumerate(data["queue"]):
        _seat(seat, size, zero=index > 0)
        if seat:
            _require(op in werewolf.TITLES)
        else:
            _require(isinstance(op, str) and hasattr(werewolf.Table, "step_" + op))
        _require((op in ("award", "scores")) == (data["status"] == "scoring"))
    validate_wolf(data)


def check_millions(data):
    millions.validate_preferences(data)
    _fields(data, round=int, rounds=int, deck=list, counts=dict, leader=int, roles=dict,
            no_repeat=bool, ledger=list, rated=int, report_end=int)
    size = len(data["players"])
    _require(3 <= size <= 8 and 1 <= data["round"] <= data["rounds"] == len(data["deck"]) == 6)
    _seat(data["leader"], size)
    _require(set(data["roles"]) == set(list(millions.ROLES)[:3 + (size >= 5) + (size >= 7)]))
    for card in data["deck"]:
        _fields(card, name=str, pool=int, bonus=str)
        _require(card["bonus"] in data["roles"] and
                 (card["name"], card["pool"], card["bonus"]) in millions.CONTRACTS)
    _require(len({card["name"] for card in data["deck"]}) == data["rounds"])
    for p in data["players"]:
        _fields(p, cash=int, role=str, previous=str, opening=int, escrow=int, withdrawn=bool,
                submitted=bool, bought=bool)
        if data.get("snapshot_version") == 2:
            _require("instance" not in p)
        else:
            _fields(p, instance=str)
        _require(min(p["cash"], p["opening"], p["escrow"]) >= 0)
        if p["submitted"]:
            _fields(p, bid=int)
            _require(0 <= p["bid"] <= 3 and p["role"] in data["roles"])
        else:
            _require(p["bid"] is None and not p["role"])
    # The engine uses ledger length to decide whether to reveal bids.
    settled = len(data["ledger"]) == data["round"]
    if settled:
        _require(data["status"] != "playing" and data["round"] == data["rounds"])
        _fields(data["summary"], winners=list, ranking=list)
    else:
        _require(len(data["ledger"]) == data["round"] - 1 and data["status"] != "scoring")
    for n, entry in enumerate(data["ledger"], 1):
        _fields(entry, round=int, contract=dict, share=int, rows=list)
        _require(entry["round"] == n and len(entry["rows"]) == size)
        for i, row in enumerate(entry["rows"], 1):
            _fields(row, id=int, cash=int, delta=int, outcome=str, role=str)
            _require(row["id"] == i)
    for op, seat in data["queue"]:
        _seat(seat, size)
        _require(op in millions.TITLES and (op == "review") == (data["status"] == "scoring"))
    if data["queue"] and data["queue"][0][0] == "respond":
        offer = data["offer"]
        _fields(offer, amount=int, to=int)
        _seat(offer["from"], size)
        _require(offer["to"] == data["queue"][0][1] and 1 <= offer["amount"] <= 3)
    else:
        _require(data["offer"] is None)
    validate_auction(data)
