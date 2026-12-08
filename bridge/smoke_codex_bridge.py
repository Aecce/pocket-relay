"""Operator-run Linux smoke test: paired bridge -> app-server, isolated empty profile.

No login or model turn. No iOS, WAN, external host, or existing history.
Run only with an explicitly chosen native Codex CLI, never from CI:
    python bridge/smoke_codex_bridge.py --codex-exe /absolute/path/to/codex
"""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
from threading import Thread


class SmokeError(Exception):
    pass


def request(port, pin, body):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # Pin checked before sending any bytes.
    with socket.create_connection(("127.0.0.1", port), timeout=6) as raw:
        with context.wrap_socket(raw, server_hostname="localhost") as secure:
            fingerprint = hashlib.sha256(secure.getpeercert(binary_form=True)).hexdigest()
            if not hmac.compare_digest(fingerprint, pin):
                raise SmokeError("Bridge certificate did not match")
            secure.sendall(json.dumps(body).encode("ascii") + b"\n")
            with secure.makefile("rb") as reply:
                frame = reply.readline(4097)
                if len(frame) > 4096 or not frame.endswith(b"\n"):
                    raise SmokeError("Unexpected bridge response frame")
                return json.loads(frame)


def wait_ready(stdout):
    result = Queue(maxsize=1)

    def collect():
        try:
            result.put([stdout.readline(1024).decode("ascii").strip() for _ in range(3)])
        except (OSError, ValueError):
            result.put([])

    Thread(target=collect, daemon=True).start()
    try:
        rows = result.get(timeout=10)
    except Empty:
        raise SmokeError("Bridge readiness timed out") from None
    if len(rows) != 3:
        raise SmokeError("Bridge did not report readiness")
    ready, fingerprint, pair = rows
    port = ready.removeprefix("READY 127.0.0.1:")
    pin = fingerprint.removeprefix("FINGERPRINT ")
    code = pair.removeprefix("PAIR ")
    if (port == ready or not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535
            or pin == fingerprint or len(pin) != 64 or not all(c in "0123456789abcdef" for c in pin)
            or code == pair or not code or code == "retained"):
        raise SmokeError("Bridge did not report a fresh loopback identity")
    return int(port), pin, code


def isolated_environment(root):
    # Start from nothing: do not pass API keys, tokens, proxies, or user config.
    env = {"PATH": os.defpath, "LC_ALL": "C", "PYTHONNOUSERSITE": "1"}
    for key in ("HOME", "CODEX_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
                "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
        folder = root / key.lower()
        folder.mkdir(mode=0o700)
        env[key] = str(folder)
    return env


def smoke(executable, openssl):
    bridge = Path(__file__).resolve().with_name("task_demo.py")
    with tempfile.TemporaryDirectory(prefix="pocket-relay-codex-smoke-") as folder:
        root = Path(folder).resolve()
        workspace = root / "workspace"
        workspace.mkdir(mode=0o700)
        process = subprocess.Popen(
            [sys.executable, "-E", "-s", str(bridge), "--bind", "127.0.0.1", "--port", "0",
             "--openssl", str(openssl), "--enable-codex-session-list", "--codex-exe", str(executable),
             "--codex-workspace", str(workspace)],
            cwd=workspace, env=isolated_environment(root),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            shell=False,
        )
        try:
            port, pin, code = wait_ready(process.stdout)
            listing = {"action": "codex_sessions"}
            if request(port, pin, listing) != {"error": "not_paired"}:
                raise SmokeError("Bridge accepted a read before pairing")
            paired = request(port, pin, {"action": "pair", "code": code})
            token = paired.get("token") if isinstance(paired, dict) else None
            if not isinstance(token, str) or not token:
                raise SmokeError("Could not pair with the temporary bridge")
            response = request(port, pin, dict(listing, token=token))
            if not isinstance(response, dict) or set(response) != {"session_ids"}:
                raise SmokeError("The bridge could not read the isolated Codex session list")
            if response["session_ids"] != []:
                raise SmokeError("The isolated profile did not return an empty session list")
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=6)
            process.stdout.close()
    return {"bridge": "paired", "codex_session_list": "ok", "session_count": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex-exe", type=Path, required=True)
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.error("This smoke test is for Linux only")
    executable = args.codex_exe
    if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
        parser.error("Choose an absolute path for an executable native Codex CLI")
    openssl = shutil.which("openssl")
    if not openssl:
        parser.error("OpenSSL is required")
    try:
        result = smoke(executable.resolve(strict=True), Path(openssl).resolve(strict=True))
    except SmokeError as exc:
        parser.exit(1, f"{exc}\n")
    except (OSError, ValueError, subprocess.SubprocessError):
        parser.exit(1, "Isolated bridge startup or communication failed\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
