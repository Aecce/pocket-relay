import io
import hashlib
import hmac
import json
import os
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid
from pathlib import Path

from codex_session_probe import ProbeError, _read_fixture_turn, _read_phased_fixture_turn
from task_demo import CompletedExample, Demo, checksum_sample, configured_codex_reader, exchange

BRIDGE = str(Path(__file__).with_name("task_demo.py"))
SESSION_FIXTURE = str(Path(__file__).with_name("session_list_fixture.py"))
DIGEST = "14a110b04c7ba713ad23312093c2a5341ade5a256ac23cd5fa2549d8de6a9de2"
CHECKSUM = {"algorithm": "SHA-256", "sample_bytes": 94_208, "digest": DIGEST}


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

    def test_recent_receipts_are_authenticated_scoped_bounded_and_read_only(self):
        request = {"action": "recent_receipts", "target": "windows"}
        self.assertEqual(self.demo.handle(request), {"error": "not_paired"})
        token = self.pair()
        request["token"] = token
        self.assertEqual(self.demo.handle(dict(request, target="localhost")), {"error": "invalid_target"})
        self.assertEqual(self.demo.handle(dict(request, limit=100)), {"error": "invalid_request"})
        self.assertEqual(self.demo.handle(request), {"target": "windows", "receipts": []})
        ids = [str(uuid.uuid4()) for _ in range(12)]
        for idx, task in enumerate(ids):
            kind = "checksum" if idx == 11 else "demo"
            self.demo.handle(dict(request, action="start", id=task, kind=kind))
        linux = str(uuid.uuid4())
        self.demo.handle(dict(request, action="start", id=linux, target="linux"))
        # Retrying an older ID does not move it to the front or recreate it.
        self.demo.handle(dict(request, action="start", id=ids[0]))
        before = list(self.demo.db.iterdump())
        self.assertEqual(self.demo.handle(request), {"target": "windows", "receipts": [
            {"id": ids[idx], "kind": "checksum" if idx == 11 else "demo"}
            for idx in range(11, 1, -1)
        ]})
        self.assertEqual(self.demo.handle(dict(request, target="linux")),
                         {"target": "linux", "receipts": [{"id": linux, "kind": "demo"}]})
        self.assertEqual(list(self.demo.db.iterdump()), before)

    def test_recent_receipts_do_not_expose_prior_pairing_or_unowned_legacy_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bridge.sqlite3"
            first = Demo(db_path=path, clock=lambda: self.now)
            old_token = first.handle({"action": "pair", "code": first.code})["token"]
            task, legacy, new_task = (str(uuid.uuid4()) for _ in range(3))
            start = {"action": "start", "token": old_token, "target": "windows"}
            first.handle(dict(start, id=task))
            # A row created before attribution was introduced has no owner.
            first.handle(dict(start, id=legacy))
            with first.db:
                first.db.execute("UPDATE tasks SET owner_digest = NULL WHERE id = ?", (legacy,))
            first.db.close()

            restarted = Demo(db_path=path, clock=lambda: self.now)
            self.assertEqual(restarted.handle(dict(start, action="recent_receipts")),
                             {"target": "windows", "receipts": [{"id": task, "kind": "demo"}]})
            restarted.db.close()

            second = Demo(db_path=path, clock=lambda: self.now, re_pair=True)
            new_token = second.handle({"action": "pair", "code": second.code})["token"]
            self.assertEqual(second.handle(dict(start, action="recent_receipts")), {"error": "not_paired"})
            start["token"] = new_token
            for task_id in (task, legacy, new_task):
                second.handle(dict(start, id=task_id))
            self.assertEqual(second.handle(dict(start, action="recent_receipts")),
                             {"target": "windows", "receipts": [{"id": new_task, "kind": "demo"}]})
            second.db.close()

    def test_full_receipt_store_rejects_new_tasks_but_preserves_original(self):
        token = self.pair()
        start = {"action": "start", "token": token, "target": "windows"}
        stored_ids = [str(uuid.uuid4()) for _ in range(32)]
        for task_id in stored_ids:
            self.assertEqual(self.demo.handle(dict(start, id=task_id)),
                             {"id": task_id, "target": "windows"})
        overflow = str(uuid.uuid4())
        self.assertEqual(self.demo.handle(dict(start, id=overflow)), {"error": "task_limit"})
        self.assertEqual(self.demo.handle(dict(start, id=overflow, kind="checksum")), {"error": "task_limit"})
        events = dict(start, action="events", after=0)
        self.assertEqual(self.demo.handle(dict(events, id=overflow)), {"error": "unknown_task"})
        self.assertEqual(self.demo.handle(dict(start, id=stored_ids[0])),
                         {"id": stored_ids[0], "target": "windows"})
        self.assertEqual(self.demo.handle(dict(events, id=stored_ids[0]))["events"],
                         [{"seq": 1, "stage": "queued"}])
        self.assertEqual(self.demo.db.execute("SELECT COUNT(*) FROM tasks").fetchone(), (32,))

    def test_bridge_health_is_authenticated_read_only_and_shape_checked(self):
        health = {"action": "health", "token": "0" * 64}
        self.assertEqual(self.demo.handle(health), {"error": "not_paired"})
        token = self.pair()
        self.assertEqual(self.demo.handle(health), {"error": "not_paired"})
        self.assertEqual(self.demo.handle({"action": "health"}), {"error": "not_paired"})
        request = dict(health, token=token)
        self.assertEqual(self.demo.handle(dict(request, target="windows")),
                         {"error": "invalid_request"})
        receipt_count = self.demo.db.execute("SELECT COUNT(*) FROM tasks").fetchone()
        with patch.object(self.demo, "read_examples", side_effect=AssertionError("must not read sessions")):
            self.assertEqual(self.demo.handle(request), {"bridge_protocol": 1})
            self.assertEqual(self.demo.handle(request), {"bridge_protocol": 1})
        self.assertEqual(self.demo.db.execute("SELECT COUNT(*) FROM tasks").fetchone(), receipt_count)

    def test_pairing_expires(self):
        self.now += 600
        self.assertEqual(self.demo.handle({"action": "pair", "code": self.demo.code}), {"error": "pair_rejected"})

    def test_cancel_is_scoped_idempotent_and_persists_after_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "state.sqlite"
            demo = Demo(clock=lambda: self.now, db_path=str(db))
            token = demo.handle({"action": "pair", "code": demo.code})["token"]
            task = str(uuid.uuid4())
            start = {"action": "start", "token": token, "id": task, "target": "linux"}
            cancel = dict(start, action="cancel")
            self.assertEqual(demo.handle(start), {"id": task, "target": "linux"})
            for request, error in [
                (dict(cancel, token="0" * 64), "not_paired"),
                (dict(cancel, target="windows"), "unknown_task"),
                (dict(cancel, target=None), "invalid_target"),
                (dict(cancel, command="ignored"), "invalid_request"),
            ]:
                self.assertEqual(demo.handle(request), {"error": error})
            self.now += 4
            read = dict(start, action="events", after=0)
            self.assertEqual([e["stage"] for e in demo.handle(read)["events"]], ["queued", "working"])
            self.assertEqual(demo.handle(cancel), {"id": task, "target": "linux"})
            self.now += 20
            demo.db.close()
            rebooted = Demo(clock=lambda: self.now, db_path=str(db))
            try:
                self.assertEqual(rebooted.handle(cancel), {"id": task, "target": "linux"})
                self.assertEqual(rebooted.handle(start), {"id": task, "target": "linux"})
                self.assertEqual(rebooted.handle(dict(read, after=2))["events"],
                                 [{"seq": 3, "stage": "cancelled"}])
                self.assertEqual(rebooted.handle(dict(read, after=3))["events"], [])
            finally:
                rebooted.db.close()

    def test_cancel_never_relabels_completed_or_checksum_tasks(self):
        token = self.pair()
        start = {"action": "start", "token": token, "id": str(uuid.uuid4()), "target": "windows"}
        self.demo.handle(start)
        self.now += 8
        self.assertEqual(self.demo.handle(dict(start, action="cancel")), {"error": "already_finished"})
        self.assertEqual(self.demo.handle(dict(start, action="events", after=2))["events"],
                         [{"seq": 3, "stage": "finished"}])
        checksum = dict(start, id=str(uuid.uuid4()), kind="checksum")
        self.demo.handle(checksum)
        self.assertEqual(self.demo.handle(dict(start, id=checksum["id"], action="cancel")),
                         {"error": "unsupported_kind"})

    def test_no_auth_or_shell_work(self):
        self.assertEqual(self.demo.handle({"action": "start", "token": "b" * 64}), {"error": "not_paired"})
        token = self.pair()
        self.assertEqual(self.demo.handle({"action": "start", "token": token, "id": str(uuid.uuid4()),
                                          "command": "not allowed"}), {"error": "invalid_request"})
        self.assertEqual(self.demo.handle({"action": "execute", "token": token}), {"error": "invalid_request"})

    def test_session_examples_require_the_paired_token(self):
        request = {"action": "session_examples", "token": "b" * 64}
        self.assertEqual(self.demo.handle(request), {"error": "not_paired"})
        token = self.pair()
        self.assertEqual(self.demo.handle(request), {"error": "not_paired"})
        request["token"] = token
        self.assertEqual(self.demo.handle(request),
                         {"session_ids": ["fixture-session-001", "fixture-session-002"]})
        self.assertEqual(self.demo.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)

    def test_session_example_detail_is_authenticated_read_only_and_fixed(self):
        request = {"action": "session_example_detail", "id": "fixture-session-001"}
        self.assertEqual(self.demo.handle(request), {"error": "not_paired"})
        token = self.pair()
        self.assertEqual(self.demo.handle(dict(request, token="0" * 64)), {"error": "not_paired"})
        request["token"] = token
        changes = self.demo.db.total_changes
        with patch.object(self.demo, "read_examples", side_effect=AssertionError("list provider called")), \
             patch.object(self.demo, "read_codex_sessions", side_effect=AssertionError("Codex provider called")):
            self.assertEqual(self.demo.handle(request),
                             {"session_example": {"id": request["id"], "kind": "checksum_sample"}})
            self.assertEqual(self.demo.handle(dict(request, id="fixture-session-002")),
                             {"session_example": {"id": "fixture-session-002", "kind": "simulated_progress"}})
            for unknown in ("private-codex-id", ["fixture-session-001"], None):
                self.assertEqual(self.demo.handle(dict(request, id=unknown)),
                                 {"error": "unknown_session_example"})
            self.assertEqual(self.demo.handle(dict(request, path="not-a-field")), {"error": "invalid_request"})
        self.assertEqual(self.demo.db.total_changes, changes)

    def test_session_examples_do_not_accept_remote_parameters(self):
        request = {"action": "session_examples", "token": self.pair()}
        for key, value in {"target": "linux", "path": "other", "cursor": "next",
                           "kind": "codex", "command": "any"}.items():
            with self.subTest(key=key):
                self.assertEqual(self.demo.handle(dict(request, **{key: value})),
                                 {"error": "invalid_request"})

    def test_codex_list_is_opt_in_and_never_delegates_remote_arguments(self):
        request = {"action": "codex_sessions", "token": "0" * 64}
        with patch.object(self.demo, "read_examples", side_effect=AssertionError("wrong provider")):
            self.assertEqual(self.demo.handle(request), {"error": "not_paired"})
            token = self.pair()
            self.assertEqual(self.demo.handle(dict(request, token=token)), {"error": "codex_sessions_disabled"})
            with patch.object(self.demo, "read_codex_sessions", return_value=["fixture_codex_id"]) as reader:
                self.assertEqual(self.demo.handle(request), {"error": "not_paired"})
                request["token"] = token
                for key, value in {"target": "linux", "cwd": "/other", "path": "/other", "prompt": "text",
                                   "cursor": "page", "command": "text"}.items():
                    self.assertEqual(self.demo.handle(dict(request, **{key: value})),
                                     {"error": "invalid_request"})
                reader.assert_not_called()
                self.assertEqual(self.demo.handle(request), {"session_ids": ["fixture_codex_id"]})
                reader.assert_called_once_with()
                reader.side_effect = OSError("private path must not be echoed")
                self.assertEqual(self.demo.handle(request), {"error": "codex_sessions_unavailable"})
                self.assertEqual(self.demo.db.execute("SELECT COUNT(*) FROM tasks").fetchone(), (0,))

    def test_codex_reader_uses_only_operator_paths_and_is_lazy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            executable = root / "fixture.exe"
            executable.touch()
            workspace = root / "work"
            workspace.mkdir()
            with patch("task_demo.list_saved_session_ids", return_value=[]) as probe:
                reader = configured_codex_reader(executable, workspace)
                probe.assert_not_called()
                self.assertEqual(reader(), [])
                probe.assert_called_once_with(executable, workspace, timeout=4)
            with self.assertRaises(ValueError):
                configured_codex_reader(Path("codex.exe"), workspace)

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

    def test_scoped_events_keep_windows_and_linux_receipts_separate(self):
        token = self.pair()
        ids = {}
        for target in ("windows", "linux"):
            ids[target] = task = str(uuid.uuid4())
            self.assertEqual(self.demo.handle({"action": "start", "token": token,
                                               "id": task, "target": target}),
                             {"id": task, "target": target})
        def stored_progress():
            return dict(self.demo.db.execute("SELECT id, progress FROM tasks"))
        before = stored_progress()
        self.now += 8
        for target, other in (("windows", "linux"), ("linux", "windows")):
            with self.subTest(target=target):
                request = {"action": "events", "token": token, "id": ids[target], "after": 0}
                self.assertEqual(self.demo.handle(dict(request, target=other)), {"error": "unknown_task"})
                self.assertEqual(self.demo.handle(dict(request, target=None)), {"error": "invalid_target"})
                self.assertEqual(self.demo.handle(dict(request, target=[])), {"error": "invalid_target"})
                self.assertEqual(self.demo.handle(dict(request, path="not allowed")), {"error": "invalid_request"})
        self.assertEqual(stored_progress(), before)
        for target, task in ids.items():
            request = {"action": "events", "token": token, "id": task, "after": 0}
            reply = self.demo.handle(request)
            self.assertEqual(set(reply), {"id", "events"})
            self.assertEqual([event["stage"] for event in reply["events"]],
                             ["queued", "working", "finished"])
            self.assertEqual(self.demo.handle(dict(request, target=target)), dict(reply, target=target))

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


    def test_checksum_is_fixed_and_same_id_cannot_change_kind(self):
        token = self.pair()
        request = {"action": "start", "id": str(uuid.uuid4()), "token": token,
                   "target": "windows", "kind": "checksum"}
        self.assertEqual(self.demo.handle(dict(request, path="sample.txt")), {"error": "invalid_request"})
        self.assertEqual(self.demo.handle(dict(request, target="linux")), {"error": "unsupported_target"})
        with patch("task_demo.checksum_sample", wraps=checksum_sample) as compute:
            self.assertEqual(self.demo.handle(request), self.demo.handle(request))
            self.assertEqual(self.demo.handle(dict(request, kind="demo")), {"error": "kind_conflict"})
            compute.assert_called_once()
        read = {"action": "events", "id": request["id"], "token": token, "after": 0}
        events = self.demo.handle(read)["events"]
        self.assertEqual([e["stage"] for e in events], ["queued", "checksumming", "checksum_complete"])
        self.assertEqual(events[-1]["result"], CHECKSUM)
        self.assertEqual(self.demo.handle(dict(read, after=3))["events"], [])

    def test_interrupted_checksum_does_not_run_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipts.sqlite3"
            first = Demo(db_path=path)
            token = first.handle({"action": "pair", "code": first.code})["token"]
            task = str(uuid.uuid4())
            start = {"action": "start", "id": task, "token": token, "kind": "checksum"}
            try:
                with patch("task_demo.checksum_sample", side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        first.handle(start)
            finally:
                first.db.close()
            second = Demo(db_path=path)
            try:
                with patch("task_demo.checksum_sample") as compute:
                    self.assertEqual(second.handle(start)["id"], task)
                    compute.assert_not_called()
                reply = second.handle({"action": "events", "id": task, "token": token, "after": 2})
                self.assertEqual(reply["events"], [{"seq": 3, "stage": "interrupted"}])
            finally:
                second.db.close()

    def test_version_06_receipt_migrates_without_losing_history(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipts.sqlite3"
            task = str(uuid.uuid4())
            db = sqlite3.connect(path)
            with db:
                db.execute("""CREATE TABLE tasks (id TEXT PRIMARY KEY, target TEXT NOT NULL, boot TEXT NOT NULL,
                             started REAL NOT NULL, progress INTEGER NOT NULL DEFAULT 1)""")
                db.execute("INSERT INTO tasks VALUES (?, 'linux', 'old-boot', 50, 3)", (task,))
            db.close()
            demo = Demo(db_path=path)
            try:
                token = demo.handle({"action": "pair", "code": demo.code})["token"]
                reply = demo.handle({"action": "events", "id": task, "token": token, "after": 2})
                self.assertEqual(reply["events"], [{"seq": 3, "stage": "finished"}])
            finally:
                demo.db.close()


class ExampleDispatchTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(directory) / "example.sqlite3"
        self.task = str(uuid.uuid4())
        self.turn = str(uuid.uuid4())
        self.session = "fixture-session-002"
        self.sent = []

    def connect(self, provider, **kwargs):
        demo = Demo(db_path=self.db, dispatch_example=provider, **kwargs)
        self.addCleanup(demo.db.close)
        return demo

    def send(self, session, task):
        self.sent.append((session, task))
        return self.turn

    def request(self, action, token, **extra):
        return dict(action=action, token=token, id=self.task, session_id=self.session) | extra

    def test_lost_phone_reply_recovers_known_turn_without_dispatching_again(self):
        first = self.connect(self.send)
        token = first.handle({"action": "pair", "code": first.code})["token"]
        start = self.request("session_example_start", token)
        first.handle(start)  # Discard reply, as if the client disconnected.
        restarted = self.connect(self.send)
        known = {"session_example_receipt": {"id": self.task, "session_id": self.session,
                 "state": "acknowledged", "simulated_turn_id": self.turn}}
        self.assertEqual(restarted.handle(self.request("session_example_receipt", token)), known)
        self.assertEqual(restarted.handle(start), known)
        self.assertEqual(self.sent, [(self.session, self.task)])

    def test_lost_provider_ack_stays_pending_and_never_replays(self):
        def lost_ack(session, task):
            self.send(session, task)
            raise TimeoutError("simulated provider accepted, but acknowledgement was lost")

        first = self.connect(lost_ack)
        token = first.handle({"action": "pair", "code": first.code})["token"]
        start = self.request("session_example_start", token)
        pending = {"session_example_receipt": {"id": self.task, "session_id": self.session,
                   "state": "awaiting_confirmation"}}
        self.assertEqual(first.handle(start), pending)
        restarted = self.connect(self.send)
        self.assertEqual(restarted.handle(self.request("session_example_receipt", token)), pending)
        self.assertEqual(restarted.handle(self.request("session_example_output", token)),
                         {"session_example_output": pending["session_example_receipt"]})
        self.assertEqual(restarted.handle(start), pending)
        self.assertEqual(self.sent, [(self.session, self.task)])

    def test_output_distinguishes_completion_from_ack_and_never_dispatches_on_read(self):
        unique_output = f'独立模拟回复 "{uuid.uuid4()}"\n继续'

        def complete(session, task):
            return CompletedExample(self.send(session, task), unique_output)

        first = self.connect(complete)
        token = first.handle({"action": "pair", "code": first.code})["token"]
        read = self.request("session_example_output", token)
        self.assertEqual(first.handle(read), {"error": "unknown_example_receipt"})
        self.assertEqual(first.handle(dict(read, path="ignored")), {"error": "invalid_request"})
        start = self.request("session_example_start", token)
        first.handle(start)  # The client never sees the reply.
        first.db.close()
        restarted = self.connect(self.send)
        known = {"session_example_receipt": {"id": self.task, "session_id": self.session,
                 "state": "acknowledged", "simulated_turn_id": self.turn}}
        self.assertEqual(restarted.handle(self.request("session_example_receipt", token)), known)
        self.assertEqual(restarted.handle(start), known)
        pending_id = str(uuid.uuid4())
        restarted.handle(self.request("session_example_start", token, id=pending_id))
        self.assertEqual(restarted.handle(dict(read, id=pending_id)), {
            "session_example_output": {"id": pending_id, "session_id": self.session,
                                       "state": "acknowledged"}})
        expected = {"session_example_output": {"id": self.task, "session_id": self.session,
                    "state": "completed", "text": unique_output}}
        self.assertEqual(restarted.handle(read), expected)
        self.assertEqual(restarted.handle(read), expected)
        self.assertEqual(restarted.handle(dict(read, token="")), {"error": "not_paired"})
        repaired = self.connect(self.send, re_pair=True)
        new_token = repaired.handle({"action": "pair", "code": repaired.code})["token"]
        self.assertEqual(repaired.handle(dict(read, token=new_token)), {"error": "unknown_example_receipt"})
        self.assertEqual(self.sent, [(self.session, self.task), (self.session, pending_id)])

    def fixture_frames(self):
        thread = str(uuid.uuid4())
        text = f"收到，结果如下：\n{uuid.uuid4().hex}"
        frames = [
            {"id": 4, "result": {"turn": {"id": self.turn}}},
            {"method": "item/completed", "params": {"threadId": thread, "turnId": self.turn,
             "item": {"type": "agentMessage", "text": text}}},
            {"method": "turn/completed", "params": {"threadId": thread,
             "turn": {"id": self.turn, "status": "completed"}}},
        ]
        return thread, text, frames

    def parse_fixture_turn(self, frames, thread, *, phased=False):
        pipe = io.BytesIO(b"".join(json.dumps(frame).encode() + b"\n" for frame in frames))
        read = _read_phased_fixture_turn if phased else _read_fixture_turn
        return read(pipe, thread, 4)

    def test_phased_fixture_separates_completion_from_preview(self):
        thread, text, (ack, item, done) = self.fixture_frames()

        def message(phase, body):
            return dict(item, params=dict(item["params"], item={
                "type": "agentMessage", "phase": phase, "text": body}))

        progress = message("commentary", "准备中")
        partial = message("partial_answer", "尚未完成")
        final = message("final_answer", text)
        cases = [
            ("explicit final", [progress, partial, final], text),
            ("legacy absent phase", [item], text),
            ("legacy null phase", [message(None, text)], text),
            ("progress only", [progress], None),
            ("partial only", [partial], None),
            ("no assistant items", [], None),
            ("two finals", [final, message("final_answer", "另一个")], None),
            ("multiple legacy", [item, item], None),
            ("unrecognized phase", [message("new_type", "不应显示"), final], None),
        ]
        for name, items, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(self.parse_fixture_turn([*items, done, ack], thread, phased=True),
                                 (self.turn, expected))
        with self.assertRaises(ProbeError):
            self.parse_fixture_turn([ack, progress, final, done], thread)
        wrong_turn = dict(final, params=dict(final["params"], turnId=str(uuid.uuid4())))
        with self.assertRaises(ProbeError):
            self.parse_fixture_turn([ack, progress, wrong_turn, done], thread, phased=True)

    def test_fixture_protocol_output_survives_lost_client_reply_without_duplicate(self):
        thread, text, frames = self.fixture_frames()

        def provider(session, task):
            self.send(session, task)
            # Include a completed item from a different thread to verify it is ignored.
            foreign = {"method": "item/completed", "params": {
                "threadId": str(uuid.uuid4()), "turnId": self.turn,
                "item": {"type": "agentMessage", "text": "not this task"}}}
            progress = dict(frames[1], params=dict(frames[1]["params"], item={
                "type": "agentMessage", "phase": "commentary", "text": "正在处理"}))
            final = dict(frames[1], params=dict(frames[1]["params"], item={
                "type": "agentMessage", "phase": "final_answer", "text": text}))
            turn, output = self.parse_fixture_turn(
                [foreign, progress, final, frames[0], frames[2]], thread, phased=True)
            return CompletedExample(turn, output)

        first = self.connect(provider)
        token = first.handle({"action": "pair", "code": first.code})["token"]
        start = self.request("session_example_start", token)
        first.handle(start)  # Drop the phone-facing reply after the provider returns.
        first.db.close()
        restarted = self.connect(provider)
        receipt = restarted.handle(self.request("session_example_receipt", token))
        self.assertEqual(receipt, {"session_example_receipt": {
            "id": self.task, "session_id": self.session,
            "state": "acknowledged", "simulated_turn_id": self.turn}})
        self.assertEqual(restarted.handle(self.request("session_example_output", token)),
                         {"session_example_output": {
                             "id": self.task, "session_id": self.session, "state": "completed", "text": text}})
        self.assertEqual(restarted.handle(start), receipt)
        self.assertEqual(self.sent, [(self.session, self.task)])

    def test_fixture_turn_never_accepts_unconfirmed_wrong_or_approval_frames(self):
        thread, _, frames = self.fixture_frames()
        ack, item, done = frames
        wrong = str(uuid.uuid4())
        cases = {
            "wrong rpc": [dict(ack, id=5), item, done],
            "boolean rpc": [dict(ack, id=True), item, done],
            "wrong thread": [ack, dict(item, params=dict(item["params"], threadId=wrong)), done],
            "wrong message turn": [ack, dict(item, params=dict(item["params"], turnId=wrong)), done],
            "wrong completion turn": [ack, item, dict(done, params=dict(done["params"],
                turn={"id": wrong, "status": "completed"}))],
            "failed completion": [ack, item, dict(done, params=dict(done["params"],
                turn={"id": self.turn, "status": "failed"}))],
            "two messages": [ack, item, item, done],
            "approval requested": [ack, {"id": 91, "method": "item/commandExecution/requestApproval"}, item, done],
            "ack only": [ack],
            "missing ack": [item, done],
        }
        for name, payload in cases.items():
            with self.subTest(name=name), self.assertRaises(ProbeError):
                self.parse_fixture_turn(payload, thread)

    def test_completed_without_preview_survives_restart_without_replay(self):
        samples = {}

        def provider(session, task):
            turn_id = self.send(session, task)
            return CompletedExample(turn_id, samples[task])

        demo = self.connect(provider)
        token = demo.handle({"action": "pair", "code": demo.code})["token"]
        for value in (None, "", "x" * 3000, "界" * 683, chr(0xd800)):
            with self.subTest(sample=type(value).__name__, length=len(value or "")):
                self.task = str(uuid.uuid4())
                samples[self.task] = value
                start = self.request("session_example_start", token)
                before = len(self.sent)
                demo.handle(start)  # Lose the phone-facing reply.
                demo.db.close()
                demo = self.connect(provider)
                self.assertEqual(demo.handle(self.request("session_example_output", token)), {
                    "session_example_output": {"id": self.task, "session_id": self.session,
                                               "state": "completed"}})
                self.assertEqual(demo.handle(start), {"session_example_receipt": {
                    "id": self.task, "session_id": self.session,
                    "state": "acknowledged", "simulated_turn_id": self.turn}})
                stored = demo.db.execute(
                    "SELECT completed, output_text FROM example_dispatches WHERE id = ?", (self.task,)
                ).fetchone()
                self.assertEqual(stored, (1, None))
                self.assertEqual(self.sent[before:], [(self.session, self.task)])

    def test_preview_wire_budget_preserves_utf8_and_completion_after_reopen(self):
        samples = {}

        def provider(session, task):
            return CompletedExample(self.send(session, task), samples[task])

        def read_wire(demo, payload):
            class Wire:
                request = json.dumps(payload).encode("ascii") + b"\n"
                response = b""

                def settimeout(self, timeout):
                    pass

                def recv(self, size):
                    chunk, self.request = self.request[:size], self.request[size:]
                    return chunk

                def sendall(self, data):
                    self.response += data

            wire = Wire()
            exchange(wire, demo)
            self.assertLessEqual(len(wire.response), 4096)
            self.assertTrue(wire.response.endswith(b"\n"))
            return wire.response, json.loads(wire.response)

        demo = self.connect(provider)
        token = demo.handle({"action": "pair", "code": demo.code})["token"]
        for char, limit in (("A", 2046), ("中", 682), ("👍", 511),
                            ("\n", 1023), ("\\", 1023)):
            for count in (limit, limit + 1):
                with self.subTest(character=char, count=count):
                    self.task = str(uuid.uuid4())
                    self.turn = str(uuid.uuid4())
                    samples[self.task] = char * count
                    demo.handle(self.request("session_example_start", token))
                    demo.db.close()
                    demo = self.connect(provider)
                    frame, result = read_wire(demo, self.request("session_example_output", token))
                    expected = {"id": self.task, "session_id": self.session, "state": "completed"}
                    if count == limit:
                        expected["text"] = samples[self.task]
                        if ord(char) > 127:
                            self.assertIn(char.encode("utf-8"), frame)
                    self.assertEqual(result, {"session_example_output": expected})
        self.assertEqual(self.sent, [(self.session, task) for task in samples])

    def test_legacy_completed_example_keeps_its_existing_output(self):
        token = "a" * 64
        old = sqlite3.connect(self.db)
        with old:
            old.executescript("""
                CREATE TABLE pairing (id INTEGER PRIMARY KEY, digest TEXT NOT NULL);
                CREATE TABLE example_dispatches (
                    id TEXT PRIMARY KEY, owner_digest TEXT NOT NULL,
                    session_id TEXT NOT NULL, simulated_turn_id TEXT, completed INTEGER NOT NULL DEFAULT 0);
            """)
            digest = hashlib.sha256(token.encode("ascii")).hexdigest()
            old.execute("INSERT INTO pairing VALUES (1, ?)", (digest,))
            old.execute("INSERT INTO example_dispatches VALUES (?, ?, ?, ?, 1)",
                        (self.task, digest, self.session, self.turn))
            pending = str(uuid.uuid4())
            old.execute("INSERT INTO example_dispatches VALUES (?, ?, ?, ?, 0)",
                        (pending, digest, self.session, self.turn))
        old.close()
        demo = self.connect(self.send)
        read = self.request("session_example_output", token)
        self.assertEqual(demo.handle(read), {"session_example_output": {
            "id": self.task, "session_id": self.session, "state": "completed",
            "text": "Pocket Relay simulated task completed. No Codex request was sent."}})
        self.assertEqual(demo.handle(dict(read, id=pending)), {"session_example_output": {
            "id": pending, "session_id": self.session, "state": "acknowledged"}})
        self.assertEqual(self.sent, [])

    def test_scoped_receipt_cannot_be_adopted_after_repair_and_extra_inputs_rejected(self):
        first = self.connect(self.send)
        token = first.handle({"action": "pair", "code": first.code})["token"]
        start = self.request("session_example_start", token)
        self.assertEqual(first.handle(dict(start, token="")), {"error": "not_paired"})
        self.assertEqual(first.handle(dict(start, prompt="not allowed")), {"error": "invalid_request"})
        self.assertEqual(first.handle(dict(start, session_id="not-a-fixture")),
                         {"error": "unknown_session_example"})
        self.assertEqual(first.handle(self.request("session_example_receipt", token)),
                         {"error": "unknown_example_receipt"})
        self.assertEqual(self.sent, [])
        first.handle(start)
        second = self.connect(self.send, re_pair=True)
        new_token = second.handle({"action": "pair", "code": second.code})["token"]
        self.assertEqual(second.handle(start), {"error": "not_paired"})
        self.assertEqual(second.handle(dict(start, token=new_token)), {"error": "unknown_example_receipt"})
        self.assertEqual(second.handle(self.request("session_example_receipt", new_token)),
                         {"error": "unknown_example_receipt"})
        self.assertEqual(self.sent, [(self.session, self.task)])


class TLSSubprocessTest(unittest.TestCase):
    def launch(self, *args, script=BRIDGE, cwd=None):
        p = subprocess.Popen([sys.executable, script, "--port", "0", *args],
                             cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(self.stop, p)
        lines = [p.stdout.readline().strip() for _ in range(3)]
        self.assertTrue(lines[0].startswith("READY 127.0.0.1:"), lines)
        _, port = lines[0].rsplit(":", 1)
        pin, code = lines[1].split()[1], lines[2].split()[1]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # An exact pin is required before sending request bytes.

        def call(payload, expected=pin, *, before_read=None):
            with socket.create_connection(("127.0.0.1", int(port)), timeout=5) as raw:
                with context.wrap_socket(raw, server_hostname="localhost") as secure:
                    actual = hashlib.sha256(secure.getpeercert(binary_form=True)).hexdigest()
                    if not hmac.compare_digest(actual, expected):
                        raise ValueError("certificate mismatch")
                    secure.sendall(json.dumps(payload).encode() + b"\n")
                    if before_read is not None:
                        before_read()
                        return None
                    with secure.makefile("rb") as reply:
                        return json.loads(reply.readline(4096))

        return p, call, pin, code

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_simulator_two_turn_fixture_over_pinned_tls(self):
        with tempfile.TemporaryDirectory() as directory:
            expected_file = Path(directory) / "first-reply.txt"
            _, call, _, code = self.launch("--two-turn-example", "--example-output-file",
                                           str(expected_file), script=SESSION_FIXTURE)
            token = call({"action": "pair", "code": code})["token"]
            self.assertEqual(call({"action": "session_examples", "token": token}),
                             {"session_ids": ["fixture-session-001", "fixture-session-002"]})
            parent_id, child_id = str(uuid.uuid4()), str(uuid.uuid4())
            parent = {"token": token, "session_id": "fixture-session-002", "id": parent_id}
            child = {**parent, "id": child_id}
            first = call(dict(parent, action="session_example_start"))["session_example_receipt"]
            self.assertEqual(call(dict(child, action="session_example_receipt")),
                             {"error": "unknown_example_receipt"})
            expected = expected_file.read_text(encoding="ascii")
            self.assertTrue(expected.startswith("POCKET_RELAY_FIXTURE_REPLY_"))
            self.assertEqual(call(dict(parent, action="session_example_output"))["session_example_output"]["text"],
                             expected)
            ask = dict(child, action="session_example_followup", parent_id=parent_id)
            self.assertEqual(call(dict(ask, session_id="fixture-session-001")),
                             {"error": "unknown_session_example"})
            second = call(ask)["session_example_receipt"]
            self.assertEqual((second["id"], second["session_id"]), (child_id, first["session_id"]))
            self.assertNotEqual(second["simulated_turn_id"], first["simulated_turn_id"])
            self.assertEqual(call(ask)["session_example_receipt"], second)
            self.assertEqual(call(dict(child, action="session_example_output"))["session_example_output"]["text"],
                             "POCKET_RELAY_FOLLOWUP:" + expected)

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_unread_two_turn_followup_is_recovered_without_redispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = Path(directory) / "dispatch-audit"
            expected_file = Path(directory) / "first-reply.txt"
            _, call, _, code = self.launch("--two-turn-example",
                                           "--two-turn-dispatch-audit", str(audit),
                                           "--example-output-file", str(expected_file),
                                           script=SESSION_FIXTURE)
            token = call({"action": "pair", "code": code})["token"]
            parent_id, child_id = str(uuid.uuid4()), str(uuid.uuid4())
            parent = {"token": token, "session_id": "fixture-session-002", "id": parent_id}
            child = {**parent, "id": child_id}
            call(dict(parent, action="session_example_start"))
            expected_dispatches = [f"first {parent_id}", f"followup {child_id}"]

            def wait_for_child_dispatch():
                deadline = time.monotonic() + 4
                while time.monotonic() < deadline:
                    if audit.read_text(encoding="ascii").splitlines() == expected_dispatches:
                        return
                    time.sleep(0.02)
                self.fail("Synthetic follow-up callback did not run before disconnect")

            # Let the server dispatch, then close without reading any application data.
            self.assertIsNone(call(dict(child, action="session_example_followup", parent_id=parent_id),
                                   before_read=wait_for_child_dispatch))
            # New connections use only reads: no repeated start or follow-up.
            first = call(dict(parent, action="session_example_receipt"))["session_example_receipt"]
            second = call(dict(child, action="session_example_receipt"))["session_example_receipt"]
            self.assertEqual((first["id"], second["id"]), (parent_id, child_id))
            self.assertEqual(second["session_id"], first["session_id"])
            self.assertNotEqual(second["simulated_turn_id"], first["simulated_turn_id"])
            expected = expected_file.read_text(encoding="ascii")
            for _ in range(2):
                self.assertEqual(call(dict(parent, action="session_example_output"))["session_example_output"]["text"],
                                 expected)
                self.assertEqual(call(dict(child, action="session_example_output"))["session_example_output"]["text"],
                                 "POCKET_RELAY_FOLLOWUP:" + expected)
            self.assertEqual(audit.read_text(encoding="ascii").splitlines(), expected_dispatches)

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_two_turn_child_preview_waits_for_runner_release(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            release, audit, expected = [work / file for file in ("release", "audit", "expected")]
            _, call, _, code = self.launch("--two-turn-example",
                                           "--two-turn-preview-release", str(release),
                                           "--two-turn-dispatch-audit", str(audit),
                                           "--example-output-file", str(expected),
                                           script=SESSION_FIXTURE)
            token = call({"action": "pair", "code": code})["token"]
            session = {"token": token, "session_id": "fixture-session-002"}
            parent_id, child_id = str(uuid.uuid4()), str(uuid.uuid4())
            parent, child = dict(session, id=parent_id), dict(session, id=child_id)
            call(dict(parent, action="session_example_start"))
            first = expected.read_text(encoding="ascii")
            ack = call(dict(child, action="session_example_followup", parent_id=parent_id))
            read = dict(child, action="session_example_output")
            self.assertEqual(call(read)["session_example_output"], {
                "id": child_id, "session_id": session["session_id"], "state": "completed"
            })
            self.assertEqual(call(dict(parent, action="session_example_output"))["session_example_output"]["text"],
                             first)
            self.assertEqual(call(dict(child, action="session_example_receipt")), ack)
            release.touch()
            self.assertEqual(call(read)["session_example_output"]["text"], "POCKET_RELAY_FOLLOWUP:" + first)
            self.assertEqual(call(dict(child, action="session_example_receipt")), ack)
            self.assertEqual(audit.read_text(encoding="ascii").splitlines(),
                             [f"first {parent_id}", f"followup {child_id}",
                              f"child_read_waiting {child_id}", f"child_read_ready {child_id}"])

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
        self.assertEqual(call(dict(read, target="windows")), {"error": "unknown_task"})
        self.assertEqual(call(dict(read, target="linux"), expected=pin),
                         {"id": task, "target": "linux", "events": [{"seq": 2, "stage": "interrupted"}]})
        self.assertEqual(call(dict(read, after=2))["events"], [])

        self.stop(p)
        _, call, next_pin, code = self.launch("--state-dir", directory, "--re-pair")
        self.assertEqual(next_pin, pin)
        self.assertEqual(call(read), {"error": "not_paired"})
        new_token = call({"action": "pair", "code": code})["token"]
        self.assertEqual(call(dict(read, token=new_token))["events"], [{"seq": 2, "stage": "interrupted"}])

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_checksum_result_survives_tls_bridge_restart(self):
        launch_options = {}
        packaged_root = os.environ.get("POCKET_RELAY_PACKAGED_ROOT")
        if packaged_root is not None:
            root = Path(packaged_root).resolve(strict=True)
            script = (root / "bridge" / "task_demo.py").resolve(strict=True)
            self.assertTrue(script.is_file() and script.is_relative_to(root))
            self.assertNotEqual(script, Path(BRIDGE).resolve())
            self.assertFalse((root / "bridge" / "test_task_demo.py").exists())
            launch_options = {"script": str(script), "cwd": root}
        directory = self.enterContext(tempfile.TemporaryDirectory())
        p, call, pin, code = self.launch("--state-dir", directory, **launch_options)
        token = call({"action": "pair", "code": code})["token"]
        task = str(uuid.uuid4())
        start = {"action": "start", "token": token, "id": task, "target": "windows", "kind": "checksum"}
        self.assertEqual(call(start)["kind"], "checksum")
        # The app has not polled yet. The result is already committed to disk.
        self.stop(p)
        _, call, next_pin, code = self.launch("--state-dir", directory, **launch_options)
        self.assertEqual(next_pin, pin)
        self.assertEqual(code, "retained")
        read = {"action": "events", "token": token, "id": task, "target": "windows", "after": 2}
        self.assertEqual(call(read, expected=pin), {"id": task, "target": "windows", "events": [
            {"seq": 3, "stage": "checksum_complete", "result": CHECKSUM}
        ]})
        self.assertEqual(call(dict(read, after=3))["events"], [])

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_example_dispatch_wire_receipt_survives_bridge_restart(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        p, call, pin, code = self.launch("--state-dir", directory)
        session = "fixture-session-002"
        start = {"action": "session_example_start", "id": str(uuid.uuid4()), "session_id": session}
        self.assertEqual(call(start), {"error": "not_paired"})
        start["token"] = call({"action": "pair", "code": code})["token"]
        first = call(start)
        receipt = first["session_example_receipt"]
        self.assertEqual((receipt["id"], receipt["session_id"], receipt["state"]),
                         (start["id"], session, "acknowledged"))
        self.assertEqual(str(uuid.UUID(receipt["simulated_turn_id"])), receipt["simulated_turn_id"])
        self.stop(p)
        _, call, next_pin, retained = self.launch("--state-dir", directory)
        self.assertEqual((next_pin, retained), (pin, "retained"))
        self.assertEqual(call(dict(start, action="session_example_receipt"), expected=pin), first)
        self.assertEqual(call(dict(start, action="session_example_output"), expected=pin),
                         {"session_example_output": {
                             "id": start["id"], "session_id": session, "state": "completed",
                             "text": "Pocket Relay simulated task completed. No Codex request was sent."}})
        self.assertEqual(call(start, expected=pin), first)

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_paired_list_accepts_empty_and_ids_only(self):
        _, call, _, code = self.launch(script=SESSION_FIXTURE)
        self.assertEqual(call({"action": "session_examples"}), {"error": "not_paired"})
        token = call({"action": "pair", "code": code})["token"]
        request = {"action": "session_examples", "token": token}
        self.assertEqual(call(dict(request, cursor="private")), {"error": "invalid_request"})
        self.assertEqual(call(request), {"session_ids": []})
        self.assertEqual(call(request), {
            "session_ids": ["fixture-session-001", "550e8400-e29b-41d4-a716-446655440000",
                            "fixture-session-002"]
        })
        self.assertEqual(call(request), {"error": "session_list_unavailable"})
        detail = {"action": "session_example_detail", "id": "fixture-session-001"}
        self.assertEqual(call(detail), {"error": "not_paired"})
        self.assertEqual(call(dict(detail, token=token)),
                         {"session_example": {"id": detail["id"], "kind": "checksum_sample"}})

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_headless_codex_list_default_disabled(self):
        _, call, _, code = self.launch()
        self.assertEqual(call({"action": "codex_sessions"}), {"error": "not_paired"})
        token = call({"action": "pair", "code": code})["token"]
        self.assertEqual(call({"action": "codex_sessions", "token": token}),
                         {"error": "codex_sessions_disabled"})

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_headless_codex_list_through_production_bridge(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        workspace = root / "workspace"
        workspace.mkdir()
        # Intentionally not executable, even on Windows. The test replaces only
        # the final process command, exercising production startup and binding.
        executable = root / "fixture.exe"
        executable.touch()
        audit = root / "provider-starts.txt"
        launcher = root / "start-test-bridge.py"
        launcher.write_text(
            "from itertools import chain, repeat\n"
            "from pathlib import Path\n"
            "import sys\n"
            f"sys.path.insert(0, {str(Path(BRIDGE).resolve().parent)!r})\n"
            "import codex_session_probe as probe\n"
            "import task_demo\n"
            "launch = probe._probe\n"
            "modes = chain(('empty', 'codex-rows'), repeat('out-of-scope'))\n"
            "def launch_fixture(argv, workspace, timeout):\n"
            f"    assert argv == {[str(executable), 'app-server', '--listen', 'stdio://']!r}\n"
            f"    assert workspace == Path({str(workspace)!r}) and timeout == 4\n"
            "    mode = next(modes)\n"
            f"    with Path({str(audit)!r}).open('a', encoding='utf-8') as log:\n"
            "        log.write(mode + '\\n')\n"
            f"    return launch([sys.executable, {str(Path(SESSION_FIXTURE).resolve())!r}, "
            "'--provider', mode], workspace, timeout)\n"
            "probe._probe = launch_fixture\n"
            "sys.exit(task_demo.main())\n",
            encoding="utf-8",
        )
        _, call, _, code = self.launch(
            "--enable-codex-session-list", "--codex-exe", str(executable),
            "--codex-workspace", str(workspace), script=str(launcher)
        )
        request = {"action": "codex_sessions"}
        with self.assertRaisesRegex(ValueError, "certificate mismatch"):
            call(request, expected="0" * 64)
        self.assertEqual(call(request), {"error": "not_paired"})
        token = call({"action": "pair", "code": code})["token"]
        request["token"] = token
        self.assertEqual(call(dict(request, workspace="other")), {"error": "invalid_request"})
        self.assertFalse(audit.exists(), "Neither startup nor rejected requests may start Codex")
        self.assertEqual(call(request), {"session_ids": []})
        self.assertEqual(call(request), {"session_ids": ["codex_fixture_a", "codex_fixture_b"]})
        self.assertEqual(call(request), {"error": "codex_sessions_unavailable"})
        self.assertEqual(audit.read_text(encoding="utf-8").splitlines(),
                         ["empty", "codex-rows", "out-of-scope"])
        for target in ("windows", "linux"):
            self.assertEqual(call({"action": "recent_receipts", "token": token, "target": target}),
                             {"target": target, "receipts": []})

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_inflight_tls_drop_and_reopen_read_original_task(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = Path(directory) / "recovery.txt"
            _, call, _, code = self.launch("--recovery-audit", str(audit), script=SESSION_FIXTURE)
            token = call({"action": "pair", "code": code})["token"]
            task = str(uuid.uuid4())
            start = {"action": "start", "token": token, "target": "windows", "id": task}
            self.assertEqual(call(start), {"id": task, "target": "windows"})
            read = {"action": "events", "token": token, "id": task, "after": 0}
            self.assertEqual(call(read)["events"], [{"seq": 1, "stage": "queued"}])
            for _ in range(2):
                with self.assertRaises(json.JSONDecodeError):
                    call(dict(read, after=1))
            self.assertEqual(call(dict(read, token="0" * 64)), {"error": "not_paired"})
            self.assertEqual(call(dict(read, id=str(uuid.uuid4()))), {"error": "unknown_task"})
            self.assertEqual(audit.read_text().splitlines(), [f"start {task}", f"drop {task}"])
            self.assertEqual(call(read)["events"], [
                {"seq": 1, "stage": "queued"},
                {"seq": 2, "stage": "working"},
                {"seq": 3, "stage": "finished"},
            ])
            self.assertEqual(call(dict(read, after=3))["events"], [])
            self.assertEqual(audit.read_text().splitlines(),
                             [f"start {task}", f"drop {task}", f"resume {task}"])

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_simulator_fixture_can_publish_completion_before_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = Path(directory) / "example-audit.txt"
            expected_file = Path(directory) / "expected-reply.txt"
            _, call, _, code = self.launch("--recovery-audit", str(audit),
                                           "--example-output-file", str(expected_file),
                                           "--delay-example-preview", script=SESSION_FIXTURE)
            expected = expected_file.read_text(encoding="ascii")
            self.assertRegex(expected, r"\APOCKET_RELAY_FIXTURE_REPLY_[0-9a-f]{32}\Z")
            token = call({"action": "pair", "code": code})["token"]
            options = {"token": token, "id": str(uuid.uuid4()), "session_id": "fixture-session-002"}
            with self.assertRaises(json.JSONDecodeError):
                call(dict(options, action="session_example_start"))
            read = dict(options, action="session_example_receipt")
            output = dict(options, action="session_example_output")
            receipt = call(read)["session_example_receipt"]
            status = {"id": options["id"], "session_id": options["session_id"], "state": "acknowledged"}
            self.assertEqual(call(output), {"session_example_output": status})
            self.assertEqual(call(read), {"session_example_receipt": receipt})
            status["state"] = "completed"
            for _ in range(2):
                self.assertEqual(call(output), {"session_example_output": status})
            self.assertEqual(call(read), {"session_example_receipt": receipt})
            self.assertEqual(call(output), {"session_example_output": dict(status, text=expected)})
            # A duplicate client submit is rejected by the fixture's start-count check.
            with self.assertRaises(json.JSONDecodeError):
                call(dict(options, action="session_example_start"))
            self.assertEqual(call(read), {"error": "synthetic_duplicate_or_mismatched_example_dispatch"})

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_simulator_fixture_loses_submit_reply_and_recovers_same_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = Path(directory) / "example-audit.txt"
            expected_file = Path(directory) / "expected-reply.txt"
            _, call, _, code = self.launch("--recovery-audit", str(audit),
                                           "--example-output-file", str(expected_file), script=SESSION_FIXTURE)
            expected = expected_file.read_text(encoding="ascii")
            self.assertRegex(expected, r"\APOCKET_RELAY_FIXTURE_REPLY_[0-9a-f]{32}\Z")
            other_file = Path(directory) / "other-reply.txt"
            self.launch("--recovery-audit", str(Path(directory) / "other-audit.txt"),
                        "--example-output-file", str(other_file), script=SESSION_FIXTURE)
            other = other_file.read_text(encoding="ascii")
            self.assertRegex(other, r"\APOCKET_RELAY_FIXTURE_REPLY_[0-9a-f]{32}\Z")
            self.assertNotEqual(expected, other)
            token = call({"action": "pair", "code": code})["token"]
            listing = {"action": "session_examples", "token": token}
            self.assertEqual(call(listing), {"session_ids": []})
            session = "fixture-session-002"
            self.assertIn(session, call(listing)["session_ids"])
            self.assertEqual(call(listing), {"error": "session_list_unavailable"})
            self.assertIn(session, call(listing)["session_ids"])
            self.assertEqual(call(listing), {"error": "session_list_unavailable"})
            request_id = str(uuid.uuid4())
            options = {"token": token, "id": request_id, "session_id": session}
            read = dict(options, action="session_example_receipt")
            self.assertEqual(call(read), {"error": "unknown_example_receipt"})
            self.assertFalse(audit.exists())
            with self.assertRaises(json.JSONDecodeError):
                call(dict(options, action="session_example_start"))
            receipt = call(read)["session_example_receipt"]
            self.assertEqual(receipt["id"], request_id)
            self.assertEqual(receipt["session_id"], session)
            self.assertEqual(receipt["state"], "acknowledged")
            self.assertEqual(str(uuid.UUID(receipt["simulated_turn_id"])),
                             receipt["simulated_turn_id"])
            read_output = dict(options, action="session_example_output")
            not_done = {"id": request_id, "session_id": session, "state": "acknowledged"}
            self.assertEqual(call(read_output), {"session_example_output": not_done})
            self.assertEqual(call(read_output), {"session_example_output": not_done})
            self.assertEqual(call(read), {"session_example_receipt": receipt})
            done = dict(not_done, state="completed", text=expected)
            self.assertNotIn(request_id.replace("-", ""), expected)
            self.assertNotIn(receipt["simulated_turn_id"].replace("-", ""), expected)
            self.assertEqual(call(read_output), {"session_example_output": done})
            self.assertEqual(call(read_output), {"session_example_output": done})
            # A replay of the same ID is normally idempotent. The CI fixture
            # nevertheless rejects its subsequent read so a UI replay is visible.
            with self.assertRaises(json.JSONDecodeError):
                call(dict(options, action="session_example_start"))
            self.assertEqual(call(read), {"error": "synthetic_duplicate_or_mismatched_example_dispatch"})
            self.assertEqual(call(read_output), {"error": "synthetic_duplicate_or_mismatched_example_dispatch"})
            self.assertFalse(audit.exists(), "Example actions must not change the legacy audit")

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL not installed")
    def test_encrypted_reconnect_and_certificate_mismatch(self):
        _, call, pin, code = self.launch()
        with self.assertRaisesRegex(ValueError, "certificate mismatch"):
            call({"action": "pair", "code": code}, expected="0" * 64)
        self.assertEqual(call({"action": "session_examples"}), {"error": "not_paired"})
        token = call({"action": "pair", "code": code})["token"]
        self.assertEqual(call({"action": "session_examples", "token": token}),
                         {"session_ids": ["fixture-session-001", "fixture-session-002"]})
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
