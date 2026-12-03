"""Pocket Relay LAN probe: return fixed-format receipts for a locally configured test."""
import argparse
import subprocess
import secrets
import ipaddress
import re
import socket
import sys
import time
from contextlib import closing

PRIVATE_NETWORKS = tuple(map(ipaddress.ip_network, (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
)))
FRAME = re.compile(rb"PL([12]) ([0-9a-f]{32})\n")
FRAME_SIZE = 37


def bind_host(value):
    try:
        addr = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError as exc:
        raise argparse.ArgumentTypeError("Use an explicit private IPv4 address.") from exc
    if addr == ipaddress.IPv4Address("127.0.0.1") or any(addr in net for net in PRIVATE_NETWORKS):
        return str(addr)
    raise argparse.ArgumentTypeError("Use a private LAN IPv4, not a wildcard or public address.")


def ssh_alias(value):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", value):
        raise argparse.ArgumentTypeError("Use an SSH config alias (letters, digits, _, . or -).")
    return value


def probe_linux(alias, ssh=("ssh",)):
    # Only the Windows operator supplies the alias. TCP clients cannot launch SSH.
    alias = ssh_alias(alias)
    nonce = secrets.token_hex(16)
    command = f'uname -s && printf "%s\\n" {nonce}'
    try:
        result = subprocess.run(
            [*ssh, "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
             "-oClearAllForwardings=yes", "-oConnectTimeout=5", "-T", "--", alias, command],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=8, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout == f"Linux\n{nonce}\n".encode()


def serve_client(conn, linux_checked=False):
    buffer = bytearray()
    deadline = time.monotonic() + 2.0
    try:
        while len(buffer) < FRAME_SIZE:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            conn.settimeout(remaining)
            chunk = conn.recv(FRAME_SIZE - len(buffer))
            if not chunk:
                return
            buffer.extend(chunk)
        match = FRAME.fullmatch(buffer)
        if match:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                conn.settimeout(remaining)
                prefix = b"OK1 " if match[1] == b"1" else (b"OK2 " if linux_checked else b"NO2 ")
                conn.sendall(prefix + match[2] + b"\n")
    except OSError:
        return  # One bad connection must not stop the listener.


def main():
    parser = argparse.ArgumentParser(description="Start a fixed-response Pocket Relay probe.")
    parser.add_argument("--bind", type=bind_host, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=48081)
    parser.add_argument("--ssh-target", type=ssh_alias, help="Run one startup Linux check against this existing SSH config alias.")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("Port must be 1–65535, or 0 to choose a test port.")
    try:
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as listener:
            if sys.platform == "win32":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind((args.bind, args.port))
            linux_checked = args.ssh_target is not None and probe_linux(args.ssh_target)
            if args.ssh_target:
                print("SSH LINUX STARTUP CHECK " + ("PASSED" if linux_checked else "FAILED"), flush=True)
            listener.listen(8)
            print(f"READY {args.bind}:{listener.getsockname()[1]}", flush=True)
            while True:
                conn, peer = listener.accept()
                with conn:
                    if args.bind == "127.0.0.1":
                        allowed = peer[0] == "127.0.0.1"
                    else:
                        allowed = any(ipaddress.IPv4Address(peer[0]) in net for net in PRIVATE_NETWORKS)
                    if allowed:
                        serve_client(conn, linux_checked)
    except KeyboardInterrupt:
        return 0
    except OSError as error:
        print(f"Pocket Relay: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
