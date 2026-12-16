"""Validate a focused XCTest result and the disposable bridge action ledger."""
import json
from pathlib import Path
import re
import sys
import time
import uuid

def validate_before_close(before):
    if len(before) < 4 or before[:2] != ["original pair", "original start"]:
        raise ValueError("Original pairing and task did not begin exactly once")
    if before[-2:] != ["moved health", "moved events"]:
        raise ValueError("New address was not checked before original port closed")
    middle = before[2:-2]
    try:
        stale = middle.index("stale health")
    except ValueError:
        raise ValueError("Missing check against the older database") from None
    if middle[stale:stale+2] != ["stale health", "stale events"]:
        raise ValueError("Older database was not checked for the exact task")
    for reads in (middle[:stale], middle[stale+2:]):
        if not reads or any(action != "original events" for action in reads):
            raise ValueError("Original task was not read both before and after stale-address rejection")


def wait_for(probe, seconds, error):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        value = probe()
        if value:
            return value
        time.sleep(.05)
    raise ValueError(error)

def watch(work, app_data):
    nonce = (work / "nonce").read_text()
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise ValueError("Invalid generated test nonce")
    control = work / "control"
    stem = "pocket-relay-address-" + nonce

    def ui_marker():
        hits = list(app_data.glob(f"*/tmp/{stem}.close"))
        if len(hits) > 1:
            raise ValueError("Multiple simulators signaled close")
        return hits[0] if hits and hits[0].is_file() else None

    marker = wait_for(ui_marker, 240, "No close request from simulator")
    task_id = marker.read_text(encoding="ascii")
    if str(uuid.UUID(task_id)) != task_id:
        raise ValueError("Invalid synthetic task ID")
    before = (control / "actions").read_text(encoding="ascii")
    validate_before_close(before.splitlines())
    (work / "before-close").write_text(before, encoding="ascii")
    (work / "task-id").write_text(task_id, encoding="ascii")
    (work / "verified-path").write_text(str(marker.with_suffix(".verified")))
    (control / "close-original").touch(exist_ok=False)
    wait_for((control / "original-closed").is_file, 5, "Old listener did not close")
    pending = marker.with_suffix(".writing")
    pending.write_text(task_id, encoding="ascii")
    pending.replace(marker.with_suffix(".closed"))

def validate(summary, log, before, after, closed, verified):
    expected = {"totalTestCount": 1, "passedTests": 1, "failedTests": 0, "skippedTests": 0}
    if any(summary.get(k) != v for k, v in expected.items()):
        raise ValueError("Expected one simulator pass and no skips")
    if not re.search(r"(?m)^Test Case '-\[[^ ]+ testPairedAddressMigrationPreservesOriginalTask\]' passed\b", log):
        raise ValueError("Named address migration test did not pass")
    if str(uuid.UUID(closed)) != closed or closed != verified:
        raise ValueError("Original task ID did not survive provider-address cutover")
    validate_before_close(before)
    if not after or any(action != "moved events" for action in after):
        raise ValueError("Relaunch did not only read on the new verified port")

if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "watch":
        watch(*map(Path, sys.argv[2:]))
        raise SystemExit(0)
    summary, log, before, full, closed, verified = [Path(v) for v in sys.argv[1:]]
    prior = before.read_text().splitlines()
    ledger = full.read_text().splitlines()
    if ledger[:len(prior)] != prior:
        raise SystemExit("Fixture audit changed after old port closed")
    validate(json.loads(summary.read_text()), log.read_text(), prior, ledger[len(prior):],
             closed.read_text(), verified.read_text())
    print("Verified original task reopened on the new port after wrong pin and stale database rejection and old port closure; no re-pair or restart of the task.")
