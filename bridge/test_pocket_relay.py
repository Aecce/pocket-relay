import socket
import subprocess
import sys
import unittest
from pathlib import Path

from pocket_relay import bind_host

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


if __name__ == "__main__":
    unittest.main()
