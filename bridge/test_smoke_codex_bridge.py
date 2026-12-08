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
assert Path.cwd() == root / "workspace"
for key in ("HOME", "CODEX_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
            "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
    folder = Path(os.environ[key])
    assert folder.parent == root and folder.is_dir()
    if key != "TMPDIR":  # The bridge keeps temporary TLS files here.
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
rows = [{"id": "test-not-to-print", "cwd": str(Path.cwd())}] if RETURN_ROW else []
print(json.dumps({"id": 2, "result": {"data": rows}}), flush=True)
if sys.stdin.readline():
    raise AssertionError("Unexpected request")
"""


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("openssl"),
                     "Linux and OpenSSL required for the disposable smoke launcher")
class IsolatedSmokeTests(unittest.TestCase):
    def run_fake(self, return_row):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            locator = root / "temporary-profile-location"
            fake = root / "fixture-codex"
            fake.write_text(f"#!{sys.executable}\n"
                            f"LOCATOR = {str(locator)!r}\nRETURN_ROW = {return_row!r}\n" + FIXTURE,
                            encoding="utf-8")
            fake.chmod(0o700)
            result = subprocess.run(
                [sys.executable, str(RUNNER), "--codex-exe", str(fake)],
                env=dict(os.environ, OPENAI_API_KEY="fake", CODEX_API_KEY="fake",
                         HTTPS_PROXY="non-inherited", GIT_CONFIG_GLOBAL="non-inherited"),
                capture_output=True, text=True, timeout=22,
            )
            self.assertTrue(locator.is_file(), result.stderr)
            self.assertFalse(Path(locator.read_text(encoding="utf-8")).exists())
            return result

    def test_isolated_fixture_reaches_empty_list_without_iphone(self):
        result = self.run_fake(return_row=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         {"bridge": "paired", "codex_session_list": "ok", "session_count": 0})

    def test_unexpected_nonempty_profile_fails_closed_without_reporting_ids(self):
        result = self.run_fake(return_row=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("did not return an empty session list", result.stderr)
        self.assertNotIn("test-not-to-print", result.stderr)
