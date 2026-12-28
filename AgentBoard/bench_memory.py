"""AgentBoard 离线记忆评测。只用合成资料、临时 SQLite 和脚本化模型。"""
import argparse
import json
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from board import Board, encode
import growth
from server import Workspace
import trpg


def board_cases(ws, scores):
    def member(agent):
        return Board(ws.db, agent, ws.profiles)

    a, b = member("Alpha"), member("Beta")
    a.write_card("表达习惯", "私聊先说结论", "合成样本")
    a.remember("导出规范", "旧格式GBK", "规定一")
    a.remember("导出规范", "新格式UTF-8", "规定二", 1)
    restored = member(a.me)
    snap = restored.snapshot("导出规范")
    scores["identity_restart"] = (restored.identity == a.identity and a.me in restored.identity
                                  and "私聊先说结论" in encode(snap["role_card"])
                                  and "私聊先说结论" not in restored.system)
    scores["latest_revision"] = ([(n["body"], n["rev"]) for n in snap["notes"]] == [("新格式UTF-8", 2)]
                                 and "旧格式" not in encode(snap))
    scores["agent_isolation"] = not b.recall(key="导出规范") and "私聊先说结论" not in encode(b.snapshot(""))
    restored.forget("导出规范", 2)
    scores["forget"] = not restored.recall("导出规范") and not restored.snapshot("新格式")["notes"]
    evidence = [
        ("更新核对", "先检查签名", "上线更新时先检查什么？"),
        ("交付规范", "输出清单附带版本号", "交付的清单里需要版本号吗？"),
        ("流程备注", "关联工单后归档", "归档之前要关联哪张工单？"),
        ("签名校验", "比对公钥标记", "如何用公钥完成签名校验？"),
        ("交付备注", "保留交付回执", "交付后要保留哪份回执？"),
        ("格式调整", "使用 UTF-8", "这次格式调整是否使用 utf-8？"),
    ]
    for key, body, _ in evidence:
        a.remember(key, body, "合成手册")
    hits = 0
    for key, body, query in evidence:
        notes = restored.snapshot(query)["notes"]
        hits += any(n["key"] == key and n["body"] == body for n in notes[:3])
    scores["recall_at_3"] = (hits, len(evidence))
    scores["no_match"] = not restored.snapshot("天气预报")["notes"]

    task = a.create("校对三月份的报表")["task"]
    a.claim(task)
    a.checkpoint("初校完成", "核对总额", a.snapshot("")["state"]["rev"])
    resumed = member(a.me).snapshot("继续")
    scores["resume"] = resumed["active"]["id"] == task and resumed["state"]["next_step"] == "核对总额"
    a.resolve(task, "请复核末行", release=True)
    b.claim(task)
    scores["handoff"] = (b.snapshot("")["active"]["owner"] == b.me and not a.snapshot("")["active"]
                         and any("请复核末行" in p["body"] for p in b.thread(task)["posts"])
                         and "核对总额" not in encode(b.snapshot("")))
    # A strategy uses the existing card editor and follows the member across restarts.
    key = "复盘提要"
    strategy = "投票前先区分目击证据与转述。"
    ws.memory(dict(action="save", agent=a.me, key=key, body=strategy, scope="shared", source="离线确认"))
    again = member(a.me)
    with ws.conn() as c:
        group = encode(again.card_context(c, group=True))
        scores["card_strategy_reuse"] = (strategy in group and "私聊先说结论" not in group
                                         and strategy in encode(again.card_context(c)))
        scores["card_member_isolation"] = strategy not in encode(b.card_context(c, group=True))
    ws.memory(dict(action="delete", agent=a.me, key=key, rev=1))
    with ws.conn() as c:
        scores["card_strategy_forget"] = all(strategy not in encode(again.card_context(c, group=group))
                                             for group in (True, False))


