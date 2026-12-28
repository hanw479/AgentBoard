"""Offline exercise of checkpoint recovery. No external calls or persistent data."""
import json
import tempfile
from pathlib import Path

from board import Board, first_agent
from runtime import run_turn


def scripted(*steps):
    calls = iter(steps)

    def decide(messages, tools):
        state = json.loads(messages[1]["content"])
        if state["recent"] and not state["recent"][-1]["ok"]:
            raise AssertionError(state["recent"][-1])
        name, args = next(calls)
        return {"name": name, "arguments": args}
    return decide


def demo(path):
    sample = Path(__file__).with_name("profiles.example.json")
    agent = first_agent(json.loads(sample.read_text(encoding="utf-8-sig")))
    board = Board(path, agent, sample)
    task = board.create("编写 CSV 中文回读测试")["task"]
    print("离线演示，不调用模型。")
    print(run_turn(board, "开始 CSV 任务", scripted(
        ("claim", {"task": task}),
        ("remember", {"key": "CSV 编码", "body": "使用 UTF-8 BOM。", "source": "演示约定"}),
        ("finish", {"answer": "任务已认领，已保存断点。", "progress": "已确认编码。",
                    "next_step": "准备中文样例。"}))))
    board = Board(path, agent, sample)
    snap = board.snapshot("继续 CSV 任务")
    print("成员", board.me, "任务", snap["active"]["id"])
    print("进度", snap["state"]["progress"], "下一步", snap["state"]["next_step"])
    print("召回笔记", snap["notes"][0]["body"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        demo(Path(temp) / "demo.db")
