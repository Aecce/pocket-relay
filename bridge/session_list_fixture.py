"""Disposable loopback-only bridge for tests; spawns only this synthetic provider."""
import argparse
from itertools import chain, repeat
import json
from pathlib import Path
import sys
import tempfile
import uuid

from codex_session_probe import ProbeError, _probe
from task_demo import EXAMPLE_OUTPUT, Demo, make_certificate, serve


class RecoveryFixture(Demo):
    """Keep one synthetic task in flight until its progress reader reconnects."""

    def __init__(self, audit, read_examples, read_codex_fixture=None, *,
                 example_output=EXAMPLE_OUTPUT, delay_example_preview=False):
        self.now = 0
        self.phase = "fresh"
        self.task = None
        self.cancel_task = None
        self.audit = audit
        self.example_start_ids = []
        self.example_dispatch_ids = []
        self.example_turn_id = None
        self.example_receipt_reads = 0
        self.example_output = example_output
        self.delay_example_preview = delay_example_preview
        self.read_codex_fixture = read_codex_fixture
        super().__init__(clock=lambda: self.now, read_examples=read_examples,
                         dispatch_example=self.run_example)

    def run_example(self, session, request_id):
        self.example_dispatch_ids.append(request_id)
        self.example_turn_id = str(uuid.uuid4())
        return self.example_turn_id

    def record(self, action, task):
        # The audit is test-owned and contains only known action labels and synthetic UUIDs.
        with self.audit.open("a", encoding="ascii") as out:
            out.write(f"{action} {task}\n")

    def handle(self, payload):
        # Simulate an incompatible pair reply without consuming the real fixture code.
        # This selector is only on the disposable loopback test bridge.
        if self.code and isinstance(payload, dict) and payload.get("action") == "pair":
            unexpected_code = ("1" if self.code[0] == "0" else "0") + self.code[1:]
            if payload.get("code") == unexpected_code:
                return {}
        reply = super().handle(payload)
        if reply.get("error") == "codex_sessions_disabled" and self.read_codex_fixture is not None:
            # CI only: exercise the default-disabled response once, then return
            # empty, nonempty and failing results from the separate fake provider.
            self.read_codex_sessions = self.read_codex_fixture
        if "error" in reply or not isinstance(payload, dict):
            return reply
        action, task = payload.get("action"), payload.get("id")
        if action == "session_example_start":
            self.example_start_ids.append(task)
            # Lose the app's reply only after the bridge has recorded the synthetic turn.
            raise ConnectionAbortedError("synthetic example acknowledgement lost")
        if action in ("session_example_receipt", "session_example_output"):
            # A recovered receipt is the UI test's proof of exactly one confirmed
            # start and one stand-in invocation, including across reconnect.
            # Keep the existing legacy task/cancel audit file unchanged.
            if self.example_start_ids != [task] or self.example_dispatch_ids != [task]:
                return {"error": "synthetic_duplicate_or_mismatched_example_dispatch"}
            if action == "session_example_receipt":
                self.example_receipt_reads += 1
                read_count = self.example_receipt_reads
                if read_count == 2 or (self.delay_example_preview and read_count == 3):
                    # Optional UI test profile: completion becomes visible before preview.
                    # The output route itself remains read-only.
                    text = None if self.delay_example_preview and read_count == 2 else self.example_output
                    with self.db:
                        self.db.execute(
                            "UPDATE example_dispatches SET completed = 1, output_text = ? "
                            "WHERE id = ? AND simulated_turn_id = ?",
                            (text, task, self.example_turn_id)
                        )
        if action == "start" and payload.get("kind", "demo") == "demo":
            if self.phase == "recovered" and task != self.task and reply.get("target") == "windows":
                self.cancel_task = task if self.cancel_task is None else self.cancel_task
                self.record("cancel_start", task)
                return reply
            self.record("start", reply["id"])
            if self.task is None:
                self.task = task
            return reply
        if self.cancel_task is not None and task == self.cancel_task:
            if action == "cancel":
                # Commit cancellation but deliberately lose the acknowledgement.
                self.record("cancel_drop", task)
                raise ConnectionAbortedError("synthetic cancel acknowledgement lost")
            if action == "events" and any(event["stage"] == "cancelled" for event in reply["events"]):
                self.record("cancel_read", task)
                if payload["after"] == 0:
                    self.fill_receipts(payload["token"])
        if action != "events" or task != self.task:
            return reply
        after = payload["after"]
        if self.phase == "fresh" and after == 0:
            self.phase = "queued"
        elif self.phase in ("queued", "dropped") and after == 1:
            if self.phase == "queued":
                self.record("drop", task)
                self.phase = "dropped"
            # Closing the real TLS connection exercises the app's transport error path.
            raise ConnectionAbortedError("synthetic progress read interrupted")
        elif self.phase == "dropped" and after == 0 and reply.get("target") == "linux":
            # Test fixture only: the first resumed read has a valid task ID and
            # progress, but the bridge echoes the other target by mistake.
            self.phase = "wrong_target_reported"
            return dict(reply, target="windows")
        elif self.phase in ("dropped", "wrong_target_reported") and after == 0:
            self.phase = "recovered"
            self.now = 8
            reply = super().handle(payload)
            self.record("resume", task)
        return reply

    def fill_receipts(self, token):
        # Fill spare slots with synthetic data after the App verifies that the
        # cancelled receipt survived relaunch. Exercise the real admission limit.
        used = self.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        for _ in range(32 - used):
            task_id = str(uuid.uuid4())
            result = super().handle({"action": "start", "token": token, "id": task_id})
            assert result == {"id": task_id}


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
            for sid in (("codex_fixture_a", "codex_fixture_b") if mode == "codex-rows"
                        else ("fixture-session-001", "550e8400-e29b-41d4-a716-446655440000",
                              "fixture-session-002"))]
    reply(2, {"data": [] if mode == "empty" else rows, "nextCursor": "not-exported"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=48082)
    parser.add_argument("--recovery-audit", type=Path)
    parser.add_argument("--example-output-file", type=Path,
                        help="Provide the runner an independent expected synthetic reply.")
    parser.add_argument("--delay-example-preview", action="store_true",
                        help="Publish completion on receipt read two, and preview on read three.")
    parser.add_argument("--provider", choices=("empty", "rows", "codex-rows", "out-of-scope"))
    args = parser.parse_args()
    if args.delay_example_preview and (args.recovery_audit is None or args.provider):
        parser.error("--delay-example-preview requires the recovery fixture")
    if args.example_output_file is not None and (args.recovery_audit is None or args.provider):
        parser.error("--example-output-file requires the recovery fixture")
    if args.example_output_file is not None and args.example_output_file.resolve() == args.recovery_audit.resolve():
        parser.error("Expected output and recovery audit must use different files")
    if args.provider:
        provider(args.provider)
        return
    with tempfile.TemporaryDirectory(prefix="pocket-list-fixture-") as directory:
        folder = Path(directory).resolve()
        workspace = folder / "workspace"
        workspace.mkdir()
        base_modes = ("empty", "rows", "out-of-scope")
        modes = chain(base_modes + (("rows",) if args.recovery_audit else ()),
                      repeat("out-of-scope"))
        codex_modes = chain(("empty", "codex-rows"), repeat("out-of-scope"))
        script = Path(__file__).resolve()

        def read_synthetic(kind, mode):
            try:
                rows = _probe([sys.executable, str(script), "--provider", mode], workspace, timeout=2)
            except ProbeError as error:
                # Do not log child output, workspace paths, IDs, or pairing values.
                print(f"FIXTURE_PREVIEW {kind} {mode} error={error}", flush=True)
                raise
            print(f"FIXTURE_PREVIEW {kind} {mode} rows={len(rows)}", flush=True)
            return rows

        def read_examples():
            return read_synthetic("examples", next(modes))

        def read_codex_fixture():
            return read_synthetic("codex", next(codex_modes))

        cert, key = make_certificate(folder, "openssl")
        example_output = EXAMPLE_OUTPUT
        if args.example_output_file is not None:
            # Test runner reads the expected value separately from the TLS data path.
            # The app never receives it as configuration or as part of the request.
            example_output = f"POCKET_RELAY_FIXTURE_REPLY_{uuid.uuid4().hex}"
            args.example_output_file.write_text(example_output, encoding="ascii")
        demo = (RecoveryFixture(args.recovery_audit, read_examples, read_codex_fixture,
                                example_output=example_output,
                                delay_example_preview=args.delay_example_preview) if args.recovery_audit
                else Demo(read_examples=read_examples))
        try:
            serve("127.0.0.1", args.port, cert, key, demo)
        finally:
            demo.db.close()


if __name__ == "__main__":
    main()
