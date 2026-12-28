"""Hand-labelled retrieval checks with scalable, deterministic distractors. No model calls."""
import argparse
import json
from math import ceil
from statistics import mean, median
from time import perf_counter

from lore_context import LoreContextBuilder

# Explicit labels, not generated from the index. The setting is synthetic.
_LABELS = [
    (["问路去水巷"], ("quay",)),
    (["A trip to Willow Quay"], ("quay",)),
    (["航向ＷＩＬＬＯＷ   ＱＵＡＹ码头"], ("quay",)),
    (["哪座塔能看见东岸的铜桥？"], ("bridge", "watch")),
    (["copper bridge"], ("bridge", "watch")),
    (["划船去北岸"], ("bank",)),
    (["去找采药人", "问问船长"], ("skipper", "herbalist")),
    (["灯塔", "船长说起东边的矿场"], ("beacon", "skipper")),
    (["钟楼没有鸣响"], ("clock", "wind", "gear")),
    (["How do I ring the bell?"], ("ring",)),
    (["spring water"], ()),
    (["I overheard the bellringer"], ()),
    (["海鸟", "市集上有人悬赏吗？"], ("bounty",)),
    (["只有海鸟"], ()),
    (["小摊里有鱼汤吗"], ("soup",)),
    (["鱼汤卖完了"], ()),
    (["为什么这里有蓝钥匙"], ()),  # a constant and two hidden partitions have no bearing on Recall
    (["月光下无人作答"], ()),
    (["登记栈桥07103号"], ("post-7103",)),
    (["Past landing 00391"], ("post-391",)),
    (["landing 003913"], ()),
    (["海湾账簿"], ("ledger-a", "ledger-b")),
]


def _rows(size):
    def row(identifier, *terms, **kwargs):
        return dict(id=identifier, keywords=list(terms), text=f"示例 {identifier}，可见背景。", **kwargs)

    fixed = [
        row("core", constant=True),
        row("quay", "柳叶港", aliases=["水巷", "Willow Quay"]),
        row("bridge", "铜桥", "Copper Bridge", priority=50),
        row("watch", "铜桥", "Copper Bridge"),
        row("bank", "北岸"),
        row("skipper", "船长"),
        row("herbalist", "采药人"),
        row("beacon", "灯塔", priority=10),
        row("clock", "钟楼", links=["wind"]),
        row("wind", links=["gear"]),
        row("gear", links=["clock"]),
        row("ring", "ring"),
        row("bounty", "海鸟", secondary=["市集", "悬赏"], logic="and_all"),
        row("soup", "鱼汤", secondary=["卖完", "闭店"], logic="not_any"),
        row("gm", "蓝钥匙", scope="gm"),
        row("agent", "蓝钥匙", scope="character", actor="p2"),
        row("ledger-a", "账簿", priority=2),
        row("ledger-b", "账簿", priority=1),
    ]
    if size < 7200:
        raise ValueError("评测语料至少需要 7200 条")
    yield from fixed
    for n in range(size - len(fixed)):
        yield row(f"post-{n}", f"栈桥{n:05}", f"landing {n:05}", "航线名册")


def _percentile(values, quantile):
    return sorted(values)[ceil(quantile * len(values)) - 1]


def measure(size, repeats=20):
    rows = list(_rows(size))
    start = perf_counter()
    search = LoreContextBuilder(rows, max_depth=2)
    compile_ms = (perf_counter() - start) * 1000

    def run(events):
        return search.build(events, max_hits=9, context_tokens=4096, reserve=1024,
                            character={"hp": 14}, rules=[{"action": "check", "cost": 1}])

    recall, exact, negative, usage = [], [], [], []
    for index, (events, expected) in enumerate(_LABELS):
        result = run(events)
        actual = [h["id"] for h in result["hits"]]
        if not actual or actual.pop(0) != "core":
            raise AssertionError("missing core background")
        usage.append(result["diagnostics"]["tokens"]["used"])
        if expected:
            recall.append(len(set(actual) & set(expected)) / len(expected))
        else:
            negative.append(int(not actual))
        exact.append(int(tuple(actual) == expected))
        if not exact[-1]:
            raise AssertionError(f"label {index}: {actual} != {expected}")

    samples = []
    for _ in range(repeats):
        for events, _ in _LABELS:
            start = perf_counter()
            run(events)
            samples.append((perf_counter() - start) * 1000)
    # Keep this high-frequency key separate so it cannot disappear below the p95 cutoff.
    common = []
    for _ in range(repeats):
        start = perf_counter()
        run(["航线名册"])
        common.append((perf_counter() - start) * 1000)
    return dict(entries=size, labels=len(_LABELS), positive=len(recall), negative=len(negative),
                recall_at_8=mean(recall), exact_order=mean(exact), no_match=mean(negative),
                samples=len(samples), index_ms=round(compile_ms, 2), p50_ms=round(median(samples), 4),
                p95_ms=round(_percentile(samples, .95), 4),
                common_key_p95_ms=round(_percentile(common, .95), 4),
                used_byte_estimate_mean=round(mean(usage), 1), used_byte_estimate_max=max(usage),
                context=4096, reserve=1024, model_calls=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 1000:
        parser.error("repeats must be between 1 and 1000")
    for count in (10_000, 20_000):
        print(json.dumps(measure(count, args.repeats)))
