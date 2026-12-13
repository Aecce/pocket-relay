"""Opt-in local Codex app-server probe. Not exposed on the Pocket Relay LAN port.

On a personal test machine, with an explicitly selected Codex executable:
  python bridge/codex_session_probe.py --codex-exe PATH --workspace DIRECTORY

Only initializes and lists saved session IDs for the given workspace. Does not
start or resume a session, send a prompt, or approve anything. The official
app-server uses its own existing configuration; this probe handles no login.
"""
import argparse
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import uuid

MAX_LINE = 1024 * 1024
MAX_FRAMES = 128
PAGE_SIZE = 10


class ProbeError(Exception):
    """Safe local diagnostic; never includes provider payloads or stderr."""


def _send(pipe, message):
    pipe.write(json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n")
    pipe.flush()


def _reply(pipe, request_id, *, operation="initialize or list"):
    for _ in range(MAX_FRAMES):
        line = pipe.readline(MAX_LINE + 1)
        if not line:
            raise ProbeError("Codex closed stdout before replying")
        if len(line) > MAX_LINE or not line.endswith(b"\n"):
            raise ProbeError("Invalid Codex frame length")
        try:
            frame = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            raise ProbeError("Invalid Codex JSON") from None
        if not isinstance(frame, dict):
            raise ProbeError("Invalid Codex response")
        if "method" in frame:
            if "id" in frame:
                raise ProbeError("Unexpected server request; no action approved")
            continue
        if type(frame.get("id")) is not int or frame["id"] != request_id:
            raise ProbeError("Unexpected Codex response ID")
        if "error" in frame:
            raise ProbeError(f"Codex rejected the {operation} request")
        result = frame.get("result")
        if not isinstance(result, dict):
            raise ProbeError("Missing Codex result")
        return result
    raise ProbeError("Too many Codex frames before reply")


def _turn_uuid(value):
    try:
        return isinstance(value, str) and len(value) == 36 and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _read_fixture_turn(pipe, thread_id, request_id):
    """Strict single-message smoke test. The caller bounds the read time."""
    return _parse_fixture_turn(pipe, thread_id, request_id, phased=False)


def _read_phased_fixture_turn(pipe, thread_id, request_id):
    """Read a simulated completed turn; None means no unambiguous preview.

    This is a read-only fixture path, not a live adapter or retry signal.
    """
    return _parse_fixture_turn(pipe, thread_id, request_id, phased=True)


def _parse_fixture_turn(pipe, thread_id, request_id, *, phased):
    if not _turn_uuid(thread_id) or type(request_id) is not int:
        raise ProbeError("Invalid fixture turn scope")
    ack = done = first_message = first_final = item_turn = None
    count = final_count = 0
    unknown_phase = False
    for _ in range(MAX_FRAMES):
        line = pipe.readline(MAX_LINE + 1)
        if not line or len(line) > MAX_LINE or not line.endswith(b"\n"):
            raise ProbeError("Invalid or missing fixture turn frame")
        try:
            frame = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            raise ProbeError("Invalid fixture turn JSON") from None
        if not isinstance(frame, dict):
            raise ProbeError("Invalid fixture turn response")
        method = frame.get("method")
        if "id" in frame:
            if "method" in frame:
                raise ProbeError("Unexpected server request; no action approved")
            if type(frame["id"]) is not int or frame["id"] != request_id or ack is not None or "error" in frame:
                raise ProbeError("Invalid fixture turn acknowledgement")
            result = frame.get("result")
            turn = result.get("turn") if isinstance(result, dict) else None
            ack = turn.get("id") if isinstance(turn, dict) else None
            if not _turn_uuid(ack):
                raise ProbeError("Invalid acknowledged fixture turn ID")
        elif method in ("item/completed", "turn/completed"):
            params = frame.get("params")
            if not isinstance(params, dict):
                raise ProbeError("Invalid fixture notification")
            if params.get("threadId") != thread_id:
                continue
            if method == "item/completed":
                item = params.get("item")
                if not isinstance(item, dict):
                    raise ProbeError("Invalid fixture message")
                if item.get("type") != "agentMessage":
                    continue
                turn_id, body = params.get("turnId"), item.get("text")
                if (done is not None or not _turn_uuid(turn_id) or not isinstance(body, str)
                        or (item_turn is not None and turn_id != item_turn)
                        or (not phased and count)):
                    raise ProbeError("Invalid or duplicate fixture assistant message")
                item_turn = turn_id
                count += 1
                phase = item.get("phase")
                if count == 1 and (not phased or phase is None):
                    first_message = body
                if phased:
                    if phase == "final_answer":
                        final_count += 1
                        if final_count == 1:
                            first_final = body
                    elif phase not in (None, "commentary", "partial_answer"):
                        unknown_phase = True
            else:
                turn = params.get("turn")
                if (done is not None or not isinstance(turn, dict) or not _turn_uuid(turn.get("id"))
                        or turn.get("status") != "completed"):
                    raise ProbeError("Invalid fixture completion")
                done = turn["id"]
        if ack is not None and done is not None:
            if ack != done or (count and item_turn != ack) or (not phased and count != 1):
                raise ProbeError("Fixture turn or message did not match")
            if not phased:
                return ack, first_message
            if unknown_phase:
                return ack, None
            if final_count == 1:
                return ack, first_final or None
            return ack, (first_message or None) if count == 1 else None
    raise ProbeError("Fixture turn exceeded frame budget")


def _initialize(proc):
    _send(proc.stdin, {"id": 1, "method": "initialize", "params": {
        "clientInfo": {"name": "pocket_relay", "title": "Pocket Relay", "version": "0.8.0"}
    }})
    _reply(proc.stdout, 1)
    _send(proc.stdin, {"method": "initialized"})


def _exchange(proc, workspace):
    _initialize(proc)
    _send(proc.stdin, {"id": 2, "method": "thread/list", "params": {
        "cwd": str(workspace), "currentAccountOnly": True, "archived": False, "limit": PAGE_SIZE
    }})
    result = _reply(proc.stdout, 2)
    rows = result.get("data")
    if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
        raise ProbeError("Invalid Codex session list")
    session_ids = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("cwd"), str):
            raise ProbeError("Invalid Codex session metadata")
        folder = row["cwd"]
        if not os.path.isabs(folder) or os.path.normcase(os.path.normpath(folder)) != os.path.normcase(str(workspace)):
            raise ProbeError("Codex returned a session outside the requested workspace")
        sid = row.get("id")
        if not isinstance(sid, str) or not sid or len(sid) > 128 or not all(
            c.isascii() and (c.isalnum() or c in "-_") for c in sid
        ) or sid in session_ids:
            raise ProbeError("Invalid Codex session ID")
        session_ids.append(sid)
    return session_ids


