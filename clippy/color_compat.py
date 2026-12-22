"""Show tattoy's colours in terminals that only read the older colour codes.

Tattoy writes colours with colons (`ESC[38:2::R:G:Bm`). Apple's Terminal skips
the colons, reads one meaningless number and shows no colour. There, `run()`
starts tattoy inside a pseudo-terminal and rewrites its colours with semicolons
(`ESC[38;2;R;G;Bm`). Everywhere else the launcher execs tattoy directly.

This can go once tattoy offers the semicolon form itself:
https://github.com/tattoy-org/tattoy/issues/105
"""
from __future__ import annotations

import fcntl
import os
import pty
import re
import select
import signal
import termios
import tty

_COLON_SGR = re.compile(rb"\x1b\[([0-9;]*:[0-9;:]*)m")
_RGB = re.compile(rb"([34]8):[26]:[0-9]*:([0-9]+):([0-9]+):([0-9]+)(?::[0-9]+)?")
_PALETTE = re.compile(rb"([34]8):5:([0-9]+)")
_STYLED_UNDERLINE = re.compile(rb"4:[345]")

# A sequence cut off by the end of a read. The cap is far longer than any
# colour code, and stops odd output from being held back forever.
_MAX_PARTIAL = 64
_PARTIAL = re.compile(rb"\x1b(?:\[[0-9;:]{0,%d})?\Z" % _MAX_PARTIAL)

# What tattoy would have undone itself, had it not been killed: colours, hidden
# cursor, bracketed paste, mouse reporting, modified keys, alternate screen.
_RESET = (
    b"\x1b[0m\x1b[?25h\x1b[?2004l\x1b[?1003l\x1b[?1006l\x1b[>4;0m\x1b[?1049l"
)

_READ_SIZE = 65536
_FORWARDED = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def needs_conversion() -> bool:
    """Whether tattoy's colours need rewriting for this terminal."""
    if not (os.isatty(0) and os.isatty(1)):
        return False
    override = os.environ.get("CLIPPY_COLOR_COMPAT", "").strip().lower()
    if override in ("on", "off"):
        return override == "on"
    # Terminal sets COLORTERM only when its full-colour support is active.
    # Without that it reads R, G and B as separate codes such as blink.
    return (
        os.environ.get("TERM_PROGRAM") == "Apple_Terminal"
        and os.environ.get("COLORTERM") == "truecolor"
    )


def _convert_parameter(param: bytes) -> bytes | None:
    """Convert one `;`-separated parameter; None means leave it out."""
    if b":" not in param:
        return param
    if match := _RGB.fullmatch(param):
        return b"%b;2;%b;%b;%b" % match.groups()
    if match := _PALETTE.fullmatch(param):
        return b"%b;5;%b" % match.groups()
    if _STYLED_UNDERLINE.fullmatch(param):
        return b"4"
    if param.startswith(b"58:"):  # underline colour
        return None
    return param


def _convert_sequence(match: re.Match[bytes]) -> bytes:
    converted = [_convert_parameter(p) for p in match[1].split(b";")]
    kept = [p for p in converted if p is not None]
    # Not `ESC[m` when nothing is left: that would reset all styling.
    return b"\x1b[" + b";".join(kept) + b"m" if kept else b""


def convert(data: bytes) -> tuple[bytes, bytes]:
    """Return (converted output, unfinished sequence to put before the next read)."""
    tail = b""
    cut = _PARTIAL.search(data, max(0, len(data) - _MAX_PARTIAL - 2))
    if cut:
        data, tail = data[:cut.start()], data[cut.start():]
    if b":" in data:
        data = _COLON_SGR.sub(_convert_sequence, data)
    return data, tail


def _window_size(fd: int) -> bytes:
    return fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8)


def _copy_window_size(source: int, target: int) -> None:
    try:
        fcntl.ioctl(target, termios.TIOCSWINSZ, _window_size(source))
    except OSError:
        pass  # a terminal is closing; the main loop deals with that


