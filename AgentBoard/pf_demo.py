"""A temporary, loopback-only PF2e demonstration. Never load a live workspace or provider."""
import argparse
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import pf_campaign
import pf_world
from trpg_service import Campaigns

API = "/api/campaign"


def configure(rules=None, library=None):
    for key, path in (("AGENTBOARD_PF_RULES", rules), ("AGENTBOARD_PF_LIBRARY", library)):
        if path is not None:
            chosen = Path(path)
            if chosen.is_symlink() or not chosen.is_file():
                raise ValueError("请选择可用的本机离线索引")
            os.environ[key] = str(chosen.resolve())
    opts = dict(extended_rules=bool(os.environ.get("AGENTBOARD_PF_RULES")),
                extended_world=bool(os.environ.get("AGENTBOARD_PF_LIBRARY")))
    return dict(opts, pin=pf_world.lock(**opts))


@contextmanager
def offline_host(port=0):
    """Isolate the browser demo in a new directory with zero configured model profiles."""
    from server import CampaignHost, Handler
    if port == 8765 or not 0 <= port < 65536:
        raise ValueError("请使用独立端口，或指定 0 自动分配")
    with TemporaryDirectory(prefix="pf-demo-") as folder:
        root = Path(folder)
        profiles = root / "offline.json"
        profiles.write_text("{}", encoding="utf-8")
        host = CampaignHost(root / "demo.db", profiles)
        with ThreadingHTTPServer(("127.0.0.1", port), Handler) as http:
            http.workspace = host
            try:
                yield http, f"http://127.0.0.1:{http.server_port}/trpg"
            finally:
                host.campaigns[API].shutdown()


def _wait(service, key):
    until = monotonic() + 60
    while monotonic() < until:
        state = service.state(key)
        if state["error"]:
            raise RuntimeError(state["error"])
        if not state["job"] and not state["external"]:
            return state
        sleep(.01)
    raise TimeoutError("临时演武未能在一分钟内结束")


def run(options, seed=20261226):
    """Only the isolated command-line fixture has seeded dice. The running server never does."""
    with TemporaryDirectory(prefix="pf-run-") as folder, \
            patch.object(pf_campaign, "secrets", SimpleNamespace(randbelow=random.Random(seed).randrange)):
        db = Path(folder) / "isolated.db"
        service = Campaigns(db, dict)
        service.demo_delay = 0
        try:
            setup = dict(title="港湾试炼", mode="demo", ruleset_id="pf2e", story="harbor", action="create",
                         seats=["demo", "demo"], builds=["scholar", "sentinel"], gm="demo", **options)
            key = service.change(setup)["id"]
            service.change(dict(action="prepare", id=key, rev=1))
            start = _wait(service, key)
            service.change(dict(action="step", id=key, rev=start["rev"]))
            first = _wait(service, key)
            service.change(dict(action="mark", id=key, rev=first["rev"], label="第一次裁定"))
            service.shutdown()
            service = Campaigns(db, dict)
            service.demo_delay = 0
            if service.state(key)["game"] != first["game"]:
                raise RuntimeError("重启后的战役与已保存状态不同")
            try:
                service.change(dict(action="step", id=key, rev=start["rev"]))
            except ValueError as exc:
                if "进度已改变" not in str(exc):
                    raise
            else:
                raise RuntimeError("旧进度不应被接受")
            branch = service.change(dict(action="fork", id=key, rev=first["rev"], checkpoint=1))["id"]
            if service.state(branch)["game"]["history"] != first["game"]["history"]:
                raise RuntimeError("分支未复用已保存的裁定")
            service.change(dict(action="run", id=branch, rev=1))
            final = _wait(service, branch)
            if final["game"]["task"] != "ended" or service.state(key)["game"] != first["game"]:
                raise RuntimeError("战役未结束或原档被分支改变")
            game = final["game"]
            results = service.change(dict(action="lookup_rule", id=key, query="Detect Magic"))["results"]
            return dict(seed=seed, pin=game["pf"]["pin"], model_calls=final["usage"]["calls"],
                        first_lore=[r["book"] for r in start["game"]["worldbook"]],
                        same_name=sorted({item["kind"] for item in results if item["name"] == "Detect Magic"}),
                        stale_rejected=True, restarted=True, original_unchanged=True,
                        events=[row["event"] for row in game["history"] if "event" in row],
                        rounds=game["round"], won=game["won"], status=game["pf"]["scene"]["status"],
                        public_hp={k: v["hp"] for k, v in game["pf"]["combat"]["actors"].items()})
        finally:
            service.shutdown()


def main():
    parser = argparse.ArgumentParser(description="临时离线演武，关闭后删除本次临时存档，不接入真实模型或工作台")
    parser.add_argument("--serve", action="store_true", help="启动临时回环页面，Ctrl+C 关闭")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PWG_PORT") or 0))
    parser.add_argument("--seed", type=int, default=20261226, help="仅命令行回放使用固定种子")
    parser.add_argument("--rules", help="只读规则 SQLite 索引")
    parser.add_argument("--library", help="只读世界书 SQLite 索引")
    parser.add_argument("--json", action="store_true", help="输出含规则编号和骰点的公开 JSON")
    args = parser.parse_args()
    options = configure(args.rules, args.library)
    if args.serve:
        with offline_host(args.port) as (http, url):
            print(f"本机临时演武 {url}  请选择 PF2e 重制版。Ctrl+C 关闭后清除本轮临时存档。", flush=True)
            try:
                http.serve_forever(.1)
            except KeyboardInterrupt:
                pass
        return
    report = run(options, args.seed)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print("PF2e 港湾试炼 ·", report["pin"]["ruleset_version"], "· 种子", report["seed"])
    print("规则库", report["pin"]["dataset_fingerprint"])
    print("世界书", report["pin"]["worldbook_hash"])
    print("开场命中", "、".join(report["first_lore"]))
    print("Detect Magic", " / ".join(report["same_name"]))
    for item in report["events"]:
        dice = " ".join(f'd{x["sides"]}={x["value"]}' for x in item["rolls"])
        print(f'{item["sequence"]:02} · 第 {item["round"]} 轮 · {item["cost"]} 动作 · {item["text"]} {dice}')
    print(report["status"], "· 终局 HP", report["public_hp"], "· 模型调用", report["model_calls"])
    print("已核对重启、拒绝旧进度、存档点分支和原档不变。")


if __name__ == "__main__":
    main()
