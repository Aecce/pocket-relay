"""Pocket Relay secure LAN demo. This protocol cannot execute code or access files."""
import argparse
import hashlib
import hmac
import json
import re
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from pocket_relay import bind_host

MAX_FRAME = 4096
STEPS = ((0, "queued"), (3, "working"), (8, "finished"))
HEX = re.compile(r"[0-9a-f]+")


def same_secret(supplied, expected):
    return (isinstance(supplied, str) and len(supplied) == len(expected)
            and HEX.fullmatch(supplied) is not None and hmac.compare_digest(supplied, expected))


class Demo:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.code = secrets.token_hex(16)
        self.expires = clock() + 600
        self.token = None
        self.created = {}

    def handle(self, payload):
        if not isinstance(payload, dict):
            return {"error": "invalid_request"}
        action = payload.get("action")
        if action == "pair":
            if set(payload) != {"action", "code"}:
                return {"error": "invalid_request"}
            if self.token or self.clock() >= self.expires or not same_secret(payload.get("code"), self.code):
                return {"error": "pair_rejected"}
            self.token = secrets.token_hex(32)
            self.code = ""
            return {"token": self.token}
        if not self.token or not same_secret(payload.get("token"), self.token):
            return {"error": "not_paired"}
        if action == "start" and set(payload) == {"action", "token", "id"}:
            task = payload.get("id")
            try:
                if not isinstance(task, str) or len(task) != 36 or str(uuid.UUID(task)) != task:
                    return {"error": "invalid_id"}
            except ValueError:
                return {"error": "invalid_id"}
            if task not in self.created:
                if len(self.created) >= 32:
                    return {"error": "task_limit"}
                self.created[task] = self.clock()
            return {"id": task}
        if action == "events" and set(payload) == {"action", "token", "id", "after"}:
            task = payload.get("id")
            after = payload.get("after")
            if not isinstance(task, str) or task not in self.created:
                return {"error": "unknown_task"}
            if type(after) is not int or not 0 <= after <= len(STEPS):
                return {"error": "invalid_cursor"}
            elapsed = self.clock() - self.created[task]
            events = [{"seq": i, "stage": stage} for i, (delay, stage) in enumerate(STEPS, 1)
                      if i > after and delay <= elapsed]
            return {"id": task, "events": events}
        return {"error": "invalid_request"}


def exchange(conn, demo):
    data = bytearray()
    end = time.monotonic() + 4
    while len(data) < MAX_FRAME:
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        conn.settimeout(remaining)
        packet = conn.recv(min(MAX_FRAME - len(data), 1024))
        if not packet:
            return
        data.extend(packet)
        if b"\n" in data:
            line, trailing = data.split(b"\n", 1)
            if trailing:
                return
            try:
                response = demo.handle(json.loads(line))
            except (ValueError, RecursionError):
                response = {"error": "invalid_request"}
            conn.sendall(json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n")
            return


def make_certificate(directory, openssl):
    cert, key = directory / "demo-cert.pem", directory / "demo-key.pem"
    subprocess.run(
        [openssl, "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-sha256",
         "-days", "1", "-subj", "/CN=Pocket Relay LAN Demo",
         "-keyout", str(key), "-out", str(cert)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=15,
    )
    return cert, key


def serve(bind, port, cert, key):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    demo = Demo()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((bind, port))
        listener.listen(8)
        print(f"READY {bind}:{listener.getsockname()[1]}", flush=True)
        print(f"FINGERPRINT {fingerprint}\nPAIR {demo.code}", flush=True)
        while True:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(3)
                try:
                    with context.wrap_socket(conn, server_side=True) as secure:
                        exchange(secure, demo)
                except OSError:
                    continue


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", type=bind_host, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=48082)
    parser.add_argument("--openssl", default="openssl", help="OpenSSL executable for temporary certificates")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("Port must be 1–65535 (or 0 for a test port).")
    try:
        with tempfile.TemporaryDirectory(prefix="pocket-relay-demo-") as directory:
            cert, key = make_certificate(Path(directory), args.openssl)
            serve(args.bind, args.port, cert, key)
    except KeyboardInterrupt:
        return 0
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Pocket Relay demo could not start: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
