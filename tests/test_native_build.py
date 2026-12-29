"""The launcher building, keeping and loading the Rust module.

`cargo` and `maturin` are stand-ins here. Each step runs in its own Python with
`-S`, which hides any clippy_native installed in site-packages.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from clippy.launcher import main

ROOT = Path(__file__).resolve().parent.parent

FAKE_MATURIN = """#!{python}
import os, sys, zipfile
with open({log!r}, "a") as log:
    log.write("build\\n")
mode = open({mode!r}).read()
if mode == "fail":
    sys.exit("no luck")
out = sys.argv[sys.argv.index("--out") + 1]
with zipfile.ZipFile(os.path.join(out, "clippy_native-1.0.0-any.whl"), "w") as wheel:
    wheel.writestr("clippy_native/__init__.py", "raise ImportError" if mode == "broken" else "")
"""

LOAD = """
import os, subprocess, sys
from clippy.launcher import _try_build_native
loaded = _try_build_native(retry=len(sys.argv) > 1)
# Plugins only get the environment.
plugin = subprocess.run([sys.executable, "-S", "-c", "import clippy_native"], stderr=subprocess.DEVNULL)
print(loaded, plugin.returncode == 0)
"""


class Machine:
    def __init__(self, tmp_path: Path):
        self.home, self.bin = tmp_path / "home", tmp_path / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        self.log, self.mode = tmp_path / "log", tmp_path / "mode"
        self.log.touch()
        self.set_mode("work")
        self._program("cargo", "#!/bin/sh\n")
        self._program("maturin", FAKE_MATURIN.format(
            python=sys.executable, log=str(self.log), mode=str(self.mode)))

    def _program(self, name: str, text: str) -> None:
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def set_mode(self, mode: str) -> None:
        self.mode.write_text(mode)

    @property
    def builds(self) -> int:
        return len(self.log.read_text().splitlines())

    def load(self, *args: str) -> tuple[str, str]:
        env = dict(os.environ, HOME=str(self.home), PATH=str(self.bin), PYTHONPATH=str(ROOT))
        result = subprocess.run([sys.executable, "-S", "-c", LOAD, *args],
                                env=env, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip(), result.stderr


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


def test_builds_once_and_reaches_plugins(machine):
    result, err = machine.load()
    assert result == "True True"
    assert "Building" in err

    result, err = machine.load()
    assert result == "True True"
    assert err == ""
    assert machine.builds == 1


@pytest.mark.parametrize("mode", ["fail", "broken"])
def test_failed_build_is_not_repeated_until_asked(machine, mode):
    machine.set_mode(mode)
    result, err = machine.load()
    assert result.startswith("False")
    assert "Build failed" in err

    machine.set_mode("work")
    result, err = machine.load()
    assert result.startswith("False")
    assert err == ""
    assert machine.builds == 1

    assert machine.load("retry")[0] == "True True"
    assert machine.load()[0] == "True True"
    assert machine.builds == 2


def test_failed_build_says_why_in_the_log(machine):
    machine.set_mode("fail")
    _, err = machine.load()
    log = machine.home / ".cache/clippys-revenge/logs/native-build.log"
    assert str(log) in err
    assert "no luck" in log.read_text()


def test_does_nothing_without_rust(machine):
    (machine.bin / "cargo").unlink()
    assert machine.load() == ("False False", "")
    assert machine.builds == 0
    assert not (machine.home / ".cache").exists()


def test_leaves_nothing_behind_but_the_module(machine):
    machine.load()
    folder = machine.home / ".cache/clippys-revenge/native"
    assert [p.name.startswith(".build-") for p in folder.iterdir()] == [False]


@pytest.mark.parametrize("option,forced", [("off", "1"), ("on", None)])
def test_optimised_option_reaches_the_plugin(monkeypatch, option, forced):
    monkeypatch.setenv("CLIPPY_FORCE_PYTHON", "0")
    with mock.patch("clippy.launcher.find_tattoy", return_value="/usr/bin/tattoy"), \
         mock.patch("clippy.launcher.generate_config", return_value="/tmp/cfg"), \
         mock.patch("clippy.launcher._stage_unified_runner", return_value="/tmp/runner.py"), \
         mock.patch("clippy.launcher._try_build_native", return_value=True), \
         mock.patch("time.sleep"), \
         mock.patch("os.execvp"):
        main(["--effects", "fire", "--optimised", option])
    assert os.environ.get("CLIPPY_FORCE_PYTHON") == forced
