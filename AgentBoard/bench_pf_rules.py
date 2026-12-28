"""Offline, hand-labelled retrieval measurements. Does not call a model or open a campaign."""
import argparse
from collections import Counter
from contextlib import closing
import json
from math import ceil
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from pf_rules import RuleResolver, VERSION, _DATA, _builtin, _encode, _populate, _reader, _sha


def cases(extended):
    rows = json.loads((_DATA / "queries.json").read_text(encoding="utf-8"))
    return [q for q in rows if extended or not q.get("extended")]


def _run(resolver, case, k):
    name, filters = case["query"], case.get("filters", {})
    if case.get("op") == "links":
        root = resolver.resolve(name, **filters)
        return resolver.dependencies(root["stable_id"], limit=k), "dependencies"
    rows = resolver.search(name, limit=k, **filters)
    return rows, resolver.diagnostics["mode"]


def _percentile(samples, percent):
    return sorted(samples)[ceil(len(samples) * percent / 100) - 1]


def measure(path=None, *, repeats=20, k=5, budget=2048):
    if not (1 <= repeats <= 1000 and 1 <= k <= 64 and budget > 0):
        raise ValueError("评测轮数、召回条数或预算无效")
    queries = cases(path is not None)
    counts, modes, misses, tokens, elapsed = Counter(), Counter(), [], [], []
    with RuleResolver(path) as current, RuleResolver(path, remaster=False) as legacy:
        tasks = [(legacy if q.get("legacy") else current, q) for q in queries]
        # A warm-up pass scores each label once. No JSON serialization in the timed loop.
        for i, (resolver, q) in enumerate(tasks, start=1):
            records, mode = _run(resolver, q, k)
            modes[mode] += 1
            expected = set(q["expected"])
            got = {r["stable_id"] for r in records}
            hits = expected & got
            counts["relevant"] += len(expected)
            counts["retrieved"] += len(hits)
            if not expected:
                counts["negatives"] += 1
                counts["correct_negatives"] += int(not got)
            elif "op" not in q:
                counts["exact_queries"] += 1
                counts["exact_sets"] += int(got == expected and mode == "exact")
            if "requirements" in q:
                counts["prereq_queries"] += 1
                counts["prereq_matches"] += int(any(
                    r["stable_id"] in expected and r["prerequisites"] == q["requirements"]
                    for r in records))
            if hits != expected or ("op" not in q and got != expected):
                misses.append(dict(case=i, query=q["query"], missing=sorted(expected - got),
                                   unexpected=sorted(got - expected) if "op" not in q else []))
            size = (len(_encode(records).encode("utf-8")) + 2) // 3 if records else 0
            tokens.append(size)
            counts["over_budget"] += int(size > budget)

        for _ in range(repeats):
            for resolver, q in tasks:
                start = perf_counter_ns()
                _run(resolver, q, k)
                elapsed.append((perf_counter_ns() - start) / 1_000_000)
        return dict(version=VERSION, rows=current.count + legacy.count, remaster=current.count,
                    legacy=legacy.count, remaster_fingerprint=current.fingerprint,
                    legacy_fingerprint=legacy.fingerprint, queries=len(queries), k=k, samples=len(elapsed),
                    recall=round(counts["retrieved"] / counts["relevant"], 5),
                    exact_accuracy=round(counts["exact_sets"] / counts["exact_queries"], 5),
                    no_match_accuracy=round(counts["correct_negatives"] / counts["negatives"], 5),
                    counts=dict(counts), modes=dict(modes), misses=misses, model_calls=0,
                    local_ms={f"p{n}": round(_percentile(elapsed, n), 4) for n in (50, 95)},
                    evidence_budget=budget, estimated_tokens={
                        "p50": _percentile(tokens, 50), "p95": _percentile(tokens, 95), "max": max(tokens)})


def _subset(source, size, dest):
    # Keep positives and the required core, then sample real distractors by a stable hash.
    # This temporary benchmark index never copies the private original documents.
    mandatory = {r["stable_id"] for r in _builtin()}
    mandatory.update(sid for q in cases(True) for sid in q["expected"])
    with closing(_reader(source)) as src, closing(sqlite3.connect(dest)) as dst:
        rows = src.execute("SELECT stable_id,body FROM rules").fetchall()
        if not mandatory.issubset({sid for sid, _ in rows}) or not len(mandatory) <= size <= len(rows):
            raise ValueError("评测索引缺少必要样本或规模不合适")
        rows.sort(key=lambda row: (row[0] not in mandatory, _sha(row[0].encode())))
        _populate(dst, ((json.loads(body), None) for _, body in rows[:size]))


def main():
    parser = argparse.ArgumentParser(description="本机离线 PF2e 规则精确与推荐检索评测")
    parser.add_argument("--database", type=Path, help="已导入的本地完整规则库，默认使用内置清单")
    parser.add_argument("--sizes", nargs="+", type=int, help="额外测量指定大小的真实数据子集")
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--budget", type=int, default=2048)
    args = parser.parse_args()
    if args.sizes and not args.database:
        parser.error("--sizes 需要 --database")
    options = dict(repeats=args.repeats, k=args.k, budget=args.budget)
    full = measure(args.database, **options)
    for n in dict.fromkeys(args.sizes or []):
        if n != full["rows"]:
            with TemporaryDirectory() as temp:
                path = Path(temp) / "bench.sqlite3"
                _subset(args.database.resolve(), n, path)
                print(json.dumps(measure(path, **options), ensure_ascii=False, indent=2))
    print(json.dumps(full, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
