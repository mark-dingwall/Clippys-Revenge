"""End-to-end startup checks: real subprocesses, no tattoy."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from clippy import launcher

ROOT = Path(__file__).resolve().parent.parent


def test_staged_runner_starts_when_executed_directly(tmp_path, monkeypatch):
    """Tattoy executes the plugin by path, which puts its folder first on sys.path.

    From inside clippy/ that made clippy/types.py shadow the stdlib `types`.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    runner = launcher._stage_unified_runner()
    env = dict(os.environ, PYTHONPATH=str(ROOT), CLIPPY_EFFECTS="fire")
    result = subprocess.run(
        [runner], input="", env=env, cwd=tmp_path,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr


def test_wrapper_ignores_clippy_package_in_current_directory(tmp_path):
    """Running the installed `clippy` inside a checkout must use the install."""
    decoy = tmp_path / "clippy"
    decoy.mkdir()
    (decoy / "__init__.py").write_text("")
    (decoy / "launcher.py").write_text("print('DECOY')\n")
    env = dict(os.environ, HOME=str(tmp_path))
    result = subprocess.run(
        [str(ROOT / "bin" / "clippy"), "--version"], env=env, cwd=tmp_path,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "DECOY" not in result.stdout
