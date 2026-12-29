"""Tests for the converter that sits between tattoy and Apple's Terminal."""
from __future__ import annotations

import fcntl
import hashlib
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path
from unittest import mock

import pytest

from clippy import color_compat
from clippy.color_compat import convert, needs_conversion
from clippy.launcher import main

ROOT = Path(__file__).resolve().parent.parent
DEADLINE = 30.0


# ---------------------------------------------------------------------------
# convert()
# ---------------------------------------------------------------------------

CONVERSIONS = [
    (b"\x1b[38:2::1:22:255m", b"\x1b[38;2;1;22;255m"),
    (b"\x1b[48:2::1:22:255m", b"\x1b[48;2;1;22;255m"),
    (b"\x1b[38:6::1:2:3:128m", b"\x1b[38;2;1;2;3m"),
    (b"\x1b[48:6::1:2:3:128m", b"\x1b[48;2;1;2;3m"),
    (b"\x1b[38:5:220m", b"\x1b[38;5;220m"),
    (b"\x1b[48:5:220m", b"\x1b[48;5;220m"),
    (b"\x1b[4:3m", b"\x1b[4m"),
    (b"\x1b[4:4m", b"\x1b[4m"),
    (b"\x1b[4:5m", b"\x1b[4m"),
    # An empty ESC[m would reset all styling, so the whole sequence goes.
    (b"\x1b[58:2::1:2:3m", b""),
    (b"\x1b[58:6::1:2:3:4m", b""),
    (b"\x1b[58:5:9m", b""),
    # Several parameters in one sequence
    (b"\x1b[1;38:2::1:2:3;4:3;58:5:9;48:2::4:5:6m", b"\x1b[1;38;2;1;2;3;4;48;2;4;5;6m"),
    (b"\x1b[0;58:5:9m", b"\x1b[0m"),
]

UNTOUCHED = [
    b"",
    b"plain text 38:2::1:2:3m 12:34:56",
    "é☃🔥".encode(),
    b"\x1b[m\x1b[0m\x1b[1;31m\x1b[38;2;1;2;3m\x1b[38;5;9m",
    b"\x1b[?25l\x1b[12;40H\x1b[2 q\x1b[>4;2m\x1b[?1049h",
    b"\x1b]0;a title: 1:2\x07",
]


@pytest.mark.parametrize("before,after", CONVERSIONS)
def test_convert(before, after):
    assert convert(b"a" + before + b"b") == (b"a" + after + b"b", b"")


@pytest.mark.parametrize("data", UNTOUCHED)
def test_convert_leaves_everything_else_alone(data):
    assert convert(data) == (data, b"")


def _convert_chunks(chunks):
    out = tail = b""
    for chunk in chunks:
        converted, tail = convert(tail + chunk)
        out += converted
    return out + tail


def test_convert_gives_the_same_result_however_input_is_split():
    data = b"".join(before for before, _ in CONVERSIONS) + b"".join(UNTOUCHED)
    want = b"".join(after for _, after in CONVERSIONS) + b"".join(UNTOUCHED)
    assert _convert_chunks([data]) == want
    for i in range(len(data)):
        assert _convert_chunks([data[:i], data[i:]]) == want
    assert _convert_chunks([data[i:i + 1] for i in range(len(data))]) == want


def test_convert_does_not_hold_back_an_endless_sequence():
    data = b"\x1b[" + b"1;" * 200
    assert convert(data) == (data, b"")


# ---------------------------------------------------------------------------
# needs_conversion()
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("env,expected", [
    ({"TERM_PROGRAM": "Apple_Terminal", "COLORTERM": "truecolor"}, True),
    # Terminal without full-colour support misreads the semicolon form.
    ({"TERM_PROGRAM": "Apple_Terminal"}, False),
    ({"TERM_PROGRAM": "ghostty", "COLORTERM": "truecolor"}, False),
    ({"COLORTERM": "truecolor"}, False),
    ({}, False),
    ({"CLIPPY_COLOR_COMPAT": "on"}, True),
    ({"CLIPPY_COLOR_COMPAT": " ON "}, True),
    ({"CLIPPY_COLOR_COMPAT": "off", "TERM_PROGRAM": "Apple_Terminal", "COLORTERM": "truecolor"}, False),
    ({"CLIPPY_COLOR_COMPAT": "typo", "TERM_PROGRAM": "Apple_Terminal", "COLORTERM": "truecolor"}, True),
])
def test_needs_conversion(monkeypatch, env, expected):
    monkeypatch.setattr("os.isatty", lambda fd: True)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert needs_conversion() is expected