def _empty_thread_exchange(proc, workspace):
    """Tested against a stand-in only. Not reachable from the CLI or LAN bridge."""
    _initialize(proc)
    _send(proc.stdin, {"id": 2, "method": "thread/start", "params": {
        "cwd": str(workspace), "sandbox": "read-only", "ephemeral": True
    }})
    result = _reply(proc.stdout, 2, operation="empty session")
    thread = result.get("thread")
    if (not isinstance(thread, dict) or thread.get("ephemeral") is not True
            or thread.get("turns") != [] or thread.get("path") is not None):
        raise ProbeError("Expected a fresh empty ephemeral Codex session")
    folder = thread.get("cwd")
    if (not isinstance(folder, str) or not os.path.isabs(folder)
            or os.path.normcase(os.path.normpath(folder)) != os.path.normcase(str(workspace))):
        raise ProbeError("Codex returned a session outside the requested workspace")
    thread_id = thread.get("id")
    try:
        valid = isinstance(thread_id, str) and len(thread_id) == 36 and str(uuid.UUID(thread_id)) == thread_id
    except ValueError:
        valid = False
    if not valid:
        raise ProbeError("Invalid Codex session ID")
    return thread_id


def _verify_loaded_empty_thread(proc, thread_id):
    """Checks the same clean, still-live worker; never resumes stored history."""
    _send(proc.stdin, {"id": 3, "method": "thread/loaded/list", "params": {"limit": 2}})
    loaded = _reply(proc.stdout, 3, operation="loaded session list")
    if loaded.get("data") != [thread_id] or loaded.get("nextCursor") is not None:
        raise ProbeError("The isolated worker did not return exactly the original live session")
    return thread_id


