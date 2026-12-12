"""Exercise the shell used for GitHub Actions run steps."""

import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ci.yml"


@pytest.mark.skipif(sys.platform == "win32" or not WORKFLOW.exists(), reason="Linux CI checkout")
@pytest.mark.parametrize(
    ("command", "status"),
    [
        ("echo 'SCRIPT ERROR: probe' >&2", 1),
        ("echo 'ERROR: probe'", 1),
        ("exit 7", 7),
        ("echo 'WARNING: probe'", 0),
        ("false | cat\necho unreachable", 1),
    ],
)
def test_ci_shell(tmp_path, command, status):
    script = tmp_path / "step.sh"
    script.write_text(command + "\n", encoding="utf-8")
    shells = re.findall(r"^\s*shell: (.+)$", WORKFLOW.read_text(encoding="utf-8"), re.MULTILINE)
    # GitHub's default Linux shell when no shell is specified.
    shell, = shells or ["bash -e {0}"]
    result = subprocess.run(
        [part.format(script) for part in shlex.split(shell)], cwd=ROOT, capture_output=True
    )
    assert result.returncode == status, result