@pytest.mark.parametrize("piped", [0, 1])
def test_needs_conversion_is_off_when_piped(monkeypatch, piped):
    monkeypatch.setattr("os.isatty", lambda fd: fd != piped)
    monkeypatch.setenv("CLIPPY_COLOR_COMPAT", "on")
    assert needs_conversion() is False


# ---------------------------------------------------------------------------
# run(), driven through a real pseudo-terminal
# ---------------------------------------------------------------------------

# `-c`, not a script path: a script inside clippy/ would shadow stdlib `types`.
# It reports the settings itself, as macOS closes the terminal when it exits.
RESTORED = b"<settings restored>"
RUNNER = f"""
import fcntl, os, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
from clippy.color_compat import run
before = termios.tcgetattr(0)
code = run(sys.argv[1:])
if termios.tcgetattr(0) == before:
    sys.stdout.write({RESTORED.decode()!r})
sys.exit(code)
"""

# Makes every write in `run()` partial, as a nearly full terminal does.
SHORT_WRITES = "import os\nwrite = os.write\nos.write = lambda fd, data: write(fd, data[:7])\n"

RAW_CHILD = "import os, sys, tty\ntty.setraw(0)\nos.write(1, b'READY')\n"


class Session:
    """`run()` in its own process, attached to a terminal this test controls."""

    def __init__(self, child: str, *args: str, rows: int = 24, cols: int = 80,
                 nonblocking: bool = False, setup: str = ""):
        self.master, self.slave = os.openpty()
        self.resize(rows, cols)
        os.set_blocking(self.master, False)
        if nonblocking:
            os.set_blocking(self.slave, False)
        self.output = b""
        self.closed = False
        self.proc = subprocess.Popen(
            [sys.executable, "-c", setup + RUNNER, sys.executable, "-c", child, *args],
            stdin=self.slave, stdout=self.slave, stderr=self.slave,
            start_new_session=True, env=dict(os.environ, PYTHONPATH=str(ROOT)),
        )

    def resize(self, rows: int, cols: int) -> None:
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _pump(self, to_send: bytes = b"") -> bytes:
        """Read what is available and send what fits; return the unsent rest."""
        ready, writable, _ = select.select(
            [self.master], [self.master] if to_send else [], [], 0.05)
        if ready:
            try:
                data = os.read(self.master, 65536)
                self.output += data
                self.closed = not data  # macOS
            except BlockingIOError:
                pass
            except OSError:
                self.closed = True  # Linux
        if writable:
            try:
                to_send = to_send[os.write(self.master, to_send[:512]):]
            except BlockingIOError:
                pass
        return to_send

    def send(self, data: bytes) -> None:
        end = time.monotonic() + DEADLINE
        while data:
            assert time.monotonic() < end, f"input stuck; output: {self.output[-300:]!r}"
            data = self._pump(data)

    def wait_for(self, marker: bytes) -> None:
        end = time.monotonic() + DEADLINE
        while marker not in self.output:
            assert time.monotonic() < end, f"no {marker!r} in {self.output[-300:]!r}"
            self._pump()

    def wait_exit(self) -> int:
        """Keep reading until the process exits, then collect what is left."""
        end = time.monotonic() + DEADLINE
        while self.proc.poll() is None:
            assert time.monotonic() < end, f"did not exit; output: {self.output[-300:]!r}"
            self._pump()
        while not self.closed and select.select([self.master], [], [], 0.2)[0]:
            self._pump()
        return self.proc.returncode

    def close_window(self) -> None:
        for name in ("master", "slave"):
            fd = getattr(self, name)
            if fd >= 0:
                os.close(fd)
                setattr(self, name, -1)

    def stop(self) -> None:
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.close_window()  # first: unread output can hold up its exit
        self.proc.wait(DEADLINE)


@pytest.fixture
def session():
    started = []

    def start(*args, **kwargs):
        started.append(Session(*args, **kwargs))
        return started[-1]

    yield start
    for item in started:
        item.stop()


def test_run_converts_output_and_returns_exit_code(session):
    s = session("import os, sys\nos.write(1, b'\\x1b[38:2::1:2:3mhi')\nsys.exit(7)\n")
    assert s.wait_exit() == 7
    assert s.output == b"\x1b[38;2;1;2;3mhi" + RESTORED


