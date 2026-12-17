"""Pocket Relay secure LAN demo. Only built-in tasks; no user-provided code or file paths."""
import argparse
from concurrent.futures import CancelledError
from contextlib import contextmanager
import hashlib
import hmac
import json
import re
import secrets
import socket
import ssl
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from codex_session_probe import ProbeError, list_saved_session_ids
from pocket_relay import bind_host

MAX_FRAME = 4096
STEPS = ((0, "queued"), (3, "working"), (8, "finished"))
TARGETS = ("windows", "linux")
KINDS = ("demo", "checksum")
START_KEYS = {"action", "token", "id"}
EVENT_KEYS = {"action", "token", "id", "after"}
CANCEL_KEYS = {"action", "token", "id", "target"}
RECENT_RECEIPT_LIMIT = 10
HEX = re.compile(r"[0-9a-f]+")
FIXTURE = b"Pocket Relay sample v1\n" * 4096
# Synthetic, public test values. Never query Codex or read local history here.
SESSION_EXAMPLE_DETAILS = {
    "fixture-session-001": "checksum_sample",
    "fixture-session-002": "simulated_progress",
}
SESSION_EXAMPLES = tuple(SESSION_EXAMPLE_DETAILS)
DISPATCH_EXAMPLE = "fixture-session-002"
DISPATCH_LIMIT = 32
# Reserve room for receipt metadata and JSON framing in the 4096-byte protocol.
MAX_EXAMPLE_OUTPUT_JSON = 2048
EXAMPLE_OUTPUT = "Pocket Relay simulated task completed. No Codex request was sent."


def canonical_id(value):
    try:
        return isinstance(value, str) and len(value) == 36 and str(uuid.UUID(value)) == value
    except ValueError:
        return False


@dataclass(frozen=True)
class CompletedExample:
    """A stand-in confirms completion even if no preview is available."""
    turn_id: str
    text: str | None


@dataclass(frozen=True)
class FixtureScope:
    """Local test configuration. Never inferred from a session list or a request."""
    pairing_digest: str
    workspace_label: str
    session_id: str


