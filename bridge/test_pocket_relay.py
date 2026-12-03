import socket
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch
from pathlib import Path

from pocket_relay import bind_host, probe_linux, serve_client

BRIDGE = str(Path(__file__).with_name("pocket_relay.py"))
NONCE = b"789abcdef0123456789abcdef0123456"


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.process = subprocess.Popen(
            [sys.executable, "-u", BRIDGE, "--port", "0"], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True,
        )
        self.addCleanup(self.stop_process)
        line = self.process.stdout.readline().strip()
        self.assertTrue(line.startswith("READY 127.0.0.1:"), line)
        self.port = int(line.split(":")[-1])

    def stop_process(self):
        self.process.kill()
        self.process.communicate(timeout=5)

    def request(self, *packets):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as conn:
            for packet in packets:
                conn.sendall(packet)
            conn.shutdown(socket.SHUT_WR)
            with conn.makefile("rb") as reader:
                return reader.read(80)

    def test_valid_ping_and_second_connection(self):
        for _ in range(2):
            self.assertEqual(self.request(b"PL1 ", NONCE + b"\n"), b"OK1 " + NONCE + b"\n")

    def test_invalid_and_partial_raise_no_receipt(self):
        self.assertEqual(self.request(b"PL1 not-a-nonce\n"), b"")
        self.assertEqual(self.request(b"RUN " + NONCE + b"\n"), b"")
        self.assertEqual(self.request(b"PL1 " + b"G" * 32 + b"\n"), b"")
        self.assertEqual(self.request(b"PL1 " + NONCE + b"\n"), b"OK1 " + NONCE + b"\n")

    def test_idle_socket_does_not_block_forever(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as conn:
            conn.sendall(b"PL1 ")
            self.assertEqual(self.request(b"PL1 " + NONCE + b"\n"), b"OK1 " + NONCE + b"\n")

    def test_bind_rejects_public_and_wildcard(self):
        import argparse
        self.assertEqual(bind_host("192.168.1.9"), "192.168.1.9")
        self.assertEqual(bind_host("172.31.255.9"), "172.31.255.9")
        for host in ("0.0.0.0", "8.8.8.8", "172.32.0.1", "example.com", "::1"):
            with self.assertRaises(argparse.ArgumentTypeError):
                bind_host(host)


    def test_ssh_disabled_is_explicit(self):
        self.assertEqual(self.request(b"PL2 " + NONCE + b"\n"), b"NO2 " + NONCE + b"\n")


class SSHTest(unittest.TestCase):
    def test_preverified_ssh_status_is_a_positive_wire_receipt(self):
        left, right = socket.socketpair()
        with left, right:
            with right.makefile("rb") as reader:
                worker = threading.Thread(target=serve_client, args=(left, True), daemon=True)
                worker.start()
                right.settimeout(5)
                right.sendall(b"PL2 " + NONCE + b"\n")
                self.assertEqual(reader.read(37), b"OK2 " + NONCE + b"\n")
                worker.join(5)
                self.assertFalse(worker.is_alive())

    @patch("pocket_relay.secrets.token_hex", return_value=NONCE.decode())
    @patch("pocket_relay.subprocess.run")
    def test_only_verified_linux_output_counts(self, run, _):
        run.return_value = subprocess.CompletedProcess([], 0, b"Linux\n" + NONCE + b"\n")
        self.assertTrue(probe_linux("test-host"))
        argv = run.call_args.args[0]
        self.assertIn("-oStrictHostKeyChecking=yes", argv)
        self.assertEqual(argv[-2], "test-host")
        run.return_value = subprocess.CompletedProcess([], 0, b"Darwin\n" + NONCE + b"\n")
        self.assertFalse(probe_linux("test-host"))

    @patch("pocket_relay.subprocess.run", side_effect=subprocess.TimeoutExpired("ssh", 8))
    def test_ssh_timeout_is_not_success(self, _):
        self.assertFalse(probe_linux("test-host"))


if __name__ == "__main__":
    unittest.main()