def _read(fd: int) -> bytes | None:
    """Return the data, None if there is none yet, or b"" if the terminal closed."""
    try:
        return os.read(fd, _READ_SIZE)
    except BlockingIOError:
        return None
    except OSError:
        return b""


def _write_all(fd: int, data: bytes) -> None:
    while data:
        try:
            data = data[os.write(fd, data):]
        except BlockingIOError:
            select.select([], [fd], [])


def _open_output() -> int:
    """Open the outer terminal for writing without ever blocking.

    A separate open, because the flag on fd 1 is shared with other programs.
    """
    try:
        return os.open(os.ttyname(1), os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return os.dup(1)


def _relay(pid: int, inner: int, wake: int, screen: int) -> None:
    """Pass data both ways until the inner terminal closes.

    Never wait for a slow screen here. Keys typed meanwhile would reach tattoy
    in one lump, and tattoy 0.1.8 repeats input that arrives all at once.
    """
    typed = tail = unshown = b""
    stdin_open = True
    while True:
        sources = [wake]
        if not unshown:
            sources.append(inner)
        if stdin_open and len(typed) < _READ_SIZE:
            sources.append(0)
        targets = [fd for fd, data in ((inner, typed), (screen, unshown)) if data]
        ready, writable, _ = select.select(sources, targets, [])
        if wake in ready:
            _read(wake)  # the signal's handler has already run
        if 0 in ready:
            data = _read(0)
            if data:
                typed += data
            elif data == b"":
                stdin_open = False
                os.kill(pid, signal.SIGHUP)
        if inner in writable:
            try:
                typed = typed[os.write(inner, typed):]
            except BlockingIOError:
                pass
            except OSError:
                typed = b""  # tattoy has gone; the read below notices
        if screen in writable:
            try:
                unshown = unshown[os.write(screen, unshown):]
            except BlockingIOError:
                pass
        if inner in ready:
            data = _read(inner)
            if data == b"":
                break
            if data:
                unshown, tail = convert(tail + data)
    _write_all(screen, tail)


def run(argv: list[str]) -> int:
    """Run a command with its colours converted. Returns its exit code."""
    size = _window_size(0)
    settings = termios.tcgetattr(0)
    try:
        pid, inner = pty.fork()
    except OSError:
        os.execvp(argv[0], argv)  # monochrome is better than nothing
    if pid == 0:
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, size)
            os.execvp(argv[0], argv)
        except OSError as e:
            os.write(2, f"{argv[0]}: {e}\r\n".encode())
        os._exit(127)

    # Signals wake `select` through this pipe, so none waits for the next key.
    wake, wake_writer = os.pipe()
    for fd in (wake, wake_writer, inner):
        os.set_blocking(fd, False)
    signal.set_wakeup_fd(wake_writer, warn_on_full_buffer=False)
    for sig in _FORWARDED:
        signal.signal(sig, lambda signum, _frame: os.kill(pid, signum))
    signal.signal(signal.SIGWINCH, lambda *_: _copy_window_size(0, inner))

    status = 0
    screen = _open_output()
    try:
        _copy_window_size(0, inner)  # in case it changed while starting
        tty.setraw(0)
        _relay(pid, inner, wake, screen)
    except OSError:
        pass  # the outer terminal closed
    finally:
        try:
            # Close before waiting: tattoy may be blocked writing to it.
            signal.signal(signal.SIGWINCH, signal.SIG_IGN)
            os.close(inner)
            status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
            for sig in _FORWARDED:
                signal.signal(sig, signal.SIG_IGN)
            if status < 0:
                _write_all(screen, _RESET)
        except OSError:
            pass
        finally:
            try:
                termios.tcsetattr(0, termios.TCSAFLUSH, settings)
            except termios.error:
                pass
    return status if status >= 0 else 128 - status
