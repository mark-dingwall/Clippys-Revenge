"""install.sh checks that run the real script in an empty home folder."""
from __future__ import annotations

import os
import pty
import select
import shutil
import subprocess
import sys
import time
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


@pytest.mark.skipif(shutil.which("git") is None or shutil.which("bash") is None, reason="needs git and bash")
def test_updating_after_building_the_old_rust_module(tmp_path):
    """Version 1.0.0's build changed native/Cargo.lock, and git won't pull over a changed file."""
    source, home, stubs = tmp_path / "source", tmp_path / "home", tmp_path / "stubs"
    installed = home / ".local/share/clippys-revenge"
    for folder in (source / "native", installed.parent, stubs):
        folder.mkdir(parents=True)
    (stubs / "python3").symlink_to(sys.executable)
    (stubs / "tattoy").write_text("#!/bin/sh\n")
    (stubs / "tattoy").chmod(0o755)
    env = dict(os.environ, HOME=str(home), PATH=f"{stubs}:{home}/.local/bin:/usr/bin:/bin")

    def git(*args):
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, *args], cwd=source, env=env, check=True, capture_output=True, timeout=60)

    for folder in ("bin", "clippy"):
        shutil.copytree(ROOT / folder, source / folder, ignore=shutil.ignore_patterns("__pycache__"))
    (source / "native/Cargo.lock").write_text('version = "0.1.0"\n')
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "old")
    git("clone", "-q", str(source), str(installed))
    (installed / "native/Cargo.lock").write_text('version = "1.0.0"\n')

    for update in ("first", "second"):  # the file is gone by the second
        (source / "news").write_text(update)
        if update == "first":
            git("rm", "-q", "native/Cargo.lock")
        git("add", "news")
        git("commit", "-qm", update)
        result = subprocess.run(
            ["bash", str(ROOT / "install.sh")], env=env, cwd=tmp_path, stdin=subprocess.DEVNULL,
            start_new_session=True, capture_output=True, text=True, timeout=60,
        )
        assert result.returncode == 0, result.stderr
        assert (installed / "news").read_text() == update
        assert not (installed / "native/Cargo.lock").exists()


# ---------------------------------------------------------------------------
# macOS: Homebrew's Python hidden behind Apple's older one
# ---------------------------------------------------------------------------

COMMENT = "# Added by Clippy's Revenge installer: put Homebrew first"


class Mac:
    """A pretend Mac: an old python3 first on PATH and Homebrew's after it."""

    def __init__(self, tmp_path: Path):
        self.source, self.home = tmp_path / "source", tmp_path / "home"
        self.apple, self.brew = tmp_path / "apple", tmp_path / "homebrew" / "bin"
        for folder in (self.source, self.home, self.apple, self.brew):
            folder.mkdir(parents=True)
        for script in ("install.sh", "uninstall.sh"):
            shutil.copy(ROOT / script, self.source)
        for folder in ("bin", "clippy"):
            shutil.copytree(ROOT / folder, self.source / folder,
                            ignore=shutil.ignore_patterns("__pycache__"))
        self._stub(self.apple / "python3", 'case "$2" in *print*) echo 3.9 ;; *) exit 1 ;; esac')
        self._stub(self.apple / "xcode-select", "exit 0")
        self._stub(self.apple / "tattoy", "exit 0")
        self._stub(self.brew / "brew", f"echo 'export PATH=\"{self.brew}:$PATH\"'")
        (self.brew / "python3").symlink_to(sys.executable)
        self.line = f'eval "$({self.brew}/brew shellenv)"'

    @staticmethod
    def _stub(path: Path, body: str) -> None:
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def run(self, script: str, *args: str, answer: str = "", shell: str = "/bin/zsh") -> tuple[int, str]:
        """Run a script on its own terminal, giving `answer` to the Homebrew prompt."""
        path = f"{self.home}/.local/bin:{self.apple}:/usr/bin:/bin:{self.brew}"
        env = dict(os.environ, HOME=str(self.home), TMPDIR=str(self.home),
                   PATH=path, SHELL=shell, OSTYPE="darwin25")
        pid, fd = pty.fork()
        if pid == 0:
            os.execve("/bin/bash", ["bash", str(self.source / script), *args], env)
        output, answered, end = b"", False, time.monotonic() + 60
        try:
            while select.select([fd], [], [], max(0, end - time.monotonic()))[0]:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    break
                output += data
                if not answered and b"it? [y/N]" in output:
                    os.write(fd, answer.encode() + b"\n")
                    answered = True
            else:
                os.kill(pid, 9)
        finally:
            os.close(fd)
            status = os.waitpid(pid, 0)[1]
        return os.waitstatus_to_exitcode(status), output.decode()


