"""Local operator console. This allows role selection, so keep it away from models."""
import argparse
import inspect
import json
from pathlib import Path
from board import Board
from runtime import PUBLIC, NUMBERS

def main():
    parser = argparse.ArgumentParser(description="AgentBoard 本地调试工具")
    parser.add_argument("--db",type=Path,default=Path(__file__).with_name("project.db"))
    parser.add_argument("agent",help="已启用的成员 ID")
    parser.add_argument("action",choices=["snapshot",*PUBLIC])
    parser.add_argument("params",nargs="*",metavar="名称=值")
    options = parser.parse_args()
    try:
        board = Board(options.db, options.agent)
        params = {"request":""} if options.action=="snapshot" else {}
        for item in options.params:
            k,sep,v = item.partition("=")
            if not sep:
                parser.error("参数格式为 名称=值")
            if k in NUMBERS:
                v = int(v)
            if k=="release":
                if v.lower() not in ("true","false"):
                    parser.error("release 仅接受 true 或 false")
                v = v.lower()=="true"
            params[k] = v
        method = getattr(board,options.action)
        inspect.signature(method).bind(**params)
        result = method(**params)
        if options.action == "snapshot":
            result = {"system":board.system,"snapshot":result}
        print(json.dumps(result,ensure_ascii=False,indent=2))
    except (ValueError,TypeError) as exc:
        parser.error(str(exc))

if __name__=="__main__":
    main()