def _create_and_verify_empty_thread(proc, workspace):
    """Private protocol-check sequence, not a LAN or command-line entry point."""
    thread_id = _empty_thread_exchange(proc, workspace)
    return _verify_loaded_empty_thread(proc, thread_id)


def _probe(argv, workspace, timeout=8, *, exchange_fn=_exchange, env=None):
    try:
        proc = subprocess.Popen(argv, cwd=workspace, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False, env=env)
    except OSError:
        raise ProbeError("Could not start the selected Codex executable") from None
    outcome = Queue(maxsize=1)

    def exchange():
        try:
            outcome.put(exchange_fn(proc, workspace))
        except ProbeError as exc:
            outcome.put(exc)
        except (OSError, ValueError):
            outcome.put(ProbeError("Codex pipe failed"))

    worker = Thread(target=exchange, daemon=True)
    worker.start()
    try:
        try:
            result = outcome.get(timeout=timeout)
        except Empty:
            raise ProbeError("Codex probe timed out") from None
        if isinstance(result, ProbeError):
            raise result
        return result
    finally:
        # Own only this process. Do not contact or stop other Codex instances.
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        worker.join(timeout=1)
        if not worker.is_alive():
            proc.stdin.close()
            proc.stdout.close()


def _probe_fresh_empty_thread(argv, timeout=8):
    """Private check for a trusted worker in an independently offline test host.

    Uses fresh workspace/profile directories and a minimal environment. This
    is not a network sandbox or a general-purpose credential-isolation boundary.
    No turn is sent and this helper is not exposed through the LAN or CLI.
    """
    env = {"PATH": os.defpath}
    if os.name == "nt":
        system_root = os.environ.get("SystemRoot")
        if not system_root or not Path(system_root).is_absolute():
            raise ProbeError("Windows system directory is unavailable")
        env = {"SystemRoot": system_root, "WINDIR": system_root,
               "PATH": str(Path(system_root) / "System32")}

    with TemporaryDirectory(prefix="pocket-relay-empty-") as root:
        base = Path(root).resolve()
        # Windows and Unix select different home/profile/cache directories.
        for subdir, keys in (
            ("home", ("HOME", "USERPROFILE")),
            ("codex", ("CODEX_HOME",)),
            ("config", ("XDG_CONFIG_HOME", "APPDATA")),
            ("cache", ("XDG_CACHE_HOME", "LOCALAPPDATA")),
            ("data", ("XDG_DATA_HOME",)),
            ("state", ("XDG_STATE_HOME",)),
            ("temp", ("TEMP", "TMP", "TMPDIR")),
        ):
            folder = base / subdir
            folder.mkdir()
            env.update({key: str(folder) for key in keys})
        workspace = base / "workspace"
        workspace.mkdir()
        return _probe(argv, workspace, timeout, exchange_fn=_create_and_verify_empty_thread, env=env)


def list_saved_session_ids(codex_exe, workspace, timeout=8):
    exe = Path(codex_exe).resolve(strict=True)
    folder = Path(workspace).resolve(strict=True)
    if not exe.is_file() or (os.name == "nt" and exe.suffix.lower() != ".exe"):
        raise ProbeError("Choose a Codex executable file (.exe on Windows)")
    if not folder.is_dir():
        raise ProbeError("Choose an existing workspace directory")
    return _probe([str(exe), "app-server", "--listen", "stdio://"], folder, timeout)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--codex-exe", required=True)
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args()
    try:
        session_ids = list_saved_session_ids(args.codex_exe, args.workspace)
    except ProbeError as exc:
        parser.exit(1, f"{exc}\n")
    except (OSError, RuntimeError):
        parser.exit(1, "Cannot resolve the selected executable or workspace\n")
    print(json.dumps({"sessionIds": session_ids}))


if __name__ == "__main__":
    main()
