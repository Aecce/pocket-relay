"""Loopback TLS over a local socket pair; no listener, native CLI, or model."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import hmac
import json
from pathlib import Path
import shutil
import socket
import ssl
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock

from task_demo import Demo, FixtureScope, exchange, make_certificate


@unittest.skipUnless(shutil.which("openssl"), "needs OpenSSL for a disposable TLS certificate")
class ScopedReceiptTLSTest(unittest.TestCase):
    def test_reconnect_reads_original_receipt_with_submit_dependencies_off(self):
        with TemporaryDirectory() as directory, ThreadPoolExecutor(max_workers=1) as worker:
            folder = Path(directory)
            cert, key = make_certificate(folder, shutil.which("openssl"))
            fingerprint = sha256(ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))).digest()
            server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_tls.load_cert_chain(cert, key)
            client_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            client_tls.check_hostname = False
            client_tls.verify_mode = ssl.CERT_NONE

            def call(bridge, body, *, abandon_reply=False):
                exchange_done = Event()
                client, server = socket.socketpair()
                with client, server:
                    client.settimeout(5)
                    server.settimeout(5)

                    def request():
                        with client_tls.wrap_socket(client, server_hostname="localhost") as secure:
                            actual = sha256(secure.getpeercert(binary_form=True)).digest()
                            if not hmac.compare_digest(actual, fingerprint):
                                raise AssertionError("fixture peer fingerprint did not match")
                            secure.sendall(json.dumps(body).encode("ascii") + b"\n")
                            if abandon_reply:
                                # Keep transport alive through server exchange, but never read its reply.
                                if not exchange_done.wait(timeout=10):
                                    raise AssertionError("server did not finish the synthetic exchange")
                                return None
                            with secure.makefile("rb") as stream:
                                return json.loads(stream.readline())

                    pending = worker.submit(request)
                    try:
                        with server_tls.wrap_socket(server, server_side=True) as secure:
                            exchange(secure, bridge)
                            exchange_done.set()
                            return pending.result(timeout=12)
                    finally:
                        exchange_done.set()

            db_path = folder / "receipts.sqlite3"
            dispatch = Mock()
            reader = Mock(return_value={"workspace": "fixture-workspace", "session_id": "fixture-session"})
            bridge = Demo(db_path=db_path, confirm_fixture=dispatch, read_fixture_metadata=reader)
            try:
                token = call(bridge, {"action": "pair", "code": bridge.code})["token"]
                scope = FixtureScope(bridge.token_digest, "fixture-workspace", "fixture-session")
                bridge.fixture_scope = scope
                body = {"token": token, "session_id": scope.session_id,
                        "id": "d89088db-8b33-497c-ac57-d52b68edfff7"}
                self.assertIsNone(call(bridge, {"action": "fixture_confirm", **body}, abandon_reply=True))
                dispatch.assert_called_once_with()
                second_id = "d89088db-8b33-497c-ac57-d52b68edfff8"
                self.assertEqual(call(bridge, {"action": "fixture_confirm", **body, "id": second_id}),
                                 {"fixture_state": "complete"})
                self.assertEqual(dispatch.call_count, 2)
            finally:
                bridge.db.close()

            unavailable = Mock(side_effect=AssertionError("read-only lookup used provider"))
            reopened = Demo(db_path=db_path, fixture_scope=scope, read_fixture_metadata=unavailable)
            try:
                reopened.db.execute("PRAGMA query_only = ON")
                # Read in reverse order: identical states must still identify the correct task.
                for request_id in (second_id, body["id"]):
                    self.assertEqual(call(reopened, {"action": "fixture_receipt", **body, "id": request_id}),
                                     {"id": request_id, "session_id": scope.session_id,
                                      "fixture_state": "complete"})
                self.assertEqual(call(reopened, {"action": "fixture_receipt", **body,
                                                  "id": "d89088db-8b33-497c-ac57-d52b68edfff9"}),
                                 {"error": "fixture_receipt_unavailable"})
                unavailable.assert_not_called()
                self.assertEqual(dispatch.call_count, 2)
            finally:
                reopened.db.close()
