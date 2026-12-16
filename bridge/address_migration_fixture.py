"""Disposable loopback-only test fixture; no native Codex, LAN or SSH."""
import argparse
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import selectors
import socket
import ssl
import tempfile
from task_demo import Demo, exchange, make_certificate

ACTIONS = {"pair", "start", "events", "health", "session_example_start",
           "session_example_receipt", "session_example_output"}

class AuditedDemo:
    def __init__(self, demo, side, audit, snapshot=None):
        self.demo, self.side, self.audit = demo, side, audit
        self.snapshot = snapshot

    def handle(self, payload):
        action = payload.get("action") if isinstance(payload, dict) else None
        with self.audit.open("a", encoding="ascii") as file:
            file.write(f"{self.side} {action if isinstance(action, str) and action in ACTIONS else 'other'}\n")
        reply = self.demo.handle(payload)
        if self.snapshot is not None and action == "pair" and "token" in reply:
            # A genuine pre-task snapshot, not a mocked response to events.
            self.demo.db.backup(self.snapshot.db)
            self.snapshot.token_digest = self.demo.token_digest
        return reply

def tls(directory):
    directory.mkdir()
    cert, key = make_certificate(directory, "openssl")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    return context, hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control-dir", required=True, type=Path)
    args = parser.parse_args()
    control = args.control_dir.resolve(strict=True)
    # A test-owned empty directory is required to prevent stale markers.
    if not control.is_dir() or any(control.iterdir()):
        parser.error("control directory must exist and be empty")
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        good, pin = tls(root / "good")
        wrong, _ = tls(root / "different")
        demo, other, stale = Demo(), Demo(), Demo()
        for item in (demo, other, stale):
            stack.callback(item.db.close)
        sel = stack.enter_context(selectors.DefaultSelector())
        sockets = {}
        for name in ("original", "moved", "different", "stale"):
            server = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            server.bind(("127.0.0.1", 0))
            server.listen(8)
            sockets[name] = server
            sel.register(server, selectors.EVENT_READ, name)
        print(json.dumps({"ports": {k: sock.getsockname()[1] for k, sock in sockets.items()},
                          "fingerprint": pin, "code": demo.code}), flush=True)
        old_closed = False
        while not (control / "stop").exists():
            if not old_closed and (control / "close-original").exists():
                sel.unregister(sockets["original"])
                sockets["original"].close()
                (control / "original-closed").touch(exist_ok=False)
                old_closed = True
            for key, _ in sel.select(0.05):
                name = key.data
                alien = name == "different"
                raw, _ = key.fileobj.accept()
                with raw:
                    raw.settimeout(3)
                    try:
                        with (wrong if alien else good).wrap_socket(raw, server_side=True) as secure:
                            backend = {"different": other, "stale": stale}.get(name, demo)
                            exchange(secure, AuditedDemo(backend, name, control / "actions",
                                                         snapshot=stale if name == "original" else None))
                    except OSError:
                        continue

if __name__ == "__main__":
    main()
