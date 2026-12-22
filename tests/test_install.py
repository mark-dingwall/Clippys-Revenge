"""install.sh checks that run the real script in an empty home folder."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_local_install_into_empty_home(tmp_path):
    source, home, stubs = tmp_path / "source", tmp_path / "home", tmp_path / "stubs"
    for folder in (source, home, stubs):
        folder.mkdir()
    shutil.copy(ROOT / "install.sh", source)
    shutil.copytree(ROOT / "bin", source / "bin")
    shutil.copytree(ROOT / "clippy", source / "clippy", ignore=shutil.ignore_patterns("__pycache__"))
    (stubs / "python3").symlink_to(sys.executable)
    tattoy = stubs / "tattoy"
    tattoy.write_text("#!/bin/sh\n")
    tattoy.chmod(0o755)

    bin_dir = home / ".local" / "bin"
    env = dict(os.environ, HOME=str(home), PATH=f"{stubs}:{bin_dir}:/usr/bin:/bin")
    result = subprocess.run(
        ["bash", str(source / "install.sh"), "--from-local"],
        env=env, cwd=tmp_path, stdin=subprocess.DEVNULL,
        start_new_session=True,  # no /dev/tty, so a prompt can never block
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert (home / ".local/share/clippys-revenge/clippy/launcher.py").is_file()
    assert os.access(bin_dir / "clippy", os.X_OK)
