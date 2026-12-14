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
import tempfile
import threading
import time
import unittest
import uuid

from task_demo import CompletedExample, Demo, DISPATCH_EXAMPLE, _serve_connections, make_certificate


class HeldFixtureTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_tls_recovers_pending_then_idle_commit_survives_restart(self):
        entered, release = threading.Event(), threading.Event()
        task, turn = str(uuid.uuid4()), str(uuid.uuid4())
        reply_text = "模拟原回复 " + uuid.uuid4().hex
        calls = []

        def provider(session, request_id):
            calls.append((session, request_id))
            entered.set()
            if not release.wait(10):
                raise RuntimeError("test never released provider")
            return CompletedExample(turn, reply_text)

        with tempfile.TemporaryDirectory() as directory, \
                ThreadPoolExecutor(max_workers=1) as server, \
                ThreadPoolExecutor(max_workers=1) as worker, \
                socket.socket() as listener:
            cert, key = make_certificate(Path(directory), "openssl")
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
                release.set()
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
                    finally:
                        stop.set()
                        serving.result(timeout=4)

            finally:
                release.set()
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
