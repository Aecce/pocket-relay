"""Exercise the bounded turn reader over pipes with a fixed local Python peer."""
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from codex_session_probe import ProbeError, _probe, _read_phased_fixture_turn


PEER = r"""
import json
import sys
import time
from pathlib import Path

mode, thread, turn, other = sys.argv[1:]

def emit(frame):
    print(json.dumps(frame), flush=True)

def message(scope, phase, text):
    emit({"method": "item/completed", "params": {
        "threadId": scope, "turnId": turn,
        "item": {"type": "agentMessage", "phase": phase, "text": text},
    }})

emit({"id": 9, "result": {"turn": {"id": turn}}})
message(thread, "commentary", "not the reply")
message(other, "final_answer", "not this thread")
if mode == "stall":
    Path("peer-flushed-progress").touch()
    time.sleep(60)
    raise AssertionError("timed out peer should have been stopped by parent")
time.sleep(0.08)
message(thread, "final_answer", "original synthetic reply")
emit({"method": "turn/completed", "params": {
    "threadId": thread,
    "turn": {"id": other if mode == "wrong-turn" else turn, "status": "completed"},
}})
"""


class TimedTurnPipeFixtureTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.thread_id = str(uuid.uuid4())
        self.turn_id = str(uuid.uuid4())
        self.foreign_id = str(uuid.uuid4())

    def run_fixture(self, mode, timeout=8):
        processes = []

        def exchange_on_pipe(proc, _workspace):
            processes.append(proc)
            return _read_phased_fixture_turn(proc.stdout, self.thread_id, 9)

        try:
            return _probe([sys.executable, "-I", "-u", "-c", PEER, mode, self.thread_id,
                           self.turn_id, self.foreign_id],
                          self.workspace, timeout=timeout, exchange_fn=exchange_on_pipe)
        finally:
            self.assertEqual(len(processes), 1)
            proc = processes[0]
            self.assertIsNotNone(proc.poll())
            self.assertTrue(proc.stdin.closed)
            self.assertTrue(proc.stdout.closed)

    def test_delayed_final_belongs_to_the_acknowledged_turn(self):
        self.assertEqual(self.run_fixture("valid"), (self.turn_id, "original synthetic reply"))

    def test_wrong_completion_cannot_validate_the_reply(self):
        with self.assertRaisesRegex(ProbeError, "did not match"):
            self.run_fixture("wrong-turn")

    def test_ack_and_progress_without_completion_time_out_and_reap_peer(self):
        with self.assertRaisesRegex(ProbeError, "timed out"):
            self.run_fixture("stall", timeout=3)
        self.assertTrue((self.workspace / "peer-flushed-progress").is_file())