@pytest.fixture
def mac(tmp_path):
    if not os.access("/bin/bash", os.X_OK):
        pytest.skip("needs bash")
    if os.geteuid() == 0:
        pytest.skip("the installer asks root an extra question")
    return Mac(tmp_path)


@pytest.mark.parametrize("shell,existing,expected", [
    ("/bin/zsh", None, ".zprofile"),
    ("/bin/bash", None, ".bash_profile"),
    ("/bin/bash", ".bash_login", ".bash_login"),
    ("/bin/bash", ".profile", ".profile"),
])
def test_homebrew_line_is_added_then_undone(mac, shell, existing, expected):
    before = "# mine\n\nexport A=1\n" if existing else ""
    if existing:
        (mac.home / existing).write_text(before)
    rc_file = mac.home / expected

    code, output = mac.run("install.sh", "--from-local", answer="y", shell=shell)
    assert code == 0, output
    assert rc_file.read_text() == f"{before}\n{COMMENT}\n{mac.line}\n"
    assert (mac.home / ".local/bin/clippy").is_symlink()

    code, output = mac.run("uninstall.sh", answer="y")
    assert code == 0, output
    assert "may" in output and "break" in output
    assert rc_file.read_text() == before


@pytest.mark.parametrize("answer", ["", "n"])
def test_homebrew_line_is_not_added_without_a_yes(mac, answer):
    code, output = mac.run("install.sh", "--from-local", answer=answer)
    assert code == 1
    assert mac.line in output
    assert not (mac.home / ".zprofile").exists()
    assert not (mac.home / ".local").exists()


def test_old_python_message_does_not_assume_homebrew(mac):
    installer = mac.source / "install.sh"
    # As on a Mac without Homebrew, wherever this test runs.
    installer.write_text(installer.read_text()
                         .replace("/opt/homebrew/bin/brew", "/nonexistent/brew")
                         .replace("/usr/local/bin/brew", "/nonexistent/brew"))
    (mac.brew / "brew").unlink()
    code, output = mac.run("install.sh", "--from-local")
    assert code == 1
    assert "found 3.9" in output
    assert "https://www.python.org/downloads/" in output
    assert "https://brew.sh" in output
    assert not (mac.home / ".local").exists()


def test_existing_homebrew_line_is_not_repeated(mac):
    rc_file = mac.home / ".zprofile"
    rc_file.write_text(mac.line + "\n")
    code, output = mac.run("install.sh", "--from-local")
    assert code == 0, output
    assert rc_file.read_text() == mac.line + "\n"


@pytest.mark.parametrize("answer", ["", "n"])
def test_uninstall_keeps_homebrew_line_without_a_yes(mac, answer):
    rc_file = mac.home / ".zprofile"
    rc_file.write_text(f"\n{COMMENT}\n{mac.line}\n")
    code, output = mac.run("uninstall.sh", answer=answer)
    assert code == 0, output
    assert rc_file.read_text() == f"\n{COMMENT}\n{mac.line}\n"


def test_uninstall_never_touches_the_users_own_homebrew_line(mac):
    rc_file = mac.home / ".zprofile"
    rc_file.write_text(mac.line + "\n")
    code, output = mac.run("uninstall.sh", answer="y")
    assert code == 0, output
    assert "Remove it?" not in output
    assert rc_file.read_text() == mac.line + "\n"


@pytest.mark.parametrize("after_comment", ["", "export A=1\n{line}\n", "# {line}\n"])
def test_uninstall_ignores_a_comment_without_its_line(mac, after_comment):
    """The line was removed, moved or switched off by hand, so nothing is ours."""
    text = f"{COMMENT}\n" + after_comment.format(line=mac.line)
    rc_file = mac.home / ".zprofile"
    rc_file.write_text(text)
    code, output = mac.run("uninstall.sh", answer="y")
    assert code == 0, output
    assert "Remove it?" not in output
    assert rc_file.read_text() == text


def test_uninstall_edits_through_a_symlink(mac):
    dotfile = mac.home / "dotfiles-zprofile"
    dotfile.write_text(f"a\n\n{COMMENT}\n{mac.line}\nb\n")
    (mac.home / ".zprofile").symlink_to(dotfile)
    code, output = mac.run("uninstall.sh", answer="y")
    assert code == 0, output
    assert (mac.home / ".zprofile").is_symlink()
    assert dotfile.read_text() == "a\nb\n"