def test_run_converts_a_sequence_split_between_writes(session):
    s = session(RAW_CHILD + (
        "os.write(1, b'\\x1b[38:2::25')\n"
        "os.read(0, 1)\n"
        "os.write(1, b'5:0:0mhi')\n"
    ))
    s.wait_for(b"READY")
    time.sleep(0.2)  # the first half has been read by now
    s.send(b"g")
    assert s.wait_exit() == 0
    assert s.output == b"READY\x1b[38;2;255;0;0mhi" + RESTORED


def test_run_passes_keys_through_unchanged(session):
    keys = b"\x1b[A\x1bx\x03\x1a\r" + "é☃".encode() + b"\x1b[38:2::1:2:3m\x1b[<0;5;5M"
    s = session(RAW_CHILD + (
        "data = b''\n"
        "while not data.endswith(b'!'): data += os.read(0, 100)\n"
        "os.write(1, data.hex().encode())\n"
    ))
    s.wait_for(b"READY")
    s.send(keys + b"!")
    assert s.wait_exit() == 0
    assert (keys + b"!").hex().encode() in s.output


def test_run_loses_nothing_from_a_large_paste(session):
    paste = os.urandom(50_000).hex().encode()
    s = session(RAW_CHILD + (
        "import hashlib\n"
        "data = b''\n"
        "while len(data) < 100_000: data += os.read(0, 65536)\n"
        "os.write(1, hashlib.sha256(data).hexdigest().encode())\n"
    ))
    s.wait_for(b"READY")
    s.send(paste)
    assert s.wait_exit() == 0
    assert hashlib.sha256(paste).hexdigest().encode() in s.output


def test_run_accepts_a_paste_while_the_child_is_printing(session, tmp_path):
    """Waiting for either side to finish first would leave both stuck."""
    pasted = tmp_path / "pasted"
    s = session(RAW_CHILD + (
        "while not os.path.exists(sys.argv[1]): os.write(1, b'x' * 1000)\n"
        "got = 0\n"
        "while got < 20_000: got += len(os.read(0, 65536))\n"
        "os.write(1, b'got %d' % got)\n"
    ), str(pasted))
    s.wait_for(b"READY")
    s.send(b"k" * 20_000)
    pasted.touch()
    assert s.wait_exit() == 0
    assert s.output.endswith(b"xgot 20000" + RESTORED)


def test_run_finishes_partial_writes(session):
    s = session(RAW_CHILD + (
        "data = b''\n"
        "while not data.endswith(b'!'): data += os.read(0, 100)\n"
        "os.write(1, data)\n"
    ), setup=SHORT_WRITES)
    s.wait_for(b"READY")
    message = b"0123456789" * 20 + b"!"
    s.send(message)
    assert s.wait_exit() == 0
    assert s.output == b"READY" + message + RESTORED


def test_run_delivers_keys_while_the_screen_is_stalled(session, tmp_path):
    """Keys held back would arrive in one lump, which tattoy 0.1.8 repeats."""
    log = tmp_path / "keys"
    log.touch()
    s = session(
        "import sys, threading\n" + RAW_CHILD +
        "def flood():\n"
        "    while True: os.write(1, b'x' * 1000)\n"
        "threading.Thread(target=flood, daemon=True).start()\n"
        "while True:\n"
        "    data = os.read(0, 100)\n"
        "    with open(sys.argv[1], 'ab') as f: f.write(data)\n"
        "    if data == b'q': os._exit(0)\n", str(log))
    s.wait_for(b"READY")
    time.sleep(0.3)  # nothing reads the output now, so it backs up
    for i, key in enumerate(b"abcq", start=1):
        os.write(s.master, bytes([key]))
        end = time.monotonic() + DEADLINE / 3
        while log.stat().st_size < i:
            assert time.monotonic() < end, f"key {i} held back; got {log.read_bytes()!r}"
            time.sleep(0.01)
    assert s.wait_exit() == 0
    assert log.read_bytes() == b"abcq"


def test_run_shows_an_unfinished_sequence_at_exit(session):
    s = session("import os\nos.write(1, b'hi\\x1b[38:2')\n")
    assert s.wait_exit() == 0
    assert s.output == b"hi\x1b[38:2" + RESTORED


def test_run_passes_on_window_size(session):
    s = session(RAW_CHILD.replace("os.write(1, b'READY')\n", "") + (
        "import signal, time\n"
        "def show(*_): os.write(1, b'<%d %d>' % tuple(os.get_terminal_size(0))[::-1])\n"
        "signal.signal(signal.SIGWINCH, show)\n"
        "show()\n"
        "while os.read(0, 1) != b'q': pass\n"
    ), rows=31, cols=97)
    s.wait_for(b"<31 97>")
    s.resize(40, 120)
    s.wait_for(b"<40 120>")
    s.send(b"q")
    assert s.wait_exit() == 0