def group_cases(ws, scores):
    agent = Board(ws.db, "Alpha", ws.profiles)
    with agent.db(True) as c:
        for i in range(27):
            growth.apply(agent, c, dict(id=1, card_note=f"群聊样本{i}"), 100+i)

    calls = []
    isolated = True

    def model(board):
        def decide(messages, tools):
            nonlocal isolated
            sent = encode(messages) + encode(tools)
            isolated &= "私聊先说结论" not in sent and (board.me == agent.me or "群聊样本" not in sent)
            calls.append((board.me, json.loads(messages[1]["content"])))
            return dict(name="speak", arguments=dict(text="继续讨论", done=False, card_note="",
                                                     card_field="memory", targets=[]))
        return decide

    with patch("discussion.model_for", model):
        # Keep the original ten three-round topics, then split three rounds
        # across independent topics so a topic-local counter cannot pass.
        for rounds in [3]*10 + [1, 2]:
            ws.room.change("auto", rounds=rounds)
            worker = ws.room.worker
            if worker:
                worker.join(10)
                if worker.is_alive():
                    raise RuntimeError("模拟群聊没有结束")
    batches = [p["review_notes"] for speaker, p in calls if speaker == agent.me and "review_notes" in p]
    seen = {n["body"] for batch in batches[:10] for n in batch}
    expected = {f"群聊样本{i}" for i in range(24)}
    scores["group_coverage"] = (len(expected & seen), len(expected))
    cadence = True
    for member in ("Alpha", "Beta"):
        inputs = [p for speaker, p in calls if speaker == member]
        cadence &= len(inputs) == 33 and all(("review_notes" in p) == (i % 3 == 0)
                                             for i, p in enumerate(inputs, 1))
    scores["group_cadence"] = cadence
    recent = {f"群聊样本{i}" for i in range(24, 27)}
    scores["group_budget"] = (len(calls) == 66
                              and all(len(p.get("review_notes", [])) <= 8 for _, p in calls)
                              and all(n["body"] in expected for batch in batches for n in batch)
                              and all({n["body"] for n in p["role_card"] if n["scope"] == "group_self"} == recent
                                      for speaker, p in calls if speaker == agent.me))
    scores["group_isolation"] = isolated


def campaign_cases(scores):
    # All seats and the GM share an adapter. Check each invocation separately.
    team = {"actor": dict(provider="openai", connection="local", model="fixture")}
    lengths = []
    six_seat_lengths = []
    isolated = bounded = True
    for count in range(1, 7):
        c = trpg.create(dict(mode="ai", gm="actor", seats=["actor"]*count, rounds=10,
                             title="灯港", story="custom", premise="守护灯塔。"), team)
        c["seed"] = 0
        goals = [f"隐藏目标[{s}]" for s in range(1, count+1)]
        last = {}
        hits = 0

        def reply(team, actor, system, payload, schema, cancel):
            nonlocal hits, isolated, bounded
            task, seat = payload["task"], payload["seat"]
            data = encode(payload)
            sent = system + data + encode(schema)
            allowed = [goals[seat-1]] if task in ("act", "judge") else []
            isolated &= ([g for g in goals if g in sent] == allowed
                         and ("隐藏真相" in sent) == (task in ("judge", "ending")))
            if task == "character":
                return dict(name=f"水手{seat}", job="水手", trait="细心", bond="灯港", skill="技艺")
            if task == "opening":
                return dict(scene="船只进港。", truth="隐藏真相",
                            **{f"goal_{i}": g for i, g in enumerate(goals, 1)})
            history = payload["history"]
            limit = 12 if task == "act" and count == 6 and payload["round"] > 1 else 10
            cutoff = len(c["history"]) - len(history)
            summaries = [e["text"][:64] for e in c["history"][:cutoff] if e["kind"] in ("opening", "outcome")]
            bounded &= (0 <= cutoff and len(history) <= limit and history == c["history"][cutoff:]
                        and payload.get("earlier", []) == summaries)
            if task == "act":
                isolated &= payload["goal"] == goals[seat-1] and payload["card"]["seat"] == seat
                if seat in last:
                    lengths.append(len(data))
                    if count == 6:
                        six_seat_lengths.append(len(data))
                    hits += all(data.count(text) == 1 for text in last[seat])
                tag = f"[{payload['round']}/{seat}]"
                last[seat] = ("约定归还钥匙" + tag, "潮"*64 + "船票暗记" + tag)
                return dict(text=last[seat][0])
            if task == "judge":
                return dict(skill="免检", difficulty="简单", reason="平静", achieves=False,
                            success=last[seat][1], failure="无事发生。")
            if task == "ending":
                return dict(scene="灯港迎来清晨。")
            raise AssertionError(task)

        with patch("trpg.trpg_model.invoke", reply):
            for _ in range(count + 2 + 2*count*c["rounds"]):
                trpg.advance(c, team, None)
        if trpg.stage(c)[0] != "ended":
            raise AssertionError("模拟战役没有完成结局")
        scores[f"campaign_{count}_seats"] = (hits, count*9)
    scores["seat_isolation"] = isolated
    scores["campaign_budget"] = bounded

    def stats(values):
        return dict(count=len(values), median=median(values), max=max(values))

    return dict(**stats(lengths), six_seats=stats(six_seat_lengths))


