"""Run a bounded AgentBoard turn using a configured model, or verify it in isolation."""
import argparse
import csv
from pathlib import Path
import sqlite3
import sys
import tempfile

from board import Board, PROFILES, first_agent, read_profiles
from extensions import local
from openai_model import OpenAIModel
from runtime import run_turn

ROOT = Path(__file__).resolve().parent


def model_for(board):
    config = board.team[board.me]
    if config.get("enabled", True) is not True:
        raise ValueError("该成员已停用")
    if "model_ref" in config and not config.get("provider"):
        raise ValueError("该角色暂时不可用，请在角色设置中检查接入。")
    if config.get("provider") and (not isinstance(config.get("model"), str) or not config["model"].strip()):
        raise ValueError("请先明确指定模型 ID。")
    if config.get("provider") == "openai":
        return OpenAIModel.from_profile(config)
    if local and config.get("provider"):
        return local.create_model(board.me, config)
    raise ValueError(f"{board.me} 未配置可用的模型适配器")


def step_limit(board, steps):
    return board.team[board.me].get("steps", 8) if steps is None else steps


def run(board, request, steps):
    steps = step_limit(board, steps)
    model = model_for(board)
    print(f"{board.me} · {model.model}", flush=True)

    def decide(messages, tools):
        call = model(messages, tools)
        # Leave validation and retry accounting to run_turn, even for malformed JSON.
        name = call.get("name") if isinstance(call, dict) else None
        if not isinstance(name, str) or not any(t["name"] == name for t in tools):
            name = "无效调用"
        print(f"  {model.calls}/{steps}  {name}", flush=True)
        return call

    answer = run_turn(board, request, decide, max_steps=steps)
    print(answer, flush=True)
    return answer


def verify(agent, steps):
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="check-", dir=runs))
    db = folder / "board.db"
    print(f"验证目录 {folder}", flush=True)
    board = Board(db, agent)
    steps = step_limit(board, steps)
    if type(steps) is not int or not 4 <= steps <= 32:
        raise ValueError("CSV 验证首轮需创建、认领、记笔记和结束，至少需要 4 步，最多 32 步。")
    missing = {"create", "claim", "resolve"} - board.task_tools
    if missing:
        raise ValueError("CSV 验证缺少任务权限：" + "、".join(sorted(missing)))
    run(board, (
        "本轮准备 CSV 回读任务。请新建一个任务，目标是依据个人笔记「CSV 样例」生成 CSV，"
        "第一行表头为城市,备注，第二行是笔记中指定的两个字段。任务目标不要包含样例具体值。"
        "认领新任务，再用 remember 以 CSV 样例 为键，来源填本轮请求，保存两个字段的值"
        "（城市为杭州，备注为东区,一组，逗号是半角且属于备注）。"
        "最后用 finish 保存断点，下一步写依据笔记生成 CSV。暂不提交结果，断点中不重复样例值。"
    ), steps)

    # Only SQLite and the profile survive the boundary. No previous reply is forwarded.
    board = Board(db, agent)
    request = ("继续当前 CSV 任务，使用恢复的 CSV 样例笔记与任务目标。"
               "用 resolve 提交，result 只放两行标准 CSV 原文，含半角逗号的字段用双引号包住，"
               "不要代码块、说明或 BOM。成功后用 finish 结束。文件由宿主另行验证。")
    snap = board.snapshot(request)
    if not (snap["active"] and snap["state"].get("next_step") and
            any(n["key"] == "CSV 样例" for n in snap["notes"])):
        raise RuntimeError("任务、下一步或样例笔记未从数据库恢复。")
    task = snap["active"]["id"]
    print(f"重新载入 {agent}，已恢复任务 #{task}、断点和 CSV 样例笔记。", flush=True)
    run(board, request, steps)
    result = board.thread(task)["task"]
    if result["status"] != "done" or result["owner"] != agent:
        raise RuntimeError("验证未通过，原任务没有由当前成员完成。")
    output = folder / "sample.csv"
    output.write_text(result["result"], encoding="utf-8-sig", newline="")
    with output.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream, strict=True))
    if rows != [["城市", "备注"], ["杭州", "东区,一组"]]:
        raise RuntimeError("验证未通过，CSV 回读字段与原样例不一致。")
    print(f"验证通过，中文和字段内逗号均回读一致。文件 {output}", flush=True)
    return folder


def main():
    parser = argparse.ArgumentParser(description="AgentBoard 真实模型入口")
    parser.add_argument("request", nargs="?", help="本轮请求")
    parser.add_argument("--agent", help="成员 ID，默认选择档案中首位启用的成员")
    parser.add_argument("--db", type=Path, help="默认使用项目内的 project.db")
    parser.add_argument("--steps", type=int, help="单轮最多调用次数，1 至 32，默认读取成员设置")
    parser.add_argument("--verify", action="store_true", help="用新库验证两轮任务恢复与 CSV 回读")
    args = parser.parse_args()
    if args.verify and (args.request is not None or args.db is not None):
        parser.error("--verify 使用隔离数据，请勿同时传入请求或 --db")
    if not args.verify and not args.request:
        parser.error("请提供本轮请求，或使用 --verify")
    if args.steps is not None and not 1 <= args.steps <= 32:
        parser.error("--steps 必须在 1 到 32 之间")
    try:
        if args.agent is None:
            args.agent = first_agent(read_profiles(PROFILES))
        if args.verify:
            verify(args.agent, args.steps)
        else:
            run(Board(args.db or ROOT / "project.db", args.agent), args.request, args.steps)
    except (ValueError, RuntimeError, OSError, sqlite3.Error, csv.Error) as exc:
        print(f"停止运行。{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
