"""Disposable loopback-only bridge for tests; spawns only this synthetic provider."""
import argparse
from itertools import chain, repeat
import json
from pathlib import Path
import sys
import tempfile

from codex_session_probe import _probe
from task_demo import Demo, make_certificate, serve


def provider(mode):
    def receive():
        return json.loads(sys.stdin.readline())

    def reply(request_id, result):
        print(json.dumps({"id": request_id, "result": result}), flush=True)

    first = receive()
    assert first["id"] == 1 and first["method"] == "initialize"
    reply(1, {"userAgent": "pocket-relay-synthetic"})
    assert receive() == {"method": "initialized"}
    workspace = Path.cwd()
    assert receive() == {"id": 2, "method": "thread/list", "params": {
        "cwd": str(workspace), "currentAccountOnly": True, "archived": False, "limit": 10
    }}
    cwd = str(workspace.parent if mode == "out-of-scope" else workspace)
    rows = [{"id": sid, "cwd": cwd, "name": "Synthetic title",
             "preview": "Synthetic private prompt", "path": str(workspace / "private.jsonl")}
            for sid in ("thr_a", "550e8400-e29b-41d4-a716-446655440000")]
    reply(2, {"data": [] if mode == "empty" else rows, "nextCursor": "not-exported"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=48082)
    parser.add_argument("--provider", choices=("empty", "rows", "out-of-scope"))
    args = parser.parse_args()
    if args.provider:
        provider(args.provider)
        return
    with tempfile.TemporaryDirectory(prefix="pocket-list-fixture-") as directory:
        folder = Path(directory).resolve()
        workspace = folder / "workspace"
        workspace.mkdir()
        modes = chain(("empty", "rows"), repeat("out-of-scope"))
        script = Path(__file__).resolve()

        def read_examples():
            return _probe([sys.executable, str(script), "--provider", next(modes)],
                          workspace, timeout=2)

        cert, key = make_certificate(folder, "openssl")
        demo = Demo(read_examples=read_examples)
        try:
            serve("127.0.0.1", args.port, cert, key, demo)
        finally:
            demo.db.close()


if __name__ == "__main__":
    main()
