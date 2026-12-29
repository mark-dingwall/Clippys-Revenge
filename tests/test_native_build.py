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
target = os.environ["CARGO_TARGET_DIR"]
os.makedirs(target, exist_ok=True)
with open(os.path.join(target, "progress"), "a") as progress:
    progress.write("some\\n")
with open(os.path.join(target, "progress")) as progress:
    print("progress so far:", len(progress.readlines()))
if mode == "fail":
    sys.exit("no luck")
out = sys.argv[sys.argv.index("--out") + 1]
with zipfile.ZipFile(os.path.join(out, "clippy_native-1.0.0-any.whl"), "w") as wheel:
    wheel.writestr("clippy_native/__init__.py", "raise ImportError" if mode == "broken" else {module!r})
"""

MODULE = "".join(f"def {name}(*args): pass\n" for name in (
    "serialize_cells", "serialize_pixels", "tint_color", "fade_color", "noise3", "compute_heat"))

# A stand-in for site-packages, which comes last on the path.
SITE = """
import os, sys
sys.path += filter(None, [os.environ.get("FAKE_SITE")])
"""

LOAD = SITE + """
import subprocess
from clippy.launcher import _try_build_native
loaded = _try_build_native(retry=len(sys.argv) > 1)
# Plugins only get the environment.
plugin = subprocess.run([sys.executable, "-S", "-c", "import clippy_native"], stderr=subprocess.DEVNULL)
print(loaded, plugin.returncode == 0)
"""

MAIN = SITE + """
import time
import clippy.demo, clippy.launcher
def demo_run(*args, **kwargs):
    from clippy.effects import fire
    print("demo uses Rust:", fire._HAS_NATIVE_HEAT)
clippy.demo.demo_run = demo_run
time.sleep = lambda seconds: None
sys.exit(clippy.launcher.main(sys.argv[1:]))
"""


class Machine:
    def __init__(self, tmp_path: Path):
        self.home, self.bin = tmp_path / "home", tmp_path / "bin"
        self.site, self.cwd = tmp_path / "site", tmp_path / "cwd"
        self.home.mkdir()
        self.cwd.mkdir()
        self.bin.mkdir()
        self.log, self.mode = tmp_path / "log", tmp_path / "mode"
        self.log.touch()
        self.set_mode("work")
        self._program("cargo", "#!/bin/sh\n")
        self._program("maturin", FAKE_MATURIN.format(
            python=sys.executable, log=str(self.log), mode=str(self.mode), module=MODULE))

    def _program(self, name: str, text: str) -> None:
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def set_mode(self, mode: str) -> None:
        self.mode.write_text(mode)

    @property
    def builds(self) -> int:
        return len(self.log.read_text().splitlines())

    def install(self, module: str) -> None:
        """Put a clippy_native in site-packages."""
        (self.site / "clippy_native").mkdir(parents=True)
        (self.site / "clippy_native" / "__init__.py").write_text(module)

    def load(self, *args: str) -> tuple[str, str]:
        return self.run(LOAD, *args)

    def run(self, code: str, *args: str) -> tuple[str, str]:
        env = dict(os.environ, HOME=str(self.home), PATH=str(self.bin), PYTHONPATH=str(ROOT),
                   FAKE_SITE=str(self.site), PIP_NO_INDEX="1")  # no downloads
        result = subprocess.run([sys.executable, "-S", "-c", code, *args], cwd=self.cwd, env=env, capture_output=True, text=True, timeout=60)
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


def test_retry_continues_an_unfinished_build(machine):
    machine.set_mode("fail")
    machine.load()
    machine.load("retry")
    log = machine.home / ".cache/clippys-revenge/logs/native-build.log"
    assert "progress so far: 2" in log.read_text()

    machine.set_mode("work")
    assert machine.load("retry")[0] == "True True"
    folder = machine.home / ".cache/clippys-revenge/native"
    assert len(list(folder.iterdir())) == 1


def test_broken_installed_module_does_not_block_a_good_build(machine):
    machine.install("raise ImportError")
    assert machine.load()[0] == "True True"
    assert machine.load() == ("True True", "")


def test_never_runs_code_from_the_current_folder(machine):
    (machine.bin / "maturin").unlink()
    (machine.cwd / "pip.py").write_text("open('ran', 'w').close()")
    machine.load()
    log = machine.home / ".cache/clippys-revenge/logs/native-build.log"
    assert "'pip', 'install'" in log.read_text()  # it did try, and failed offline
    assert [p.name for p in machine.cwd.iterdir()] == ["pip.py"]


def test_demo_uses_the_built_module(machine):
    for _ in range(2):
        assert "demo uses Rust: True" in machine.run(MAIN, "--demo", "fire")[0]


@pytest.mark.parametrize("option,expected", [("on", True), ("off", False)])
def test_optimised_option_reaches_demos(machine, option, expected):
    machine.install(MODULE)
    out, _ = machine.run(MAIN, "--demo", "fire", "--optimised", option)
    assert f"demo uses Rust: {expected}" in out


@pytest.mark.parametrize("option", ["--list", "--theme-list"])
def test_listing_does_not_build(machine, option):
    out, _ = machine.run(MAIN, option)
    assert out
    assert machine.builds == 0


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
