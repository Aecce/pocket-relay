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

    def test_hard_stop_windows_leave_same_unconfirmed_receipt_without_redispatch(self):
        class BridgeStopped(BaseException):
            pass

        class StopAfterCommit:
            def __init__(self, connection):
                self.connection = connection

            def __getattr__(self, name):
                return getattr(self.connection, name)

            def __enter__(self):
                self.connection.__enter__()
                return self

            def __exit__(self, *exc):
                result = self.connection.__exit__(*exc)
                if exc[0] is None:
                    raise BridgeStopped()
                return result

        for point, count in (("before_callback", 0), ("after_effect", 1)):
            with self.subTest(point=point):
                self.path = self.path.with_name(point + ".sqlite3")
                marker = self.path.with_suffix(".effects")
                self.bridge = self.open()
                self.token = self.pair()
                self.bind()

                def effect():
                    with marker.open("ab") as output:
                        output.write(b"1")
                    raise BridgeStopped()

                self.bridge.confirm_fixture = effect
                original = self.bridge.db
                if count == 0:
                    self.bridge.db = StopAfterCommit(original)
                try:
                    with self.assertRaises(BridgeStopped):
                        self.confirm()
                finally:
                    original.close()

                def effect_count():
                    return len(marker.read_bytes()) if marker.exists() else 0

                self.assertEqual(effect_count(), count)
                self.bridge = self.open()
                self.bind()
                self.bridge.confirm_fixture = effect
                self.assertEqual(self.confirm(), {"fixture_state": "unconfirmed"})
                self.assertEqual(effect_count(), count)

    def test_receipt_read_works_with_submit_dependencies_disabled_and_writes_forbidden(self):
        self.assertEqual(self.confirm(), {"fixture_state": "complete"})
        interrupted = "d89088db-8b33-497c-ac57-d52b68edfff8"
        self.callback.side_effect = RuntimeError("synthetic interruption")
        self.assertEqual(self.confirm(id=interrupted), {"fixture_state": "unconfirmed"})
        self.bridge = self.open()
        self.bind()
        self.bridge.confirm_fixture = None
        self.read.reset_mock()
        self.read.side_effect = AssertionError("receipt lookup must not query live metadata")
        self.bridge.db.execute("PRAGMA query_only = ON")
        before = self.bridge.db.execute("SELECT * FROM scoped_fixture_receipts ORDER BY id").fetchall()
        self.assertEqual(self.confirm(action="fixture_receipt"),
                         {"id": "d89088db-8b33-497c-ac57-d52b68edfff7",
                          "session_id": "session-a", "fixture_state": "complete"})
        self.assertEqual(self.confirm(action="fixture_receipt", id=interrupted),
                         {"id": interrupted, "session_id": "session-a", "fixture_state": "unconfirmed"})
        self.assertEqual(self.confirm(action="fixture_receipt", id="d89088db-8b33-497c-ac57-d52b68edfff9"),
                         {"error": "fixture_receipt_unavailable"})
        self.assertEqual(self.confirm(action="fixture_receipt", session_id="other"),
                         {"error": "fixture_scope_denied"})
        self.bridge.fixture_scope = FixtureScope(self.bridge.token_digest, "other-workspace", "session-a")
        self.assertEqual(self.confirm(action="fixture_receipt"), {"error": "fixture_receipt_unavailable"})
        self.bridge.fixture_scope = None
        self.assertEqual(self.confirm(action="fixture_receipt"), {"error": "invalid_request"})
        self.assertEqual(self.bridge.db.execute("SELECT * FROM scoped_fixture_receipts ORDER BY id").fetchall(), before)
        self.read.assert_not_called()
        self.assertEqual(self.callback.call_count, 2)

    def test_new_pairing_cannot_read_prior_receipt(self):
        self.assertEqual(self.confirm(), {"fixture_state": "complete"})
        original_scope = self.bridge.fixture_scope
        self.bridge = self.open(re_pair=True)
        self.bridge.fixture_scope = original_scope
        self.assertEqual(self.confirm(action="fixture_receipt"), {"error": "not_paired"})
        self.token = self.pair()
        self.assertEqual(self.confirm(action="fixture_receipt"), {"error": "fixture_scope_denied"})
        self.bind()
        self.assertEqual(self.confirm(action="fixture_receipt"), {"error": "fixture_receipt_unavailable"})
        self.callback.assert_called_once_with()
