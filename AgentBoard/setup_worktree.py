"""Offline setup and isolated HTTP smoke check for linked AgentBoard checkouts."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

APP = Path(__file__).resolve().parent
SAMPLE = APP / "profiles.example.json"


def setup():
    paths = subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--show-toplevel",
         "--git-dir", "--git-common-dir"], cwd=APP, encoding="utf-8"
    ).splitlines()
    top, gitdir, common = [Path(value).resolve() for value in paths]
    if top != APP.parent or gitdir == common or not (top / ".git").is_file():
        raise SystemExit("Only use this command inside a linked Git worktree.")
    profiles = APP / "profiles.json"
    if SAMPLE.resolve() != SAMPLE or SAMPLE.is_symlink():
        raise SystemExit("Expected a local test fixture.")
    data = SAMPLE.read_bytes()
    if any("provider" in p or "model" in p for p in json.loads(data).values()):
        raise SystemExit("The worktree fixture must stay offline.")
    try:
        with profiles.open("xb") as out:
            out.write(data)
    except FileExistsError:
        if (profiles.resolve() != profiles or not profiles.is_file()
                or profiles.stat().st_nlink != 1 or profiles.read_bytes() != data):
            raise SystemExit("Existing configuration left intact. Use a fresh test worktree.")
    print("Offline worktree fixture ready.", flush=True)
    return data


def preview(data, smoke):
    from server import Handler, ThreadingHTTPServer, Workspace

    class ReadOnlyPreview(Handler):
        def do_POST(self):
            self.close_connection = True
            # Drain small bodies first. An unread POST can reset the Windows
            # connection before the read-only response reaches the client.
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                size = 0
            if not self.headers.get("Transfer-Encoding") and 0 < size <= 64000:
                self.rfile.read(size)
            self.respond({"error": "Offline preview is read-only."}, 405)

    port = int(os.environ.get("PWG_PORT", "0"))
    with tempfile.TemporaryDirectory(prefix="agentboard-") as tmp:
        folder = Path(tmp)
        profiles = folder / "profiles.json"
        profiles.write_bytes(data)
        with ThreadingHTTPServer(("127.0.0.1", port), ReadOnlyPreview) as http:
            http.workspace = Workspace(folder / "test.db", profiles)
            address = f"http://127.0.0.1:{http.server_port}"
            print(f"Offline preview {address}/", flush=True)
            try:
                if not smoke:
                    http.serve_forever()
                    return
                worker = threading.Thread(target=http.serve_forever, daemon=True)
                worker.start()
                try:
                    client = build_opener(ProxyHandler({}))
                    pages = ["/", "/api/state", "/api/game", "/api/game-catalog", "/trpg", "/api/campaign"]
                    for path in pages:
                        with client.open(address + path, timeout=10) as response:
                            body = response.read()
                            if response.status != 200 or not body:
                                raise RuntimeError(f"Failed GET {path}")
                            if path.startswith("/api/") and not isinstance(json.loads(body), dict):
                                raise RuntimeError(f"Unexpected response from {path}")
                    req = Request(address + "/api/online", data=b"{}", method="POST")
                    try:
                        with client.open(req, timeout=10):
                            raise RuntimeError("Offline preview allowed a write")
                    except HTTPError as error:
                        error.close()
                        if error.code != 405:
                            raise
                    print(f"{len(pages)} HTTP reads and blocked POST verified.")
                finally:
                    http.shutdown()
                    worker.join()
            except KeyboardInterrupt:
                if smoke:
                    raise
            finally:
                with http.workspace.lock:
                    http.workspace.online.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--test", action="store_true")
    mode.add_argument("--smoke", action="store_true")
    mode.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    fixture = setup()
    if args.test:
        raise SystemExit(subprocess.call(
            [sys.executable, "-X", "utf8", "-B", "-m", "unittest", "discover"], cwd=APP))
    if args.smoke or args.serve:
        preview(fixture, args.smoke)
