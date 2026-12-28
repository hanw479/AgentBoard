"""同一张八席桌的离线对照。只用合成输入、固定策略和真实法官，不调用模型。"""
from collections import Counter
import json
from math import ceil
import random
import re
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from board import encode
from game_service import model_input, model_prompt
import game_review
from millions import Table


def fixture():
    players = [dict(name=f"玩家{i}", agent=f"member-{i}") for i in range(1, 9)]
    with patch("millions.RNG", random.Random(31)):
        return Table(players)


def move(op, seat):
    # Everyone offers a buyout. Reject every offer to run all phases in full.
    return {"seal": "领航:0", "negotiate": f"offer:{seat % 8 + 1}:1",
            "respond": "reject", "final": "stay", "review": "review"}[op]


def review(table):
    profiles = {p["agent"]: {} for p in table.players}
    current = table.player(table.queue[0][1])["agent"]
    return game_review.prompt(table, game_review.options(table, profiles, current))


def _before(table):
    payload = table.prompt()
    payload["history"] = [{k: v for k, v in row.items() if k not in ("ts", "channel")}
                          for row in payload["history"]]
    return payload


def _public(view):
    numbers = dict(round=view["round"], leader=view["leader"], pool=view["contract"]["pool"])
    numbers.update({f"cash-{p['id']}": p["cash"] for p in view["players"]})
    numbers.update(view["counts"])
    numbers.update(view["offer"] or {})
    if view["summary"]:
        numbers.update({f"rank-{i}": p["id"] for i, p in enumerate(view["summary"]["ranking"])})
    return numbers


def _expected(table):
    # Recover amounts from the referee's structured ledger independently of the prose.
    if table.status == "scoring":
        values = {}
        for r in table.ledger:
            hired = sum(row["outcome"] == "获聘" for row in r["rows"])
            fields = [r["round"], r["contract"]["pool"]]
            if hired:
                fields.extend((hired, r["share"]))
            values.update({(r["round"], i): value for i, value in enumerate(fields)})
        return values
    expected = _public(table.view())
    for record in table.ledger:
        rows = record["rows"]
        hired = sum(r["outcome"] == "获聘" for r in rows)
        share = record["share"]
        values = [record["round"], hired, share, record["contract"]["pool"] - share * hired]
        for row in rows:
            values.append(row["id"])
            if row["bid"] is not None:
                values.append(row["bid"])
            values.extend([row["delta"], row["cash"]])
        expected.update({(record["round"], i): value for i, value in enumerate(values)})
    return expected


def _cited(sent):
    if "settlements" in sent:
        return {(row["round"], i): int(n) for row in sent["settlements"]
                for i, n in enumerate(re.findall(r"[+-]?\d+", row["body"]))}
    values = _public(sent)
    for line in sent["history"]:
        if line["author"] == 0 and line["period"] == "亮牌结算":
            fields = re.findall(r"[+-]?\d+", line["text"])
            values.update({(line["day"], i): int(value) for i, value in enumerate(fields)})
    return values


def compare():
    table = fixture()
    counts = Counter()
    report = dict(counts=counts, raw_chars=0)
    timings = {"before": [], "after": []}
    for name in timings:
        report[name] = dict(legal=0, correct=0, numbers=0, chars=0)
    while table.queue:
        op, seat = table.queue[0]
        original = encode(review(table) if op == "review" else table.prompt())
        logs = encode(table.log)
        report["raw_chars"] += len(original)
        counts[op] += 1
        expected = _expected(table)
        # Alternate measurement order. Measure local preparation and serialization only.
        for name in (timings if table.rev % 2 else reversed(timings)):
            start = perf_counter_ns()
            if op == "review":
                # Both strategies are constrained to the same verified public facts.
                body = encode(review(table))
            else:
                body = encode(_before(table) if name == "before" else model_input(model_prompt(table)))
            timings[name].append((perf_counter_ns() - start) / 1000)
            sent = json.loads(body)
            if sent["seat"] != seat or any(r["to"] not in (0, seat) for r in sent.get("history", [])):
                raise AssertionError("席位或私信可见性出现异常")
            stats = report[name]
            stats["chars"] += len(body)
            action = sent["action"]
            choice = move(action["op"], sent["seat"])
            stats["legal"] += int(action["id"] == seat and action["op"] == op
                                  and choice in action["options"] and choice in table.options())
            cited = _cited(sent)
            stats["numbers"] += len(expected.keys() | cited.keys())
            stats["correct"] += sum(cited.get(k) == value for k, value in expected.items())
        if original != encode(review(table) if op == "review" else table.prompt()) or logs != encode(table.log):
            raise AssertionError("对照测量改变了牌局或历史记录")
        table.act(seat, move(op, seat), text="谈" * 100 if table.request()["speech"] else "")
    if table.status != "ended" or len(table.ledger) != 6 or table.rated != 8 or sum(counts.values()) != 200:
        raise AssertionError("长局没有完整执行")
    for name, samples in timings.items():
        report[name].update(p50_us=median(samples), p95_us=sorted(samples)[ceil(.95 * len(samples)) - 1])
    return report


def benchmark():
    """Keep the original tuple interface for existing callers."""
    report = compare()
    return report["counts"], report["raw_chars"], report["after"]["chars"]


if __name__ == "__main__":
    report = compare()
    n = sum(report["counts"].values())
    print(f"决策 {n} 次", dict(report["counts"]))
    raw, before, after = report["raw_chars"], report["before"]["chars"], report["after"]["chars"]
    print(f"用户输入 JSON 原始 {raw:,} → 旧版 {before:,} → 新版 {after:,} 字符，"
          f"比旧版减少 {1-after/before:.2%}，比原始减少 {1-after/raw:.2%}")
    for version, label in (("before", "旧版"), ("after", "新版")):
        s = report[version]
        print(f"{label} 固定策略合法率 {s['legal']}/{n}，公开数字一致 {s['correct']}/{s['numbers']}，"
              f"本地准备及序列化中位数 {s['p50_us']:.1f} µs，P95 {s['p95_us']:.1f} µs")
        if s["legal"] != n or s["correct"] != s["numbers"]:
            raise AssertionError("合法行动或公开数字有误")
    print("输入不含系统提示、函数定义或输出。固定策略按原文摘录数字，不测真实模型的引用能力、响应延迟或费用。")
