"""竞标复盘并发的离线实验。只处理合成样本，不接入线上法官、数据库或实际模型。"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from time import perf_counter
from types import SimpleNamespace

from bench_millions import fixture, move, review
from board import encode
from game_rules import play_tool
from model_protocol import matches


def _freeze(table):
    # Advance a copy with blank reviews. Never reuse one seat's summary for another.
    frozen = deepcopy(table)
    jobs = []
    while frozen.queue:
        op, seat = frozen.queue[0]
        if op != "review" or frozen.status != "scoring" or frozen.paused:
            raise ValueError("只适用于未暂停的竞标复盘")
        jobs.append((frozen.rev, seat, encode(review(frozen))))
        frozen.act(seat, "review")
    return jobs


def run_batch(active, generate, *, workers):
    """Only the experiment coordinator advances the real fixture, in original seat order."""
    room, table = active.room, active.table
    jobs = deque(_freeze(table))
    pending = deque()
    committed = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while jobs or pending:
            while jobs and len(pending) < workers:
                rev, seat, raw = jobs.popleft()
                pending.append((rev, seat, pool.submit(generate, raw)))
            rev, seat, future = pending.popleft()
            answer = future.result()
            if (active.room != room or active.table is not table or table.rev != rev
                    or table.paused or table.status != "scoring" or table.queue[:1] != [["review", seat]]):
                for _, _, task in pending:
                    task.cancel()
                break
            request = review(table)
            tool = play_tool(request["action"], request["settlements"])
            if not matches(answer, tool["parameters"]):
                raise ValueError("无效的实验复盘")
            # Optional suggestions belong to the private host, never to a table or the benchmark.
            table.act(seat, answer["choice"])
            committed.append(seat)
    return committed


if __name__ == "__main__":
    original = fixture()
    while original.status == "playing":
        op, seat = original.queue[0]
        original.act(seat, move(op, seat), text="谈" * 100 if original.request()["speech"] else "")

    def generate(raw):
        Event().wait(0.025)  # Fixed mock adapter latency, no external calls.
        return dict(choice="review", round=1, suggestion="先评估多人同时落选的风险。")

    for workers in (1, 2):
        active = SimpleNamespace(room=1, table=deepcopy(original))
        start = perf_counter()
        done = run_batch(active, generate, workers=workers)
        elapsed = (perf_counter() - start) * 1000
        if (done != list(range(1, 9)) or active.table.ledger != original.ledger
                or active.table.status != "ended" or active.table.summary != original.summary):
            raise AssertionError("复盘顺序、账本或最终排名出现偏差")
        print(f"并发 {workers}，8 席复盘 {elapsed:.1f} ms，提交顺序 {done}，排名与账本一致")
    print("离线实验每席模拟等待 25 ms。未接入实际调度，不代表真实模型提速。")
