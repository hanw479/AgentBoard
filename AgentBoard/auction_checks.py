"""Replay auction receipts on an isolated table before exposing any saved bids."""
import re

import millions


def _check(ok):
    if not ok:
        raise ValueError("竞标存档无效")


def _same(saved, expected):
    """JSON equality including types: True and 1.0 cannot stand in for a bid of 1."""
    _check(type(saved) is type(expected))
    if isinstance(expected, dict):
        _check(saved.keys() == expected.keys())
        for key, value in expected.items():
            _same(saved[key], value)
    elif isinstance(expected, list):
        _check(len(saved) == len(expected))
        for item, value in zip(saved, expected):
            _same(item, value)
    else:
        _check(saved == expected)


def _start(data):
    # Only the draw and seat types are inputs. No real names, notes, turn keys or RNG.
    players = [dict(id=i, agent=bool(p["agent"]), cash=6, role="", alive=True)
               for i, p in enumerate(data["players"], 1)]
    first = (data["leader"] - data["round"]) % len(players) + 1
    # A random draw can also start at seat 1. Leave the switch unknown on older saves.
    if "random_leader" in data:
        _check(type(data["random_leader"]) is bool)
        _check(data["random_leader"] or first == 1)
    t = millions.Table.load(dict(
        snapshot_version=data.get("snapshot_version", 1),
        players=players, minds={str(p["id"]): dict(reads=[]) for p in players},
        roles=data["roles"], deck=data["deck"], no_repeat=data["no_repeat"], leader=first,
        round=0, rounds=6, status="playing", paused=False, result="", summary=None,
        ledger=[], log=[], rated=0, report_end=0))
    t._start_round()
    return t


def _choice(t, text):
    """Decode only official actions. The generated receipt must then match in full."""
    op, i = t.queue[0]
    if op == "seal":
        match = re.fullmatch(r"你申报了([^，]+)，已托管 ([012]) 百万。", text)
        _check(match)
        return f"{match[1]}:{match[2]}"
    if op == "respond":
        return "accept" if "接受买退" in text else "reject"
    if text == f"{i} 号主动退席，收回报价。":
        return "withdraw"
    if op == "negotiate":
        match = re.fullmatch(r"[1-8] 号出价 ([1-3]) 百万，请 ([1-8]) 号退席。", text)
        return f"offer:{match[2]}:{match[1]}" if match else "stay"
    return "stay" if text == f"你选择留场，最终报价 {t.player(i)['bid']} 百万。" else "raise"


def _next(t, row, data):
    _check(t.status == "playing")
    op, i = t.queue[0]
    text = row["text"]
    if row["author"]:
        # A player can quote any system message, but cannot issue a receipt.
        _check(op in millions.SPEECH and row["author"] == i and not row["to"])
        t.say(text, author=i)
    elif row["to"] and not text.startswith(("你申报了", "你选择留场，最终报价")):
        # Older rooms can also contain plain private notes outside the bidding flow.
        _check(1 <= row["to"] <= len(t.players))
        t.say(text, to=row["to"])
    elif row["period"] == "终局":
        t.finish(data["result"])
    else:
        # Automatic and manual refusals have identical receipts. Replay each as a
        # separate response, independent of any later change to the seat's switch.
        t._apply(i, _choice(t, text))
        if t.status == "scoring":
            _check(0 <= data["rated"] <= len(t.queue))
            for _ in range(data["rated"]):
                t._apply(t.queue[0][1], "review")
            if t.queue and data["status"] == "ended":
                t.skip_review()


def _validate(data):
    t = _start(data)
    for index, row in enumerate(data["log"]):
        if index == len(t.log):
            _next(t, row, data)
        expected = t.log[index]
        # Timestamps are not reproducible. Older logs may omit the channel alias.
        _check(type(row.get("ts", "")) is str)
        _check(row.get("channel", row["ch"]) == row["ch"])
        _same({**row, "ts": expected["ts"], "channel": row["ch"]}, expected)
    _check(len(data["log"]) == len(t.log))
    for key in ("round", "rounds", "leader", "period", "queue", "offer", "counts",
                "status", "rated", "report_end", "summary", "result"):
        _same(data[key], getattr(t, key))
    for saved, player in zip(data["players"], t.players):
        for key in ("id", "alive", "opening", "cash", "escrow", "submitted", "role", "bid",
                    "previous", "withdrawn", "bought"):
            _same(saved[key], player[key])
    # Old rows lack the breakdown. Omit it on the replay copy only, so balances,
    # deltas and the redaction of withdrawn bids are still checked on every row.
    for saved, entry in zip(data["ledger"], t.ledger):
        for old, row in zip(saved["rows"], entry["rows"]):
            if data.get("snapshot_version") != 2 and "details" not in old:
                del row["details"]
    _same(data["ledger"], t.ledger)


def validate_auction(data):
    """Check cross-field invariants after game_checks has validated the schema."""
    try:
        _validate(data)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, ArithmeticError):
        raise ValueError("竞标存档无效") from None