def test_run_cleans_up_after_a_killed_child(session):
    s = session(RAW_CHILD + "os.write(1, b'\\x1b[?1003h')\nos.kill(os.getpid(), 9)\n")
    assert s.wait_exit() == 128 + signal.SIGKILL
    assert s.output.endswith(color_compat._RESET + RESTORED)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_run_forwards_signals_and_restores_the_terminal(session, sig):
    # Set before READY: a background shell job starts with SIGINT ignored.
    s = session(
        "import signal, time\nsignal.signal(signal.SIGINT, signal.SIG_DFL)\n"
        + RAW_CHILD + "time.sleep(60)\n")
    s.wait_for(b"READY")
    s.proc.send_signal(sig)
    assert s.wait_exit() == 128 + sig
    assert s.output.endswith(RESTORED)


def test_run_exits_when_the_window_closes(session, tmp_path):
    """Even if the child ignores the hangup and is stuck writing output."""
    pid_file = tmp_path / "pid"
    s = session(
        "import pathlib, signal, sys\n"
        "signal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
        "import os; pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\n"
        + RAW_CHILD + "while True: os.write(1, b'x' * 1000)\n", str(pid_file))
    s.wait_for(b"READY")
    s.close_window()
    s.proc.wait(DEADLINE)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


def test_run_survives_a_nonblocking_terminal(session):
    """Another program can leave the shared terminal in non-blocking mode."""
    s = session(RAW_CHILD + (
        "os.read(0, 1)\n"
        "data = b'0123456789' * 30_000\n"
        "while data: data = data[os.write(1, data):]\n"
        "os.write(1, b'DONE')\n"
        "os.write(1, b'got ' + os.read(0, 1))\n"
    ), nonblocking=True)
    s.wait_for(b"READY")
    s.send(b"g")
    time.sleep(0.5)  # let the output back up before reading any of it
    s.wait_for(b"DONE")
    s.send(b"k")
    assert s.wait_exit() == 0
    assert s.output == b"READY" + b"0123456789" * 30_000 + b"DONEgot k" + RESTORED


def test_read_tells_empty_from_closed():
    reader, writer = os.pipe()
    try:
        os.set_blocking(reader, False)
        assert color_compat._read(reader) is None
        os.close(writer)
        assert color_compat._read(reader) == b""
    finally:
        os.close(reader)


def test_run_launches_directly_without_an_inner_terminal(monkeypatch):
    class Launched(Exception):
        pass

    outer, slave = os.openpty()
    try:
        monkeypatch.setattr(termios, "tcgetattr", lambda fd: [])
        monkeypatch.setattr(color_compat, "_copy_window_size", lambda *a: None)
        monkeypatch.setattr(color_compat, "_window_size", lambda fd: b"\0" * 8)
        monkeypatch.setattr(pty, "fork", mock.Mock(side_effect=OSError("out of pty devices")))
        execvp = mock.Mock(side_effect=Launched)
        monkeypatch.setattr(os, "execvp", execvp)
        with pytest.raises(Launched):
            color_compat.run(["tattoy", "--config-dir", "x"])
        execvp.assert_called_once_with("tattoy", ["tattoy", "--config-dir", "x"])
    finally:
        os.close(outer)
        os.close(slave)


# ---------------------------------------------------------------------------
# Launcher
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("needed", [True, False])
def test_launcher_converts_only_when_needed(needed):
    with mock.patch("clippy.launcher.find_tattoy", return_value="/usr/bin/tattoy"), \
         mock.patch("clippy.launcher.generate_config", return_value="/tmp/cfg"), \
         mock.patch("clippy.launcher._stage_unified_runner", return_value="/tmp/runner.py"), \
         mock.patch("time.sleep"), \
         mock.patch("clippy.color_compat.needs_conversion", return_value=needed), \
         mock.patch("clippy.color_compat.run", return_value=5) as run, \
         mock.patch("os.execvp") as execvp:
        code = main(["--effects", "fire"])

    argv = ["/usr/bin/tattoy", "--config-dir", "/tmp/cfg"]
    if needed:
        assert code == 5
        run.assert_called_once_with(argv)
        execvp.assert_not_called()
    else:
        run.assert_not_called()
        execvp.assert_called_once_with("/usr/bin/tattoy", argv)
