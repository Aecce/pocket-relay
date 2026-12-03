import hashlib
import hmac
import json
import shutil
import socket
import ssl
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path

from task_demo import Demo

BRIDGE = str(Path(__file__).with_name("task_demo.py"))


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.now = 50
        self.demo = Demo(clock=lambda: self.now)

    def pair(self):
        return self.demo.handle({"action": "pair", "code": self.demo.code})["token"]

    def test_pairing_is_one_time_and_requires_secret(self):
        code = self.demo.code
        self.assertEqual(self.demo.handle({"action": "pair", "code": "a" * 32}), {"error": "pair_rejected"})
        token = self.pair()
        self.assertEqual(len(token), 64)
        self.assertEqual(self.demo.handle({"action": "pair", "code": code}), {"error": "pair_rejected"})

    def test_pairing_expires(self):
        self.now += 600
        self.assertEqual(self.demo.handle({"action": "pair", "code": self.demo.code}), {"error": "pair_rejected"})

    def test_no_auth_or_shell_work(self):
        self.assertEqual(self.demo.handle({"action": "start", "token": "b" * 64}), {"error": "not_paired"})
        token = self.pair()
        self.assertEqual(self.demo.handle({"action": "start", "token": token, "id": str(uuid.uuid4()),
                                          "command": "not allowed"}), {"error": "invalid_request"})
        self.assertEqual(self.demo.handle({"action": "execute", "token": token}), {"error": "invalid_request"})

    def test_retransmit_does_not_restart_and_resume_does_not_repeat(self):
        token, task = self.pair(), str(uuid.uuid4())
        start = {"action": "start", "token": token, "id": task}
        self.assertEqual(self.demo.handle(start), {"id": task})
        events = {"action": "events", "token": token, "id": task, "after": 0}
        self.assertEqual(self.demo.handle(events)["events"], [{"seq": 1, "stage": "queued"}])
        self.now += 9  # No requests were made during the simulated disconnect.
        self.assertEqual(self.demo.handle(start), {"id": task})
        events["after"] = 1
        self.assertEqual(self.demo.handle(events)["events"],
                         [{"seq": 2, "stage": "working"}, {"seq": 3, "stage": "finished"}])
        events["after"] = 3
        self.assertEqual(self.demo.handle(events)["events"], [])
        self.assertEqual(len(self.demo.created), 1)


class TLSSubprocessTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_encrypted_reconnect_and_certificate_mismatch(self):
        p = subprocess.Popen([sys.executable, BRIDGE, "--port", "0"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: (p.kill(), p.communicate(timeout=5)))
        lines = [p.stdout.readline().strip() for _ in range(3)]
        self.assertTrue(lines[0].startswith("READY 127.0.0.1:"), lines)
        _, port = lines[0].rsplit(":", 1)
        pin, code = lines[1].split()[1], lines[2].split()[1]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # An exact pin is required before sending request bytes.

        def call(payload, expected=pin):
            with socket.create_connection(("127.0.0.1", int(port)), timeout=5) as raw:
                with context.wrap_socket(raw, server_hostname="localhost") as secure:
                    actual = hashlib.sha256(secure.getpeercert(binary_form=True)).hexdigest()
                    if not hmac.compare_digest(actual, expected):
                        raise ValueError("certificate mismatch")
                    secure.sendall(json.dumps(payload).encode() + b"\n")
                    with secure.makefile("rb") as reply:
                        return json.loads(reply.readline(4096))

        with self.assertRaisesRegex(ValueError, "certificate mismatch"):
            call({"action": "pair", "code": code}, expected="0" * 64)
        token = call({"action": "pair", "code": code})["token"]
        task = str(uuid.uuid4())
        start = {"action": "start", "token": token, "id": task}
        self.assertEqual(call(start), {"id": task})
        read = {"action": "events", "token": token, "id": task, "after": 0}
        self.assertEqual(call(read)["events"], [{"seq": 1, "stage": "queued"}])
        time.sleep(8.1)
        self.assertEqual(call(start), {"id": task})
        read["after"] = 1
        self.assertEqual([e["seq"] for e in call(read)["events"]], [2, 3])
        read["after"] = 3
        self.assertEqual(call(read)["events"], [])
