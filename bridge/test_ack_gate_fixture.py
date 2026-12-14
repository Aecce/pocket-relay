"""Exercise the simulator's pending-ack fixture without a model or iOS."""
import hashlib
import hmac
import json
from pathlib import Path
from queue import Queue
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

from task_demo import DISPATCH_EXAMPLE


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
class AckGateFixtureTest(unittest.TestCase):
    def test_receives_pending_ack_then_recovers_reply_committed_without_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audit = root / "audit"
            release = root / "release"
            expected = root / "expected"
            cmd = [sys.executable, "-u", str(Path(__file__).with_name("session_list_fixture.py")),
                   "--port", "0", "--recovery-audit", str(audit),
                   "--example-output-file", str(expected), "--release-example-file", str(release)]
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True) as child:
                lines = Queue()
                def read_ready_lines():
                    for line in child.stdout:
                        lines.put(line.strip())

                reader = threading.Thread(target=read_ready_lines, daemon=True)
                reader.start()
                try:
                    host, port = lines.get(timeout=10).removeprefix("READY ").rsplit(":", 1)
                    self.assertEqual(host, "127.0.0.1")
                    pin = lines.get(timeout=5).removeprefix("FINGERPRINT ")
                    code = lines.get(timeout=5).removeprefix("PAIR ")
                    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    context.check_hostname = False
                    context.verify_mode = ssl.CERT_NONE  # Match the disposable fixture's exact pin.

                    def call(payload):
                        with socket.create_connection((host, int(port)), timeout=3) as raw:
                            with context.wrap_socket(raw, server_hostname="localhost") as tls:
                                actual = hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()
                                self.assertTrue(hmac.compare_digest(pin, actual))
                                tls.sendall(json.dumps(payload).encode("ascii") + b"\n")
                                with tls.makefile("rb") as response:
                                    return json.loads(response.readline(4096))

                    token = call({"action": "pair", "code": code})["token"]
                    task = str(uuid.uuid4())
                    options = {"token": token, "id": task, "session_id": DISPATCH_EXAMPLE}
                    pending = {"id": task, "session_id": DISPATCH_EXAMPLE, "state": "awaiting_confirmation"}
                    self.assertEqual(call(dict(options, action="session_example_start")),
                                     {"session_example_receipt": pending})
                    # The TLS socket is closed. No receipt or output request advances completion.
                    release.touch()
                    finished = f"example_committed {task}"
                    deadline = time.monotonic() + 5
                    while finished not in audit.read_text(encoding="ascii").splitlines():
                        if time.monotonic() >= deadline:
                            self.fail("fixture did not commit the reply while the client was absent")
                        time.sleep(0.02)
                    self.assertEqual(call(dict(options, action="session_example_output")),
                                     {"session_example_output": dict(
                                         pending, state="completed", text=expected.read_text(encoding="ascii"))})
                    self.assertCountEqual(audit.read_text(encoding="ascii").splitlines(),
                                          [f"example_start {task}", f"example_dispatch {task}", finished])
                finally:
                    child.terminate()
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=3)
                    reader.join(timeout=3)
