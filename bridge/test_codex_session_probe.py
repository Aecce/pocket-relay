import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

from codex_session_probe import (
    ProbeError, _create_and_verify_empty_thread, _empty_thread_exchange, _probe,
    _probe_fresh_empty_thread, _verify_loaded_empty_thread, list_saved_session_ids,
)


FAKE = r"""
import json, pathlib, sys, time
def read():
    return json.loads(sys.stdin.readline())
def send(frame):
    print(json.dumps(frame), flush=True)
mode = sys.argv[1]
first = read()
assert first["method"] == "initialize" and first["id"] == 1
assert first["params"]["clientInfo"]["name"] == "pocket_relay"
if mode == "slow":
    time.sleep(15)
if mode == "bad-json":
    print("not json", flush=True)
    sys.exit(0)
if mode == "approval":
    send({"id": 88, "method": "item/commandExecution/requestApproval"})
    sys.exit(0)
send({"id": 1, "result": {"userAgent": "fixture"}})
assert read() == {"method": "initialized"}
request = read()
if mode == "live-clean":
    import os
    root = pathlib.Path.cwd().parent
    for key in ("HOME", "USERPROFILE", "CODEX_HOME", "APPDATA", "LOCALAPPDATA", "TEMP"):
        path = pathlib.Path(os.environ[key])
        assert path.parent == root and path.is_dir() and not list(path.iterdir()), key
    assert not list(pathlib.Path.cwd().iterdir())
    assert not any(key in os.environ for key in (
        "OPENAI_API_KEY", "CODEX_API_KEY", "HTTP_PROXY", "HTTPS_PROXY", "POCKET_RELAY_TEST_SENTINEL"
    ))
    pathlib.Path(sys.argv[3]).write_text(str(root), encoding="utf-8")
if mode.startswith("live-"):
    folder = pathlib.Path.cwd()
    assert request == {"id": 2, "method": "thread/start", "params": {
        "cwd": str(folder), "sandbox": "read-only", "ephemeral": True}}
    sid = sys.argv[2]
    send({"id": 2, "result": {"thread": {
        "id": sid, "cwd": str(folder), "ephemeral": True, "turns": [], "path": None}}})
    assert read() == {"id": 3, "method": "thread/loaded/list", "params": {"limit": 2}}
    if mode == "live-stall":
        (folder / "loaded-request-received").touch()
        time.sleep(15)
        sys.exit(0)
    if mode == "live-approval":
        send({"id": 88, "method": "item/commandExecution/requestApproval"})
    else:
        send({"id": 3, "result": {"data": [sid], "nextCursor": None}})
    sys.stdin.readline()
    sys.exit(0)
assert request == {"id": 2, "method": "thread/list", "params": {
    "cwd": str(pathlib.Path.cwd()), "currentAccountOnly": True, "archived": False, "limit": 10}}
if mode == "denied":
    send({"id": 2, "error": {"code": -32602, "message": "do-not-leak-this"}})
    sys.exit(0)
if mode == "wrong-id":
    send({"id": 9, "result": {"data": []}})
    sys.exit(0)
send({"method": "account/updated", "params": {"fixture": True}})
work = pathlib.Path.cwd()
folder = str(work.parent if mode == "outside" else work)
row = {"id": "fixture-session-1", "cwd": folder, "preview": "not part of the output"}
send({"id": 2, "result": {"data": [] if mode == "empty" else [row], "nextCursor": None}})
if sys.stdin.readline():
    raise AssertionError("Unexpected additional request")
"""


class SessionProbeTests(unittest.TestCase):
    def run_fixture(self, mode, timeout=8):
        with tempfile.TemporaryDirectory() as folder:
            return _probe([sys.executable, "-u", "-c", FAKE, mode],
                          Path(folder).resolve(), timeout=timeout)

    def test_handshake_and_scoped_list_return_ids_only(self):
        self.assertEqual(self.run_fixture("ok"), ["fixture-session-1"])

    def test_empty_list_is_success(self):
        self.assertEqual(self.run_fixture("empty"), [])

    def test_invalid_json_fails(self):
        with self.assertRaisesRegex(ProbeError, "Invalid Codex JSON"):
            self.run_fixture("bad-json")

    def test_unsolicited_server_request_is_not_approved(self):
        with self.assertRaisesRegex(ProbeError, "no action approved"):
            self.run_fixture("approval")

    def test_other_workspace_is_rejected(self):
        with self.assertRaisesRegex(ProbeError, "outside the requested workspace"):
            self.run_fixture("outside")

    def test_error_details_are_not_exposed(self):
        with self.assertRaisesRegex(ProbeError, "rejected") as cm:
            self.run_fixture("denied")
        self.assertNotIn("do-not-leak-this", str(cm.exception))

    def test_wrong_response_id_fails(self):
        with self.assertRaisesRegex(ProbeError, "response ID"):
            self.run_fixture("wrong-id")

    def test_stalled_process_times_out(self):
        with self.assertRaisesRegex(ProbeError, "timed out"):
            self.run_fixture("slow", timeout=0.35)

    def test_entrypoint_uses_fixed_no_shell_arguments(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder).resolve()
            fake_exe = parent / "fixture.exe"
            fake_exe.touch()
            with patch("codex_session_probe._probe", return_value=[]) as probe:
                self.assertEqual(list_saved_session_ids(fake_exe, parent), [])
            probe.assert_called_once_with(
                [str(fake_exe), "app-server", "--listen", "stdio://"], parent, 8)


class EmptyThreadContractTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.session_id = str(uuid.uuid4())

    def peer(self, response=None, **overrides):
        thread = {"id": self.session_id, "cwd": str(self.workspace), "ephemeral": True,
                  "turns": [], "preview": "never forwarded"} | overrides
        frames = [{"id": 1, "result": {}}, response or {"id": 2, "result": {"thread": thread}}]
        return SimpleNamespace(stdin=io.BytesIO(),
                               stdout=io.BytesIO(b"".join(json.dumps(f).encode() + b"\n" for f in frames)))

    def test_only_creates_an_empty_thread_and_returns_its_id(self):
        peer = self.peer()
        self.assertEqual(_empty_thread_exchange(peer, self.workspace), self.session_id)
        sent = [json.loads(line) for line in peer.stdin.getvalue().splitlines()]
        self.assertEqual([f["method"] for f in sent], ["initialize", "initialized", "thread/start"])
        self.assertEqual(sent[-1]["params"], {"cwd": str(self.workspace), "sandbox": "read-only",
                                             "ephemeral": True})

    def test_rejects_inconsistent_response(self):
        for fields in ({"cwd": str(self.workspace.parent)}, {"ephemeral": False},
                       {"path": "unexpected-rollout"}, {"turns": [{"id": "unexpected"}]},
                       {"id": "not-a-uuid"}):
            with self.subTest(fields=fields), self.assertRaises(ProbeError):
                _empty_thread_exchange(self.peer(**fields), self.workspace)

    def test_never_replies_to_approval_or_surfaces_provider_error(self):
        approval = self.peer(response={"id": 9, "method": "item/commandExecution/requestApproval"})
        with self.assertRaisesRegex(ProbeError, "no action approved"):
            _empty_thread_exchange(approval, self.workspace)
        self.assertEqual(len(approval.stdin.getvalue().splitlines()), 3)
        error = self.peer(response={"id": 2, "error": {"code": -32603, "message": "do-not-leak-this"}})
        with self.assertRaisesRegex(ProbeError, "empty session") as cm:
            _empty_thread_exchange(error, self.workspace)
        self.assertNotIn("do-not-leak-this", str(cm.exception))


    def test_same_worker_read_contains_only_the_original_live_session(self):
        peer = self.peer()
        peer.stdout = io.BytesIO(peer.stdout.getvalue() + json.dumps({
            "id": 3, "result": {"data": [self.session_id], "nextCursor": None}
        }).encode() + b"\n")
        sid = _empty_thread_exchange(peer, self.workspace)
        self.assertEqual(_verify_loaded_empty_thread(peer, sid), sid)
        sent = [json.loads(line) for line in peer.stdin.getvalue().splitlines()]
        self.assertEqual([f["method"] for f in sent],
                         ["initialize", "initialized", "thread/start", "thread/loaded/list"])
        self.assertEqual(sent[-1]["params"], {"limit": 2})

    def test_missing_foreign_or_paginated_loaded_sessions_are_not_accepted(self):
        for payload in ({"data": []}, {"data": ["foreign"]},
                        {"data": [self.session_id, "foreign"]},
                        {"data": [self.session_id], "nextCursor": "unexpected"}):
            peer = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(
                json.dumps({"id": 3, "result": payload}).encode() + b"\n"))
            with self.subTest(payload=payload), self.assertRaisesRegex(ProbeError, "original live session"):
                _verify_loaded_empty_thread(peer, self.session_id)


class EmptyThreadSubprocessTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.session_id = str(uuid.uuid4())
        self.processes = []

    def run_fixture(self, mode, timeout=8):
        def capture_process(proc, workspace):
            self.processes.append(proc)
            return _create_and_verify_empty_thread(proc, workspace)

        try:
            return _probe([sys.executable, "-I", "-u", "-c", FAKE, mode, self.session_id],
                          self.folder, timeout=timeout, exchange_fn=capture_process)
        finally:
            self.assertEqual(len(self.processes), 1)
            proc = self.processes[0]
            self.assertIsNotNone(proc.poll())
            self.assertTrue(proc.stdin.closed)
            self.assertTrue(proc.stdout.closed)

    def test_creates_and_reads_same_id_over_real_pipes(self):
        self.assertEqual(self.run_fixture("live-ok"), self.session_id)

    def test_refuses_approval_during_live_lookup(self):
        with self.assertRaisesRegex(ProbeError, "no action approved"):
            self.run_fixture("live-approval")

    def test_stalled_reply_leaves_no_worker(self):
        with self.assertRaisesRegex(ProbeError, "timed out"):
            self.run_fixture("live-stall", timeout=3)
        self.assertTrue((self.folder / "loaded-request-received").is_file())


    def test_fresh_profile_and_workspace_are_not_inherited(self):
        marker = self.folder / "fixture-root"
        with patch.dict(os.environ, {
            "OPENAI_API_KEY": "synthetic",
            "CODEX_API_KEY": "synthetic",
            "HTTPS_PROXY": "http://fixture.invalid",
            "POCKET_RELAY_TEST_SENTINEL": "synthetic",
            "CODEX_HOME": str(self.folder),
        }):
            argv = [sys.executable, "-I", "-u", "-c", FAKE, "live-clean",
                    self.session_id, str(marker)]
            self.assertEqual(_probe_fresh_empty_thread(argv), self.session_id)
        root = Path(marker.read_text(encoding="utf-8"))
        self.assertFalse(root.exists())
        self.assertTrue(self.folder.is_dir())