def snapshot_cost(board, sizes, samples):
    results = []
    board.remember("表格导出", "月报统一使用 UTF-8 BOM", "合成约定")
    previous = 1
    for size in sizes:
        with board.db(True) as c:
            for i in range(previous, size):
                board._put(c, f"值班事项 {i}", f"巡检分区 {i} 之前先核实工单来源，完成后再更新进度。",
                           "模拟", 1, "recall", "agent")
        previous = size
        times = []
        for i in range(samples+2):
            start = perf_counter_ns()
            snap = board.snapshot("表格导出时给财务的月报怎么处理")
            elapsed = (perf_counter_ns()-start)/1e6
            if not snap["notes"] or snap["notes"][0]["key"] != "表格导出":
                raise AssertionError("相关笔记未排在首位")
            if i == 0:
                first_ms = elapsed
            if i >= 2:
                times.append(elapsed)
        results.append(dict(notes=size, samples=samples, first_ms=round(first_ms, 3),
                            p50_ms=round(median(times), 3),
                            p95_ms=round(sorted(times)[ceil(.95*samples)-1], 3)))
    return results


def benchmark(sizes=(100, 1000, 10000), samples=21):
    scores = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        profiles = root/"profiles.json"
        profiles.write_text(encode({a: dict(name=a, task_tools=["create", "claim", "resolve"])
                                    for a in ("Alpha", "Beta")}), encoding="utf-8")
        ws = Workspace(root/"board.db", profiles)
        board_cases(ws, scores)
        group_cases(ws, scores)
        characters = campaign_cases(scores)
        latency = snapshot_cost(Board(root/"timing.db", "Alpha", profiles), sizes, samples)
    checks = {}
    for name, value in scores.items():
        hits, total = value if isinstance(value, tuple) else (int(value), 1)
        checks[name] = dict(hits=hits, total=total)
    return dict(version=2, passed=all(v["hits"] == v["total"] for v in checks.values()),
                checks=checks, campaign_input_chars=characters, snapshot_latency=latency)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="输出机器可读的评测结果")
    args = parser.parse_args()
    report = benchmark()
    if args.json:
        print(encode(report))
    else:
        for name, score in report["checks"].items():
            print(f"{name:24} {score['hits']}/{score['total']}")
        lengths = report["campaign_input_chars"]
        print(f"跑团续轮行动 {lengths['count']} 次，输入 JSON 中位数 {lengths['median']} 字符，"
              f"最大 {lengths['max']} 字符")
        six = lengths['six_seats']
        print(f"其中六人桌 {six['count']} 次，中位数 {six['median']} 字符，最大 {six['max']} 字符")
        for row in report["snapshot_latency"]:
            print(f"{row['notes']:5} 条笔记  首次 {row['first_ms']} ms  热测 P50 {row['p50_ms']} ms  "
                  f"P95 {row['p95_ms']} ms")
        print("离线证据检查通过" if report["passed"] else "离线证据检查未通过")
    raise SystemExit(0 if report["passed"] else 1)
