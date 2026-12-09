import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


RUNNER = Path(__file__).with_name("smoke_codex_bridge.py").resolve()

FIXTURE = r"""
import json
import os
from pathlib import Path
import sys

assert sys.argv[1:] == ["app-server", "--listen", "stdio://"]
assert not set(os.environ).intersection(
    {"OPENAI_API_KEY", "CODEX_API_KEY", "HTTPS_PROXY", "GIT_CONFIG_GLOBAL", "PYTHONPATH"})
root = Path.cwd().parent
assert Path.cwd().name in ("workspace", "sibling")
for key in ("HOME", "CODEX_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
            "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
    folder = Path(os.environ[key])
    assert folder.parent == root and folder.is_dir()
    if key == "CODEX_HOME" and MODE.startswith("seeded"):
        assert set(p.name for p in folder.iterdir()) == {"sessions"}
    elif key != "TMPDIR":  # The bridge keeps temporary TLS files here.
        assert not list(folder.iterdir())
Path(LOCATOR).write_text(str(root), encoding="utf-8")
first = json.loads(sys.stdin.readline())
assert first["method"] == "initialize" and first["id"] == 1
print(json.dumps({"id": 1, "result": {}}), flush=True)
assert json.loads(sys.stdin.readline()) == {"method": "initialized"}
assert json.loads(sys.stdin.readline()) == {
    "id": 2, "method": "thread/list", "params": {
        "cwd": str(Path.cwd()), "currentAccountOnly": True, "archived": False, "limit": 10
    }
}
rows = []
if MODE.startswith("seeded"):
    files = sorted(Path(os.environ["CODEX_HOME"]).glob("sessions/*/*/*/rollout-*.jsonl"))
    assert len(files) == 2
    metadata = []
    for file in files:
        objects = [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]
        assert [o["type"] for o in objects] == ["session_meta", "response_item", "event_msg"]
        meta = objects[0]["payload"]
        assert file.name.endswith(meta["id"] + ".jsonl")
        assert meta["session_id"] == meta["id"] and not meta["account_scoped"]
        assert "creator_account_id" not in meta and "creator_user_id" not in meta
        assert meta["source"] == "cli" and meta["model_provider"] == "openai"
        assert objects[2]["payload"]["message"] == "Pocket Relay synthetic test record"
        metadata.append(meta)
    assert {item["cwd"] for item in metadata} == {str(root / "workspace"), str(root / "sibling")}
    assert len({item["id"] for item in metadata}) == 2
    if MODE != "seeded-missing-sibling" or Path.cwd().name == "workspace":
        rows = [{"id": m["id"], "cwd": m["cwd"], "preview": "not-to-print"}
                for m in metadata if m["cwd"] == str(Path.cwd()) or MODE == "seeded-cross-workspace"]
elif MODE == "nonempty":
    rows = [{"id": "test-not-to-print", "cwd": str(Path.cwd())}]
print(json.dumps({"id": 2, "result": {"data": rows}}), flush=True)
if sys.stdin.readline():
    raise AssertionError("Unexpected request")
"""


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("openssl"),
                     "Linux and OpenSSL required for the disposable smoke launcher")
class IsolatedSmokeTests(unittest.TestCase):
    def run_fake(self, mode):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            locator = root / "temporary-profile-location"
            fake = root / "fixture-codex"
            fake.write_text(f"#!{sys.executable}\n"
                            f"LOCATOR = {str(locator)!r}\nMODE = {mode!r}\n" + FIXTURE,
                            encoding="utf-8")
            fake.chmod(0o700)
            result = subprocess.run(
                [sys.executable, str(RUNNER), "--codex-exe", str(fake)]
                + (["--synthetic-history"] if mode.startswith("seeded") else []),
                env=dict(os.environ, OPENAI_API_KEY="fake", CODEX_API_KEY="fake",
                         HTTPS_PROXY="non-inherited", GIT_CONFIG_GLOBAL="non-inherited"),
                capture_output=True, text=True, timeout=22,
            )
            self.assertTrue(locator.is_file(), result.stderr)
            self.assertFalse(Path(locator.read_text(encoding="utf-8")).exists())
            return result

    def test_isolated_fixture_reaches_empty_list_without_iphone(self):
        result = self.run_fake("empty")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         {"bridge": "paired", "codex_session_list": "ok", "session_count": 0})

    def test_unexpected_nonempty_profile_fails_closed_without_reporting_ids(self):
        result = self.run_fake("nonempty")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("did not return an empty session list", result.stderr)
        self.assertNotIn("test-not-to-print", result.stderr)

    def test_both_seeded_workspaces_return_their_own_session(self):
        result = self.run_fake("seeded")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         {"bridge": "paired", "codex_session_list": "ok",
                          "synthetic_workspaces_checked": 2, "session_counts": [1, 1]})

    def test_second_workspace_must_also_be_discoverable(self):
        result = self.run_fake("seeded-missing-sibling")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("exactly its expected session ID", result.stderr)

    def test_response_from_other_workspace_is_rejected(self):
        result = self.run_fake("seeded-cross-workspace")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("could not read the isolated Codex session list", result.stderr)
        self.assertNotIn("not-to-print", result.stderr)
