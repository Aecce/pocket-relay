"""Synthetic contract tests against the bridge request handler; no sockets or CLI."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from task_demo import Demo, FixtureScope


class FixtureScopeGateTests(unittest.TestCase):
    def setUp(self):
        self.reader = Mock(return_value={"workspace": "workspace-a", "session_id": "session-a"})
        self.bridge = Demo(read_fixture_metadata=self.reader)
        self.addCleanup(self.bridge.db.close)
        self.token = self.pair(self.bridge)
        self.scope = FixtureScope(self.bridge.token_digest, "workspace-a", "session-a")

    @staticmethod
    def pair(bridge):
        return bridge.handle({"action": "pair", "code": bridge.code})["token"]

    @staticmethod
    def request(token, **overrides):
        return {"action": "fixture_scope_check", "token": token, "session_id": "session-a", **overrides}

    def test_disabled_even_when_a_reader_exists(self):
        self.assertEqual(self.bridge.handle(self.request(self.token)), {"error": "invalid_request"})
        self.reader.assert_not_called()

    def test_auth_before_scope_check(self):
        self.bridge.fixture_scope = self.scope
        self.assertEqual(self.bridge.handle(self.request("a" * 64)), {"error": "not_paired"})
        self.reader.assert_not_called()

    def test_extra_fields_and_other_sessions_do_not_query_reader(self):
        self.bridge.fixture_scope = self.scope
        for key in ("workspace", "cwd", "command", "argv", "prompt", "owner"):
            with self.subTest(key=key):
                self.assertEqual(self.bridge.handle(self.request(self.token, **{key: "x"})),
                                 {"error": "invalid_request"})
        for session_id in ("session-b", None, []):
            with self.subTest(session_id=session_id):
                self.assertEqual(self.bridge.handle(self.request(self.token, session_id=session_id)),
                                 {"fixture_eligible": False})
        self.reader.assert_not_called()

    def test_response_mismatch_or_failure_denies_without_detail(self):
        self.bridge.fixture_scope = self.scope
        for bad in ({"workspace": "workspace-b", "session_id": "session-a"},
                    {"workspace": "workspace-a", "session_id": "session-b"},
                    {"workspace": "workspace-a", "session_id": "session-a", "body": "redacted"}):
            with self.subTest(bad=bad):
                self.reader.return_value = bad
                self.assertEqual(self.bridge.handle(self.request(self.token)), {"fixture_eligible": False})
        self.reader.side_effect = OSError("internal detail")
        self.assertEqual(self.bridge.handle(self.request(self.token)), {"fixture_eligible": False})

    def test_exact_scope_passes_without_starting_task(self):
        self.bridge.fixture_scope = self.scope
        self.bridge.dispatch_example = Mock(side_effect=AssertionError("unexpected dispatch"))
        self.assertEqual(self.bridge.handle(self.request(self.token)), {"fixture_eligible": True})
        self.reader.assert_called_once_with("workspace-a", "session-a")
        self.bridge.dispatch_example.assert_not_called()
        self.assertEqual(self.bridge.db.execute("SELECT count(*) FROM example_dispatches").fetchone(), (0,))

    def test_repair_does_not_transfer_old_scope(self):
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "fixture.sqlite3"
            first = None
            second = None
            try:
                first = Demo(db_path=db_path)
                old_token = self.pair(first)
                old_scope = FixtureScope(first.token_digest, "workspace-a", "session-a")
                first.db.close()
                first = None
                second = Demo(db_path=db_path, re_pair=True, fixture_scope=old_scope,
                              read_fixture_metadata=self.reader)
                new_token = self.pair(second)
                self.assertEqual(second.handle(self.request(old_token)), {"error": "not_paired"})
                self.assertEqual(second.handle(self.request(new_token)), {"fixture_eligible": False})
                self.reader.assert_not_called()
            finally:
                if first is not None:
                    first.db.close()
                if second is not None:
                    second.db.close()


if __name__ == "__main__":
    unittest.main()
