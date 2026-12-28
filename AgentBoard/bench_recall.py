"""Synthetic, offline measurement of note ranking and complete private chat snapshots."""
from pathlib import Path
import statistics
import tempfile
from time import perf_counter
from unittest.mock import patch

from board import Board, encode, tokens


def scan(board, c, query, limit):
    q, matches = tokens(query), []
    for row in c.execute("""SELECT key,body,source,rev,updated FROM notes WHERE agent=?
                             AND body IS NOT NULL ORDER BY updated DESC,rowid DESC""", (board.me,)):
        score = 3 * len(q & tokens(row["key"])) + len(q & tokens(row["body"]))
        if query and query.casefold() in (row["key"] + " " + row["body"]).casefold():
            score += 5
        if score or not query:
            matches.append((score, dict(row)))
    matches.sort(key=lambda pair: -pair[0])
    return [r for _,r in matches[:limit]]


def measure(size, runs=7):
    with tempfile.TemporaryDirectory() as folder:
        db, cfg = Path(folder, "test.db"), Path(folder, "profiles.json")
        cfg.write_text(encode({"test":{"name":"test","task_tools":[]}}), "utf8")
        b = Board(db, "test", cfg)
        with b.db(True) as c:
            c.executemany("INSERT INTO notes VALUES('test',?,?,?,1, CURRENT_TIMESTAMP)",
                          ((f"读书笔记 {i}", ("图查询性能优化与缓存 " if i%21==0 else "记录窗外风向和当日的潮位 ")
                            +f"SQLite note {i} 备忘录", "synthetic") for i in range(size)))
            c.execute("INSERT INTO card_meta SELECT agent,key,'recall','agent' FROM notes")
        def sample():
            start = perf_counter()
            result = b.snapshot("图查询性能优化")
            return 1000 * (perf_counter()-start), result
        with patch.object(Board,"_recall",scan):
            old = [sample() for _ in range(runs)]
        cold, first = sample()
        new = [sample() for _ in range(runs)]
        assert all(v == first for _,v in old+new)
        a,b = [statistics.median(t for t,_ in samples) for samples in (old,new)]
        print(f"{size:>6} notes | scan {a:7.2f} ms | build {cold:7.2f} ms | warm {b:7.2f} ms | {a/b:.1f}x")


if __name__ == "__main__":
    for n in (100, 1_000, 10_000):
        measure(n)