def example_output_json(value):
    """Serialize preview text and its envelope with the same UTF-8 byte rules."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def bounded_example_output(value):
    if not isinstance(value, str) or not 0 < len(value) <= MAX_EXAMPLE_OUTPUT_JSON:
        return None
    try:
        size = len(example_output_json(value))
    except UnicodeEncodeError:
        return None
    return value if size <= MAX_EXAMPLE_OUTPUT_JSON else None


def simulate_dispatch(_session, _request_id):
    """Run the fixed local example; no Codex, process, or network."""
    return CompletedExample(str(uuid.uuid4()), EXAMPLE_OUTPUT)


def checksum_sample():
    """Hash a fixed in-memory sample, never client bytes or a client path."""
    return {"algorithm": "SHA-256", "digest": hashlib.sha256(FIXTURE).hexdigest(),
            "sample_bytes": len(FIXTURE)}


def same_secret(supplied, expected):
    return (isinstance(supplied, str) and len(supplied) == len(expected)
            and HEX.fullmatch(supplied) is not None and hmac.compare_digest(supplied, expected))


@contextmanager
def exclusive_directory(directory):
    # Serialize bridge processes, including first-time certificate generation.
    with (directory / "bridge.lock").open("a+b") as lock:
        if not lock.tell():
            lock.write(b"1")
            lock.flush()
        lock.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Demo:
    def __init__(self, clock=time.monotonic, db_path=":memory:", re_pair=False, *,
                 read_examples=None, read_codex_sessions=None, dispatch_example=simulate_dispatch,
                 fixture_executor=None, fixture_scope=None, read_fixture_metadata=None,
                 confirm_fixture=None, followup_example=None):
        # The examples and explicitly enabled real provider are separate routes.
        self.read_examples = read_examples
        self.read_codex_sessions = read_codex_sessions
        self.dispatch_example = dispatch_example
        self.followup_example = followup_example  # Injected fixture only; not configured by the CLI.
        # Opt-in synthetic test only. At most one Future; all receipt writes
        # stay on the same owner thread. The CLI never supplies an executor.
        self.fixture_executor = fixture_executor
        self.fixture_inflight = None
        # Injection only; the CLI does not configure this route or a real reader.
        self.fixture_scope = fixture_scope
        self.read_fixture_metadata = read_fixture_metadata
        self.confirm_fixture = confirm_fixture  # In-process test hook; never set by the CLI.
        self.clock = clock
        self.code = secrets.token_hex(16)
        self.expires = clock() + 600
        self.boot = uuid.uuid4().hex
        self.db = sqlite3.connect(db_path)
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS pairing (id INTEGER PRIMARY KEY CHECK (id=1), digest TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, target TEXT NOT NULL, boot TEXT NOT NULL,
                started REAL NOT NULL, progress INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS scoped_fixture_receipts (
                id TEXT PRIMARY KEY, owner_digest TEXT NOT NULL,
                workspace TEXT NOT NULL, session_id TEXT NOT NULL, completed INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS example_dispatches (
                id TEXT PRIMARY KEY, owner_digest TEXT NOT NULL,
                session_id TEXT NOT NULL, simulated_turn_id TEXT,
                completed INTEGER NOT NULL DEFAULT 0, output_text TEXT
            );
        """)
        with self.db:
            # Keep legacy ALTERs and output backfill in one transaction.
            self.db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(tasks)")}
            if "kind" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN kind TEXT NOT NULL DEFAULT 'demo'")
            if "result" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN result TEXT")
            if "cancelled" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN cancelled INTEGER NOT NULL DEFAULT 0")
            if "owner_digest" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN owner_digest TEXT")
            dispatch_columns = {row[1] for row in self.db.execute("PRAGMA table_info(example_dispatches)")}
            if "completed" not in dispatch_columns:
                self.db.execute("ALTER TABLE example_dispatches ADD COLUMN completed INTEGER NOT NULL DEFAULT 0")
            if "output_text" not in dispatch_columns:
                self.db.execute("ALTER TABLE example_dispatches ADD COLUMN output_text TEXT")
                # Previously marked-completed receipts always rendered the built-in reply.
                self.db.execute("UPDATE example_dispatches SET output_text = ? WHERE completed = 1",
                                (EXAMPLE_OUTPUT,))
            if "parent_id" not in dispatch_columns:
                self.db.execute("ALTER TABLE example_dispatches ADD COLUMN parent_id TEXT")
            if re_pair:
                self.db.execute("DELETE FROM pairing")
        row = self.db.execute("SELECT digest FROM pairing WHERE id=1").fetchone()
        self.token_digest = row[0] if row else None

    def bound_fixture_scope(self, session_id):
        scope = self.fixture_scope
        if (scope is None or not same_secret(self.token_digest, scope.pairing_digest)
                or session_id != scope.session_id):
            return None
        return scope

    def check_fixture_scope(self, session_id):
        scope = self.bound_fixture_scope(session_id)
        if scope is None or self.read_fixture_metadata is None:
            return False
        try:
            metadata = self.read_fixture_metadata(scope.workspace_label, scope.session_id)
        except (ProbeError, OSError, RuntimeError):
            return False
        expected = {"workspace": scope.workspace_label, "session_id": scope.session_id}
        return type(metadata) is dict and metadata == expected

    def read_scoped_fixture_receipt(self, request_id, session_id):
        scope = self.bound_fixture_scope(session_id)
        if scope is None:
            return {"error": "fixture_scope_denied"}
        row = self.db.execute(
            """SELECT completed FROM scoped_fixture_receipts
               WHERE id = ? AND owner_digest = ? AND workspace = ? AND session_id = ?""",
            (request_id, self.token_digest, scope.workspace_label, scope.session_id)).fetchone()
        if row is None:
            return {"error": "fixture_receipt_unavailable"}
        return {"id": request_id, "session_id": scope.session_id,
                "fixture_state": "complete" if row[0] else "unconfirmed"}

    def confirm_scoped_fixture(self, request_id, session_id):
        try:
            if not isinstance(request_id, str) or len(request_id) != 36 or str(uuid.UUID(request_id)) != request_id:
                return {"error": "invalid_id"}
        except ValueError:
            return {"error": "invalid_id"}
        if not self.check_fixture_scope(session_id):
            return {"error": "fixture_scope_denied"}
        scope = self.fixture_scope
        binding = (self.token_digest, scope.workspace_label, scope.session_id)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT owner_digest, workspace, session_id, completed FROM scoped_fixture_receipts WHERE id = ?",
                (request_id,)).fetchone()
            if row:
                if row[:3] != binding:
                    return {"error": "fixture_scope_denied"}
                return {"fixture_state": "complete" if row[3] else "unconfirmed"}
            if self.db.execute("SELECT count(*) FROM scoped_fixture_receipts").fetchone()[0] >= 32:
                return {"error": "fixture_receipt_limit"}
            self.db.execute("INSERT INTO scoped_fixture_receipts VALUES (?, ?, ?, ?, 0)", (request_id, *binding))
        try:
            # No path, free-form prompt, or invocation data comes from the client.
            self.confirm_fixture()
        except (OSError, RuntimeError):
            return {"fixture_state": "unconfirmed"}
        with self.db:
            self.db.execute("UPDATE scoped_fixture_receipts SET completed = 1 WHERE id = ?", (request_id,))
        return {"fixture_state": "complete"}

    def handle(self, payload):
        if not isinstance(payload, dict):
            return {"error": "invalid_request"}
        action = payload.get("action")
        if action == "pair":
            if set(payload) != {"action", "code"}:
                return {"error": "invalid_request"}
            if self.token_digest or self.clock() >= self.expires or not same_secret(payload.get("code"), self.code):
                return {"error": "pair_rejected"}
            token = secrets.token_hex(32)
            digest = hashlib.sha256(token.encode("ascii")).hexdigest()
            with self.db:
                self.db.execute("INSERT INTO pairing VALUES (1, ?)", (digest,))
            self.token_digest = digest
            self.code = ""
            return {"token": token}
        token = payload.get("token")
        if (not self.token_digest or not isinstance(token, str) or len(token) != 64
                or HEX.fullmatch(token) is None
                or not hmac.compare_digest(hashlib.sha256(token.encode("ascii")).hexdigest(), self.token_digest)):
            return {"error": "not_paired"}
        keys = set(payload)
        if action == "health" and keys == {"action", "token"}:
            return {"bridge_protocol": 1}
        if action == "recent_receipts" and keys == {"action", "token", "target"}:
            target = payload["target"]
            if target not in TARGETS:
                return {"error": "invalid_target"}
            # New pairing credentials do not inherit the prior device's list.
            # Legacy receipts remain readable by exact ID, not discoverable here.
            rows = self.db.execute(
                "SELECT id, kind FROM tasks WHERE target = ? AND owner_digest = ? "
                "ORDER BY rowid DESC LIMIT ?", (target, self.token_digest, RECENT_RECEIPT_LIMIT)
            ).fetchall()
            return {"target": target, "receipts": [{"id": task, "kind": kind} for task, kind in rows]}
        if action == "codex_sessions" and keys == {"action", "token"}:
            if self.read_codex_sessions is None:
                return {"error": "codex_sessions_disabled"}
            try:
                entries = self.read_codex_sessions()
            except (ProbeError, OSError, RuntimeError):
                return {"error": "codex_sessions_unavailable"}
            return {"session_ids": entries}
        if action == "fixture_scope_check" and self.fixture_scope is not None:
            if keys != {"action", "token", "session_id"}:
                return {"error": "invalid_request"}
            return {"fixture_eligible": self.check_fixture_scope(payload["session_id"])}
        if action == "fixture_receipt" and self.fixture_scope is not None:
            if keys != {"action", "token", "id", "session_id"}:
                return {"error": "invalid_request"}
            request_id = payload["id"]
            try:
                if not isinstance(request_id, str) or len(request_id) != 36 or str(uuid.UUID(request_id)) != request_id:
                    return {"error": "invalid_id"}
            except ValueError:
                return {"error": "invalid_id"}
            return self.read_scoped_fixture_receipt(request_id, payload["session_id"])
        if action == "fixture_confirm" and self.confirm_fixture is not None:
            if keys != {"action", "token", "id", "session_id"}:
                return {"error": "invalid_request"}
            return self.confirm_scoped_fixture(payload["id"], payload["session_id"])
        if action == "session_examples" and keys == {"action", "token"}:
            try:
                entries = self.read_examples() if self.read_examples is not None else list(SESSION_EXAMPLES)
            except ProbeError:
                return {"error": "session_list_unavailable"}
            return {"session_ids": entries}
        if action == "session_example_detail" and keys == {"action", "token", "id"}:
            session_id = payload["id"]
            if not isinstance(session_id, str) or session_id not in SESSION_EXAMPLE_DETAILS:
                return {"error": "unknown_session_example"}
            return {"session_example": {"id": session_id, "kind": SESSION_EXAMPLE_DETAILS[session_id]}}
        if action in ("session_example_start", "session_example_receipt", "session_example_output"):
            if keys != {"action", "token", "id", "session_id"}:
                return {"error": "invalid_request"}
            return self.example_receipt(payload["id"], payload["session_id"],
                                        start=action == "session_example_start",
                                        output=action == "session_example_output")
        if action == "session_example_followup" and self.followup_example is not None:
            if keys != {"action", "token", "id", "session_id", "parent_id"}:
                return {"error": "invalid_request"}
            parent_id = payload["parent_id"]
            if not canonical_id(parent_id) or parent_id == payload["id"]:
                return {"error": "invalid_id"}
            return self.example_receipt(payload["id"], payload["session_id"], start=True,
                                        parent_id=parent_id)
        if action == "start" and START_KEYS <= keys <= START_KEYS | {"target", "kind"}:
            task = payload.get("id")
            target = payload.get("target", "windows")
            kind = payload.get("kind", "demo")
            if target not in TARGETS:
                return {"error": "invalid_target"}
            if kind not in KINDS:
                return {"error": "invalid_kind"}
            try:
                if not isinstance(task, str) or len(task) != 36 or str(uuid.UUID(task)) != task:
                    return {"error": "invalid_id"}
            except ValueError:
                return {"error": "invalid_id"}
            existing = self.db.execute("SELECT target, kind FROM tasks WHERE id = ?", (task,)).fetchone()
            if existing and existing[0] != target:
                return {"error": "target_conflict"}
            if existing and existing[1] != kind:
                return {"error": "kind_conflict"}
            if kind == "checksum" and target != "windows":
                return {"error": "unsupported_target"}
            if not existing:
                if self.db.execute("SELECT count(*) FROM tasks").fetchone()[0] >= 32:
                    return {"error": "task_limit"}
                with self.db:
                    self.db.execute(
                        "INSERT INTO tasks (id, target, boot, started, kind, owner_digest) VALUES (?, ?, ?, ?, ?, ?)",
                        (task, target, self.boot, self.clock(), kind, self.token_digest)
                    )
                if kind == "checksum":
                    self.run_checksum(task)
            reply = {"id": task}
            if "target" in payload:
                reply["target"] = target
            if "kind" in payload:
                reply["kind"] = kind
            return reply
        if action == "cancel" and keys == CANCEL_KEYS:
            return self.cancel_demo(payload["id"], payload["target"])
        if action == "events" and EVENT_KEYS <= keys <= EVENT_KEYS | {"target"}:
            task = payload.get("id")
            after = payload.get("after")
            requested_target = payload.get("target")
            if "target" in payload and requested_target not in TARGETS:
                return {"error": "invalid_target"}
            row = (self.db.execute(
                "SELECT target, boot, started, progress, kind, result, cancelled FROM tasks WHERE id = ?", (task,)
            ).fetchone() if isinstance(task, str) else None)
            if row is None or (requested_target is not None and requested_target != row[0]):
                return {"error": "unknown_task"}
            _, boot, started, progress, kind, result, cancelled = row
            if type(after) is not int or not 0 <= after <= len(STEPS):
                return {"error": "invalid_cursor"}
            if kind == "checksum":
                stages = ["queued", "checksumming"][:progress]
                if progress == 3:
                    stages.append("checksum_complete" if result else "checksum_failed")
                elif boot != self.boot:
                    stages.append("interrupted")
                return self.event_reply(task, after, stages, json.loads(result) if result else None,
                                        target=requested_target)
            if cancelled:
                stages = [stage for _, stage in STEPS[:progress]] + ["cancelled"]
            elif boot == self.boot:
                latest = self.demo_progress(started, progress)
                if latest > progress:
                    with self.db:
                        self.db.execute("UPDATE tasks SET progress = ? WHERE id = ?", (latest, task))
                stages = [stage for _, stage in STEPS[:latest]]
            else:
                stages = [stage for _, stage in STEPS[:progress]]
                if progress < len(STEPS):
                    stages.append("interrupted")
            return self.event_reply(task, after, stages, target=requested_target)
        return {"error": "invalid_request"}

    def record_example_result(self, request_id, dispatched):
        reported_complete = isinstance(dispatched, CompletedExample)
        turn_id = dispatched.turn_id if reported_complete else dispatched
        output_text = bounded_example_output(dispatched.text) if reported_complete else None
        if not canonical_id(turn_id):
            return None
        with self.db:
            self.db.execute(
                "UPDATE example_dispatches SET simulated_turn_id = ?, completed = ?, output_text = ? "
                "WHERE id = ?", (turn_id, int(reported_complete), output_text, request_id))
        return turn_id

    def collect_fixture_result(self):
        if self.fixture_inflight is None:
            return
        request_id, future = self.fixture_inflight
        if not future.done():
            return
        try:
            result = future.result()
        except (CancelledError, OSError, RuntimeError):
            result = None
        self.record_example_result(request_id, result)
        self.fixture_inflight = None

    def example_receipt(self, request_id, session_id, *, start, output=False, parent_id=None):
        if not canonical_id(request_id):
            return {"error": "invalid_id"}
        if session_id != DISPATCH_EXAMPLE:
            return {"error": "unknown_session_example"}
        self.collect_fixture_result()
        # Own this receipt by pairing. Reserve the ID durably before dispatch,
        # so replays after a lost phone reply or uncertain provider never send again.
        row = self.db.execute(
            "SELECT owner_digest, session_id, simulated_turn_id, completed, output_text, parent_id "
            "FROM example_dispatches WHERE id = ?",
            (request_id,)
        ).fetchone()
        if row:
            if row[:2] != (self.token_digest, session_id):
                return {"error": "unknown_example_receipt"}
            turn_id, completed, output_text, saved_parent = row[2:]
            if start and parent_id != saved_parent:
                return {"error": "unknown_example_receipt"}
            if output:
                preview = {"id": request_id, "session_id": session_id,
                           "state": "acknowledged" if turn_id else "awaiting_confirmation"}
                if turn_id and completed:
                    preview["state"] = "completed"
                    if output_text is not None:
                        preview["text"] = output_text
                return {"session_example_output": preview}
        elif not start:
            return {"error": "unknown_example_receipt"}
        else:
            dispatch = self.dispatch_example
            dispatch_args = (session_id, request_id)
            if parent_id is not None:
                parent = self.db.execute(
                    "SELECT simulated_turn_id, output_text FROM example_dispatches "
                    "WHERE id = ? AND owner_digest = ? AND session_id = ? AND completed = 1",
                    (parent_id, self.token_digest, session_id)
                ).fetchone()
                if not parent or not canonical_id(parent[0]) or bounded_example_output(parent[1]) is None:
                    return {"error": "unknown_example_receipt"}
                dispatch = self.followup_example
                dispatch_args += parent
            if self.db.execute("SELECT count(*) FROM example_dispatches").fetchone()[0] >= DISPATCH_LIMIT:
                return {"error": "example_dispatch_limit"}
            if self.fixture_inflight is not None:
                return {"error": "example_fixture_busy"}
            with self.db:
                self.db.execute(
                    "INSERT INTO example_dispatches (id, owner_digest, session_id, parent_id) VALUES (?, ?, ?, ?)",
                    (request_id, self.token_digest, session_id, parent_id)
                )
            turn_id = None
            if self.fixture_executor is None:
                try:
                    dispatched = dispatch(*dispatch_args)
                except (OSError, RuntimeError):
                    dispatched = None
                turn_id = self.record_example_result(request_id, dispatched)
            else:
                try:
                    future = self.fixture_executor.submit(dispatch, *dispatch_args)
                except RuntimeError:
                    # Preserve the durable receipt without retrying an uncertain dispatch.
                    pass
                else:
                    self.fixture_inflight = (request_id, future)
        receipt = {"id": request_id, "session_id": session_id,
                   "state": "acknowledged" if turn_id else "awaiting_confirmation"}
        if turn_id:
            receipt["simulated_turn_id"] = turn_id
        return {"session_example_receipt": receipt}

    def demo_progress(self, started, progress):
        elapsed = self.clock() - started
        return max(progress, sum(delay <= elapsed for delay, _ in STEPS))

    def cancel_demo(self, task, target):
        if target not in TARGETS:
            return {"error": "invalid_target"}
        row = (self.db.execute(
            "SELECT target, boot, started, progress, kind, cancelled FROM tasks WHERE id = ?", (task,)
        ).fetchone() if isinstance(task, str) else None)
        if row is None or row[0] != target:
            return {"error": "unknown_task"}
        _, boot, started, progress, kind, cancelled = row
        if kind != "demo":
            return {"error": "unsupported_kind"}
        if not cancelled:
            if progress == len(STEPS):
                return {"error": "already_finished"}
            if boot != self.boot:
                return {"error": "interrupted"}
            latest = self.demo_progress(started, progress)
            with self.db:
                self.db.execute("UPDATE tasks SET progress = ?, cancelled = ? WHERE id = ?",
                                (latest, int(latest < len(STEPS)), task))
            if latest == len(STEPS):
                return {"error": "already_finished"}
        return {"id": task, "target": target}

    def run_checksum(self, task):
        with self.db:
            self.db.execute("UPDATE tasks SET progress = 2 WHERE id = ?", (task,))
        try:
            result = json.dumps(checksum_sample(), separators=(",", ":"))
        except (ValueError, RuntimeError):
            result = None
        with self.db:
            self.db.execute("UPDATE tasks SET progress = 3, result = ? WHERE id = ?", (result, task))

    @staticmethod
    def event_reply(task, after, stages, result=None, *, target=None):
        events = [{"seq": seq, "stage": stage} for seq, stage in enumerate(stages, 1) if seq > after]
        if result is not None and events and events[-1]["stage"] == "checksum_complete":
            events[-1]["result"] = result
        reply = {"id": task, "events": events}
        if target is not None:
            reply["target"] = target
        return reply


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
            if "session_example_output" in response:
                frame = example_output_json(response) + b"\n"
                if len(frame) > MAX_FRAME:
                    # Keep completion readable even if future metadata crowds out the preview.
                    preview = dict(response["session_example_output"])
                    preview.pop("text", None)
                    frame = example_output_json({"session_example_output": preview}) + b"\n"
                if len(frame) > MAX_FRAME:
                    return
            else:
                frame = json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n"
            conn.sendall(frame)
            return


