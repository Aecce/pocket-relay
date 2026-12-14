from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from task_demo import Demo, FixtureScope


class FixtureConfirmTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "bridge.sqlite3"
        self.read = Mock(return_value={"workspace": "workspace-a", "session_id": "session-a"})
        self.callback = Mock()
        self.bridge = self.open()
        self.token = self.pair()
        self.bind()

    def open(self, **kwargs):
        bridge = Demo(db_path=self.path, read_fixture_metadata=self.read,
                      confirm_fixture=self.callback, **kwargs)
        self.addCleanup(bridge.db.close)
        return bridge

    def pair(self):
        return self.bridge.handle({"action": "pair", "code": self.bridge.code})["token"]

    def bind(self):
        self.bridge.fixture_scope = FixtureScope(self.bridge.token_digest, "workspace-a", "session-a")

    def confirm(self, **overrides):
        return self.bridge.handle({"action": "fixture_confirm", "token": self.token,
                                   "session_id": "session-a",
                                   "id": "d89088db-8b33-497c-ac57-d52b68edfff7", **overrides})

    def test_disabled_and_rejects_extra_fields(self):
        self.bridge.confirm_fixture = None
        self.assertEqual(self.confirm(), {"error": "invalid_request"})
        self.bridge.confirm_fixture = self.callback
        self.assertEqual(self.confirm(prompt="x"), {"error": "invalid_request"})
        self.assertEqual(self.confirm(id="bad"), {"error": "invalid_id"})
        self.read.assert_not_called()
        self.callback.assert_not_called()

    def test_confirmation_rechecks_changed_metadata(self):
        self.assertEqual(self.bridge.handle({"action": "fixture_scope_check", "token": self.token,
                                             "session_id": "session-a"}), {"fixture_eligible": True})
        self.read.return_value = {"workspace": "changed", "session_id": "session-a"}
        self.assertEqual(self.confirm(), {"error": "fixture_scope_denied"})
        self.assertEqual(self.bridge.db.execute("SELECT count(*) FROM scoped_fixture_receipts").fetchone(), (0,))
        self.callback.assert_not_called()

    def test_commit_precedes_callback_and_replay_after_reopen(self):
        def check_reserved():
            old = self.bridge
            try:
                self.bridge = self.open()
                self.bind()
                self.assertEqual(self.confirm(), {"fixture_state": "unconfirmed"})
            finally:
                self.bridge = old
        self.callback.side_effect = check_reserved
        self.assertEqual(self.confirm(), {"fixture_state": "complete"})
        self.bridge = self.open()
        self.bind()
        self.assertEqual(self.confirm(), {"fixture_state": "complete"})
        self.callback.assert_called_once_with()

    def test_interrupted_dispatch_is_not_repeated(self):
        self.callback.side_effect = RuntimeError("interrupted")
        self.assertEqual(self.confirm(), {"fixture_state": "unconfirmed"})
        self.bridge = self.open()
        self.bind()
        self.assertEqual(self.confirm(), {"fixture_state": "unconfirmed"})
        self.callback.assert_called_once_with()

    def test_repair_cannot_read_or_reuse_other_devices_reservation(self):
        self.assertEqual(self.confirm(), {"fixture_state": "complete"})
        self.bridge = self.open(re_pair=True)
        self.assertEqual(self.confirm(), {"error": "not_paired"})
        self.token = self.pair()
        self.bind()
        self.assertEqual(self.confirm(), {"error": "fixture_scope_denied"})
        self.callback.assert_called_once_with()
