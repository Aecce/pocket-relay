import hashlib
import hmac
import json
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from task_demo import Demo, exchange

BRIDGE = str(Path(__file__).with_name("task_demo.py"))


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.now = 50
        self.demo = Demo(clock=lambda: self.now)
        self.addCleanup(self.demo.db.close)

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
        self.assertEqual(self.demo.db.execute("SELECT count(*) FROM tasks").fetchone()[0], 1)


    def test_accepted_but_reply_lost_does_not_reset_clock_or_change_target(self):
        token, task = self.pair(), str(uuid.uuid4())
        start = {"action": "start", "token": token, "id": task, "target": "linux"}

        class LostReply:
            def settimeout(self, _):
                pass

            def recv(self, _):
                return json.dumps(start).encode() + b"\n"

            def sendall(self, _):
                raise BrokenPipeError("loss after handling")

        with self.assertRaises(BrokenPipeError):
            exchange(LostReply(), self.demo)
        self.now += 8
        self.assertEqual(self.demo.handle(start), {"id": task, "target": "linux"})
        self.assertEqual(self.demo.handle(dict(start, target="windows")), {"error": "target_conflict"})
        self.assertEqual(self.demo.handle(dict(start, target="other")), {"error": "invalid_target"})
        self.assertEqual(self.demo.db.execute("SELECT target, started FROM tasks").fetchall(), [("linux", 50)])
        events = self.demo.handle({"action": "events", "token": token, "id": task, "after": 0})
        self.assertEqual([e["stage"] for e in events["events"]], ["queued", "working", "finished"])

    def test_durable_receipts_keep_finished_and_interrupt_unfinished(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "receipts.sqlite3"
            now = 50
            demo = Demo(clock=lambda: now, db_path=db)
            try:
                token = demo.handle({"action": "pair", "code": demo.code})["token"]
                start = {"action": "start", "token": token, "id": str(uuid.uuid4()), "target": "linux"}
                complete = dict(start, id=str(uuid.uuid4()))
                demo.handle(complete)
                now += 5
                demo.handle(start)
                now += 3
                def read(task, after):
                    return {"action": "events", "token": token, "id": task["id"], "after": after}
                self.assertEqual(demo.handle(read(complete, 2))["events"], [{"seq": 3, "stage": "finished"}])
                self.assertEqual(demo.handle(read(start, 1))["events"], [{"seq": 2, "stage": "working"}])
            finally:
                demo.db.close()
            # Let time advance arbitrarily: expired in-flight work must not become finished.
            now += 999
            demo = Demo(clock=lambda: now, db_path=db)
            try:
                self.assertEqual(demo.handle(start), {"id": start["id"], "target": "linux"})
                self.assertEqual(demo.handle(dict(start, target="windows")), {"error": "target_conflict"})
                self.assertEqual(demo.handle(read(start, 2))["events"], [{"seq": 3, "stage": "interrupted"}])
                self.assertEqual(demo.handle(read(start, 3))["events"], [])
                self.assertEqual(demo.handle(read(complete, 2))["events"], [{"seq": 3, "stage": "finished"}])
                self.assertEqual(demo.db.execute("SELECT count(*) FROM tasks").fetchone()[0], 2)
            finally:
                demo.db.close()


class TLSSubprocessTest(unittest.TestCase):
    def launch(self, *args):
        p = subprocess.Popen([sys.executable, BRIDGE, "--port", "0", *args],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(self.stop, p)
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

        return p, call, pin, code

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_durable_process_restart_preserves_tls_and_interrupts(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        p, call, pin, code = self.launch("--state-dir", directory)
        token = call({"action": "pair", "code": code})["token"]
        task = str(uuid.uuid4())
        start = {"action": "start", "token": token, "id": task, "target": "linux"}
        self.assertEqual(call(start), {"id": task, "target": "linux"})
        read = {"action": "events", "token": token, "id": task, "after": 1}

        parallel = subprocess.run([sys.executable, BRIDGE, "--port", "0", "--state-dir", directory],
                                  capture_output=True, text=True, timeout=5)
        self.assertNotEqual(parallel.returncode, 0)
        self.assertNotIn("READY", parallel.stdout)
        self.stop(p)
        p, call, next_pin, code = self.launch("--state-dir", directory)
        self.assertEqual(next_pin, pin)
        self.assertEqual(code, "retained")
        self.assertEqual(call(start), {"id": task, "target": "linux"})
        self.assertEqual(call(dict(start, target="windows")), {"error": "target_conflict"})
        self.assertEqual(call(read, expected=pin)["events"], [{"seq": 2, "stage": "interrupted"}])
        self.assertEqual(call(dict(read, after=2))["events"], [])

        self.stop(p)
        _, call, next_pin, code = self.launch("--state-dir", directory, "--re-pair")
        self.assertEqual(next_pin, pin)
        self.assertEqual(call(read), {"error": "not_paired"})
        new_token = call({"action": "pair", "code": code})["token"]
        self.assertEqual(call(dict(read, token=new_token))["events"], [{"seq": 2, "stage": "interrupted"}])

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_encrypted_reconnect_and_certificate_mismatch(self):
        _, call, pin, code = self.launch()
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