def make_certificate(directory, openssl, days=1):
    cert, key = directory / "demo-cert.pem", directory / "demo-key.pem"
    subprocess.run(
        [openssl, "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-sha256",
         "-days", str(days), "-subj", "/CN=Pocket Relay LAN Demo",
         "-keyout", str(key), "-out", str(cert)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=15,
    )
    return cert, key


def serve(bind, port, cert, key, demo):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((bind, port))
        listener.listen(8)
        print(f"READY {bind}:{listener.getsockname()[1]}", flush=True)
        print(f"FINGERPRINT {fingerprint}", flush=True)
        print(f"PAIR {demo.code}" if not demo.token_digest else "PAIR retained", flush=True)
        _serve_connections(listener, context, demo)


def _serve_connections(listener, context, demo, *, stopped=None):
    # Only the fixture needs an idle check. The default bridge still blocks
    # in accept; the SQLite owner stays here, never in the provider thread.
    collect_idle = demo.fixture_executor is not None
    if collect_idle or stopped is not None:
        listener.settimeout(0.1)
    while stopped is None or not stopped():
        if collect_idle:
            demo.collect_fixture_result()
        try:
            conn, _ = listener.accept()
        except socket.timeout:
            continue
        with conn:
            conn.settimeout(3)
            try:
                with context.wrap_socket(conn, server_side=True) as secure:
                    exchange(secure, demo)
            except OSError:
                continue


def configured_codex_reader(executable, workspace):
    """Bind a fixed local executable and workspace. No launch until a read."""
    if not executable.is_absolute() or not workspace.is_absolute():
        raise ValueError("Use absolute local paths for the Codex executable and workspace.")
    try:
        executable = executable.resolve(strict=True)
        workspace = workspace.resolve(strict=True)
        if not executable.is_file() or not workspace.is_dir():
            raise ValueError
        if sys.platform == "win32" and executable.suffix.lower() != ".exe":
            raise ValueError
    except (OSError, RuntimeError, ValueError):
        raise ValueError("Choose a Codex executable file and an existing workspace directory.") from None

    return lambda: list_saved_session_ids(executable, workspace, timeout=4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", type=bind_host, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=48082)
    parser.add_argument("--openssl", default="openssl", help="OpenSSL executable for temporary certificates")
    parser.add_argument("--state-dir", type=Path, help="Keep the TLS identity, pairing and task receipts here")
    parser.add_argument("--re-pair", action="store_true", help="Replace the paired device; keep all task receipts")
    parser.add_argument("--enable-codex-session-list", action="store_true",
                        help="Allow the paired device to read Codex session IDs from one workspace")
    parser.add_argument("--codex-exe", type=Path, help="Absolute path to a local Codex executable")
    parser.add_argument("--codex-workspace", type=Path, help="Absolute path to a single allowed workspace")
    args = parser.parse_args()
    read_codex_sessions = None
    if args.enable_codex_session_list:
        if args.codex_exe is None or args.codex_workspace is None:
            parser.error("--enable-codex-session-list requires --codex-exe and --codex-workspace.")
        try:
            read_codex_sessions = configured_codex_reader(args.codex_exe, args.codex_workspace)
        except ValueError as error:
            parser.error(str(error))
    elif args.codex_exe is not None or args.codex_workspace is not None:
        parser.error("Codex paths require explicit --enable-codex-session-list.")
    if args.re_pair and args.state_dir is None:
        parser.error("--re-pair requires --state-dir.")
    if not 0 <= args.port <= 65535:
        parser.error("Port must be 1–65535 (or 0 for a test port).")
    try:
        if args.state_dir is None:
            with tempfile.TemporaryDirectory(prefix="pocket-relay-demo-") as directory:
                cert, key = make_certificate(Path(directory), args.openssl)
                serve(args.bind, args.port, cert, key, Demo(read_codex_sessions=read_codex_sessions))
        else:
            args.state_dir.mkdir(mode=0o700, exist_ok=True)
            with exclusive_directory(args.state_dir):
                cert = args.state_dir / "demo-cert.pem"
                key = args.state_dir / "demo-key.pem"
                if not cert.exists() and not key.exists() and not (args.state_dir / "receipts.sqlite3").exists():
                    with tempfile.TemporaryDirectory(dir=args.state_dir) as staging:
                        c, k = make_certificate(Path(staging), args.openssl, days=365)
                        k.replace(key)
                        c.replace(cert)
                if not cert.is_file() or not key.is_file():
                    raise OSError("Incomplete TLS identity; do not discard an existing receipt database to repair it")
                demo = Demo(db_path=args.state_dir / "receipts.sqlite3", re_pair=args.re_pair,
                            read_codex_sessions=read_codex_sessions)
                try:
                    serve(args.bind, args.port, cert, key, demo)
                finally:
                    demo.db.close()
    except KeyboardInterrupt:
        return 0
    except (OSError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(f"Pocket Relay demo could not start: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
