"""Two-party TLS regression using only a gated, zero-model fixture."""
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
import hashlib
import hmac
import json
from queue import Queue
from pathlib import Path
import shutil
import socket
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
import unittest
import uuid

from codex_session_probe import _probe, _read_phased_fixture_turn
from task_demo import CompletedExample, Demo, DISPATCH_EXAMPLE, _serve_connections, make_certificate


# The peer reads only test-owned fixture files in the disposable workdir.
# It has no instructions or executable paths from the TLS client.
_PIPE_PEER = r"""
import sys
import time
from pathlib import Path

sys.stdout.buffer.write(Path("early.jsonl").read_bytes())
sys.stdout.buffer.flush()
Path("early-flushed").touch()
deadline = time.monotonic() + 10
while not Path("release-peer").is_file():
    if time.monotonic() >= deadline:
        raise SystemExit(1)
    time.sleep(0.01)
sys.stdout.buffer.write(Path("late.jsonl").read_bytes())
sys.stdout.buffer.flush()
"""


class HeldFixtureTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_tls_recovers_pending_then_idle_commit_survives_restart(self):
        self._exercise_idle_restart(use_pipes=False)

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_tls_recovers_original_pipe_reply_after_idle_commit_and_restart(self):
        self._exercise_idle_restart(use_pipes=True)

    def _exercise_idle_restart(self, *, use_pipes):
        entered, release = threading.Event(), threading.Event()
        processes = []
        task, turn = str(uuid.uuid4()), str(uuid.uuid4())
        reply_text = "模拟原回复 " + uuid.uuid4().hex
        calls = []

        def provider(session, request_id):
            calls.append((session, request_id))
            if use_pipes:
                def read_reply(proc, _workspace):
                    processes.append(proc)
                    return _read_phased_fixture_turn(proc.stdout, thread_id, 9)

                result = _probe([sys.executable, "-I", "-u", "-c", _PIPE_PEER], folder,
                                timeout=12, exchange_fn=read_reply)
                return CompletedExample(*result)
            entered.set()
            if not release.wait(10):
                raise RuntimeError("test never released provider")
            return CompletedExample(turn, reply_text)

        with tempfile.TemporaryDirectory() as directory, \
                ThreadPoolExecutor(max_workers=1) as server, \
                ThreadPoolExecutor(max_workers=1) as worker, \
                socket.socket() as listener:
            folder = Path(directory).resolve()
            thread_id, other_thread = str(uuid.uuid4()), str(uuid.uuid4())

            def fixture_message(scope, phase, body):
                item = {"type": "agentMessage", "phase": phase, "text": body}
                return {"method": "item/completed",
                        "params": {"threadId": scope, "turnId": turn, "item": item}}

            def seed_frames(filename, frames):
                (folder / filename).write_text(
                    "".join(json.dumps(frame) + "\n" for frame in frames), encoding="ascii")

            if use_pipes:
                seed_frames("early.jsonl", [
                    {"id": 9, "result": {"turn": {"id": turn}}},
                    fixture_message(thread_id, "commentary", "not the reply"),
                    fixture_message(other_thread, "final_answer", "not this thread"),
                ])
                seed_frames("late.jsonl", [
                    fixture_message(thread_id, "final_answer", reply_text),
                    {"method": "turn/completed", "params": {
                        "threadId": thread_id, "turn": {"id": turn, "status": "completed"}
                    }},
                ])

            def release_provider():
                release.set()
                if use_pipes:
                    (folder / "release-peer").touch()

            cert, key = make_certificate(folder, "openssl")
            fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
            tls_server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls_server.load_cert_chain(cert, key)
            tls_client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            tls_client.check_hostname = False
            tls_client.verify_mode = ssl.CERT_NONE  # Match the exact local pin before sending.
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            stop = threading.Event()
            codes = Queue(maxsize=1)

            db_path = Path(directory) / "receipts.sqlite3"

            def serve_on(sock):
                demo = Demo(db_path=db_path, dispatch_example=provider, fixture_executor=worker)
                try:
                    codes.put_nowait(demo.code)
                    _serve_connections(sock, tls_server, demo, stopped=stop.is_set)
                finally:
                    demo.db.close()

            address = listener.getsockname()
            serving = server.submit(serve_on, listener)

            def call(payload):
                with socket.create_connection(address, timeout=2) as raw:
                    with tls_client.wrap_socket(raw, server_hostname="localhost") as secure:
                        actual = hashlib.sha256(secure.getpeercert(binary_form=True)).hexdigest()
                        self.assertTrue(hmac.compare_digest(actual, fingerprint))
                        secure.sendall(json.dumps(payload).encode("utf-8") + b"\n")
                        with secure.makefile("rb") as response:
                            return json.loads(response.readline(4096))

            try:
                token = call({"action": "pair", "code": codes.get(timeout=2)})["token"]
                options = {"token": token, "id": task, "session_id": DISPATCH_EXAMPLE}
                def request(action, **fields):
                    return call(dict(options, action="session_example_" + action, **fields))

                pending = {"id": task, "session_id": DISPATCH_EXAMPLE, "state": "awaiting_confirmation"}
                self.assertEqual(request("start"), {"session_example_receipt": pending})
                if use_pipes:
                    marker = folder / "early-flushed"
                    deadline = time.monotonic() + 4
                    while not marker.is_file() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(marker.is_file(), "peer never flushed its acknowledgement")
                    self.assertFalse((folder / "release-peer").exists())
                else:
                    self.assertTrue(entered.wait(2))
                self.assertFalse(release.is_set())
                self.assertEqual(request("receipt"), {"session_example_receipt": pending})
                self.assertEqual(request("output"), {"session_example_output": pending})
                self.assertEqual(request("start"), {"session_example_receipt": pending})
                other = str(uuid.uuid4())
                self.assertEqual(request("start", id=other), {"error": "example_fixture_busy"})
                self.assertEqual(request("receipt", id=other), {"error": "unknown_example_receipt"})
                self.assertEqual(calls, [(DISPATCH_EXAMPLE, task)])

                # No TLS exchanges from here through owner shutdown: observe
                # the committed row with an independent, read-only connection.
                release_provider()
                deadline = time.monotonic() + 3
                with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as observer:
                    while True:
                        row = observer.execute(
                            "SELECT simulated_turn_id, completed, output_text "
                            "FROM example_dispatches WHERE id = ?", (task,)
                        ).fetchone()
                        if row[1] or time.monotonic() >= deadline:
                            break
                        time.sleep(0.01)
                self.assertEqual(row, (turn, 1, reply_text))
                stop.set()
                serving.result(timeout=4)
                listener.close()

                # A fresh listener and a new DB owner recover the same receipt
                # using the original certificate pin and device credential.
                with socket.socket() as restarted:
                    restarted.bind(("127.0.0.1", 0))
                    restarted.listen()
                    address = restarted.getsockname()
                    stop.clear()
                    serving = server.submit(serve_on, restarted)
                    try:
                        codes.get(timeout=2)
                        self.assertEqual(request("output"), {
                            "session_example_output": dict(pending, state="completed", text=reply_text)
                        })
                        expected_receipt = {
                            "session_example_receipt":
                                dict(pending, state="acknowledged", simulated_turn_id=turn)
                        }
                        self.assertEqual(request("receipt"), expected_receipt)
                        self.assertEqual(request("start"), expected_receipt)
                        self.assertEqual(calls, [(DISPATCH_EXAMPLE, task)])
                        if use_pipes:
                            self.assertEqual(len(processes), 1)
                            self.assertIsNotNone(processes[0].poll())
                            self.assertTrue(processes[0].stdin.closed)
                            self.assertTrue(processes[0].stdout.closed)
                    finally:
                        stop.set()
                        serving.result(timeout=4)

            finally:
                release_provider()
                stop.set()
                serving.result(timeout=4)

    def test_reopen_does_not_dispatch_an_orphaned_fixture_reservation(self):
        task, turn = str(uuid.uuid4()), str(uuid.uuid4())
        submissions = []

        class HeldExecutor:
            def submit(self, _provider, session, request_id):
                future = Future()
                submissions.append((session, request_id, future))
                return future

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "receipt.sqlite3"
            executor = HeldExecutor()
            before = Demo(db_path=db_path, fixture_executor=executor)
            try:
                token = before.handle({"action": "pair", "code": before.code})["token"]
                payload = {"action": "session_example_start", "token": token,
                           "session_id": DISPATCH_EXAMPLE, "id": task}
                pending = before.handle(payload)["session_example_receipt"]
                self.assertEqual(pending, {"id": task, "session_id": DISPATCH_EXAMPLE,
                                           "state": "awaiting_confirmation"})
                self.assertEqual(len(submissions), 1)
            finally:
                before.db.close()

            # An abandoned owner never collects its late result. A new owner
            # has only the durable reservation and must not infer retries.
            submissions[0][2].set_result(CompletedExample(turn, "abandoned worker result"))
            after = Demo(db_path=db_path, fixture_executor=executor)
            try:
                self.assertEqual(after.handle(payload), {"session_example_receipt": pending})
                self.assertEqual(after.handle(dict(payload, action="session_example_output")),
                                 {"session_example_output": pending})
                self.assertEqual([(session, request_id) for session, request_id, _ in submissions],
                                 [(DISPATCH_EXAMPLE, task)])
            finally:
                after.db.close()
