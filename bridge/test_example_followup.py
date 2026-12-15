from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
import uuid

from task_demo import CompletedExample, Demo, DISPATCH_EXAMPLE


def fresh_id():
    return str(uuid.uuid4())


class ExampleFollowupTests(unittest.TestCase):
    def test_incomplete_or_other_device_parent_cannot_dispatch(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "session.sqlite3"
            completed, incomplete, child = fresh_id(), fresh_id(), fresh_id()
            first = Mock(side_effect=[CompletedExample(fresh_id(), "stored"), fresh_id()])
            followup = Mock()
            bridge = Demo(db_path=path, dispatch_example=first, followup_example=followup)
            token = bridge.handle({"action": "pair", "code": bridge.code})["token"]
            start = {"action": "session_example_start", "token": token, "session_id": DISPATCH_EXAMPLE}
            again = {**start, "action": "session_example_followup", "id": child}
            try:
                for request_id in (completed, incomplete):
                    reply = bridge.handle({**start, "id": request_id})
                    self.assertIn("session_example_receipt", reply)
                self.assertEqual(bridge.handle({**again, "parent_id": incomplete}),
                                 {"error": "unknown_example_receipt"})
            finally:
                bridge.db.close()
            bridge = Demo(db_path=path, re_pair=True, followup_example=followup)
            try:
                self.assertEqual(bridge.handle({**again, "parent_id": completed}),
                                 {"error": "not_paired"})
                new_token = bridge.handle({"action": "pair", "code": bridge.code})["token"]
                self.assertEqual(bridge.handle({**again, "parent_id": completed, "token": new_token}),
                                 {"error": "unknown_example_receipt"})
                self.assertEqual(bridge.db.execute("SELECT COUNT(*) FROM example_dispatches").fetchone(), (2,))
            finally:
                bridge.db.close()
            followup.assert_not_called()

    def test_followup_reads_the_saved_parent_after_restart(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "session.sqlite3"
            parent, child = fresh_id(), fresh_id()
            first_turn, second_turn, nonce = fresh_id(), fresh_id(), fresh_id()
            first = Mock(return_value=CompletedExample(first_turn, nonce))
            followup = Mock(side_effect=lambda _session, _request, turn, content:
                            CompletedExample(second_turn, f"{turn}:{content}"))
            bridge = Demo(db_path=path, dispatch_example=first)
            token = bridge.handle({"action": "pair", "code": bridge.code})["token"]

            def request(action, request_id, **changes):
                return bridge.handle({"action": "session_example_" + action,
                                      "token": token, "id": request_id,
                                      "session_id": DISPATCH_EXAMPLE} | changes)

            try:
                self.assertEqual(request("followup", child, parent_id=parent), {"error": "invalid_request"})
                self.assertEqual(request("start", parent)["session_example_receipt"]["simulated_turn_id"], first_turn)
            finally:
                bridge.db.close()
            bridge = Demo(db_path=path, dispatch_example=first, followup_example=followup)
            try:
                self.assertEqual(request("output", parent)["session_example_output"]["text"], nonce)
                followup.assert_not_called()
                self.assertEqual(request("followup", child, parent_id=fresh_id()),
                                 {"error": "unknown_example_receipt"})
                self.assertEqual(request("followup", child, parent_id=parent, session_id="fixture-session-001"),
                                 {"error": "unknown_session_example"})
                self.assertEqual(request("followup", child, parent_id=parent, history=nonce),
                                 {"error": "invalid_request"})
                result = request("followup", child, parent_id=parent)
                self.assertEqual(result["session_example_receipt"],
                                 {"id": child, "session_id": DISPATCH_EXAMPLE, "state": "acknowledged",
                                  "simulated_turn_id": second_turn})
                self.assertEqual(request("followup", child, parent_id=parent), result)
                self.assertEqual(request("start", child), {"error": "unknown_example_receipt"})
                self.assertEqual(request("followup", child, parent_id=fresh_id()),
                                 {"error": "unknown_example_receipt"})
                self.assertEqual(request("output", child)["session_example_output"]["text"], f"{first_turn}:{nonce}")
                self.assertEqual(request("output", parent)["session_example_output"]["text"], nonce)
                self.assertEqual(bridge.db.execute("SELECT COUNT(*) FROM example_dispatches").fetchone(), (2,))
            finally:
                bridge.db.close()
            first.assert_called_once_with(DISPATCH_EXAMPLE, parent)
            followup.assert_called_once_with(DISPATCH_EXAMPLE, child, first_turn, nonce)


if __name__ == "__main__":
    unittest.main()
