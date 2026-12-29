"""Protocol message types for the tattoy plugin protocol.

Defines dataclasses for all input/output message types and
JSON serialization/deserialization matching tattoy's wire format.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass

Color = tuple[float, float, float, float]  # RGBA, 0.0-1.0

# JSON escape for cell characters — most are single printable chars
_JSON_ESCAPE = {'"': '\\"', '\\': '\\\\', '\n': '\\n', '\r': '\\r', '\t': '\\t'}

# Step 14: Pre-computed ASCII escape table (index by ord)
_CHAR_TABLE: list[str] = []
for _i in range(128):
    _ch = chr(_i)
    if _ch in _JSON_ESCAPE:
        _CHAR_TABLE.append(_JSON_ESCAPE[_ch])
    elif _i < 0x20:
        _CHAR_TABLE.append(f"\\u{_i:04x}")
    else:
        _CHAR_TABLE.append(_ch)


# Dict-backed color string cache
_color_cache: dict[Color, str] = {}


def _json_color(c: Color) -> str:
    s = _color_cache.get(c)
    if s is None:
        s = f"[{c[0]}, {c[1]}, {c[2]}, {c[3]}]"
        _color_cache[c] = s
    return s


@dataclass(slots=True)
class Cell:
    character: str
    coordinates: tuple[int, int]
    fg: Color | None
    bg: Color | None


@dataclass(slots=True)
class Pixel:
    coordinates: tuple[int, int]
    color: Color | None = None


@dataclass(slots=True)
class PTYUpdate:
    size: tuple[int, int]
    cells: list[Cell]
    cursor: tuple[int, int] = (0, 0)


@dataclass(slots=True)
class TTYResize:
    width: int
    height: int


@dataclass(slots=True)
class OutputText:
    text: str
    coordinates: tuple[int, int]
    fg: Color | None
    bg: Color | None

    def to_json(self) -> str:
        text_escaped = json.dumps(self.text)  # handles all string escaping
        fg = _json_color(self.fg) if self.fg is not None else "null"
        bg = _json_color(self.bg) if self.bg is not None else "null"
        return (
            f'{{"output_text": {{"text": {text_escaped}, '
            f'"coordinates": [{self.coordinates[0]}, {self.coordinates[1]}], '
            f'"fg": {fg}, "bg": {bg}}}}}'
        )


# Character → how it appears in JSON. All ASCII: joining and writing a frame is quicker without wide characters.
_char_json: dict[str, str] = {chr(i): s for i, s in enumerate(_CHAR_TABLE)}


def _json_char(character: str) -> str:
    ord(character)  # must be one character
    _char_json[character] = s = json.dumps(character)[1:-1]
    return s


def cell_json(character: str, pos: tuple[int, int], fg: Color | None, bg: Color | None) -> str:
    """One cell as it appears inside output_cells."""
    character = _char_json.get(character) or _json_char(character)
    fg_text = "null" if fg is None else _color_cache.get(fg) or _json_color(fg)
    bg_text = "null" if bg is None else _color_cache.get(bg) or _json_color(bg)
    return f'{{"character": "{character}", "coordinates": [{pos[0]}, {pos[1]}], "fg": {fg_text}, "bg": {bg_text}}}'


@dataclass(slots=True)
class OutputCells:
    cells: list[Cell]
    text: str | None = None  # the finished JSON, if whoever made the cells already has it
    # The same cells by position, from an effect that draws each position once. Reusing a Cell that
    # hasn't changed, and a new dict each frame, lets layering skip it.
    grid: dict[tuple[int, int], Cell] | None = None

    def to_json(self) -> str:
        if self.text is not None:
            return self.text
        return cells_json(cell_json(c.character, c.coordinates, c.fg, c.bg) for c in self.cells)


def cells_json(parts: Iterable[str]) -> str:
    """Join cell_json() results into an output_cells message."""
    return '{"output_cells": [' + ", ".join(parts) + "]}"


@dataclass(slots=True)
class OutputPixels:
    pixels: list[Pixel]

    def to_json(self) -> str:
        parts: list[str] = []
        cc = _color_cache
        for p in self.pixels:
            p_color = p.color
            if p_color is not None:
                color = cc.get(p_color)
                if color is None:
                    color = f"[{p_color[0]}, {p_color[1]}, {p_color[2]}, {p_color[3]}]"
                    cc[p_color] = color
            else:
                color = "null"
            parts.append(
                f'{{"coordinates": [{p.coordinates[0]}, {p.coordinates[1]}], '
                f'"color": {color}}}'
            )
        return '{"output_pixels": [' + ", ".join(parts) + "]}"


InputMessage = PTYUpdate | TTYResize
OutputMessage = OutputText | OutputCells | OutputPixels


class CursorShakeDetector:
    """Detects rapid left-right cursor shake: N x-axis reversals within 2 seconds.

    Sensitivity is controlled by ``CLIPPY_SHAKE`` env var:
      - ``off``  — disable detection entirely (update() always returns False)
      - integer  — number of reversals required (default 5, higher = harder to trigger)
    """

    WINDOW_TICKS = 60   # 2s at 30fps
    DEFAULT_REVERSALS = 5

    def __init__(self) -> None:
        raw = os.environ.get("CLIPPY_SHAKE", "")
        if raw.lower() == "off":
            self._disabled = True
            self.reversals_needed = self.DEFAULT_REVERSALS
        elif raw.isdigit() and int(raw) > 0:
            self._disabled = False
            self.reversals_needed = int(raw)
        else:
            self._disabled = False
            self.reversals_needed = self.DEFAULT_REVERSALS
        self._last_x: int | None = None
        self._last_x_dir: int = 0          # +1 or -1, last non-zero dx direction
        self._reversal_ticks: list[int] = []  # tick numbers of each reversal
        self._tick: int = 0

    def update(self, pos: tuple[int, int]) -> bool:
        """Record cursor position, return True if shake gesture completed."""
        if self._disabled:
            return False
        self._tick += 1
        x = pos[0]

        if self._last_x is not None:
            dx = x - self._last_x
            if dx != 0:
                direction = 1 if dx > 0 else -1
                if self._last_x_dir != 0 and direction != self._last_x_dir:
                    self._reversal_ticks.append(self._tick)
                self._last_x_dir = direction

        self._last_x = x

        # Prune reversals outside the window
        cutoff = self._tick - self.WINDOW_TICKS
        self._reversal_ticks = [t for t in self._reversal_ticks if t > cutoff]

        if len(self._reversal_ticks) >= self.reversals_needed:
            self._reversal_ticks.clear()
            self._last_x = None
            self._last_x_dir = 0
            return True
        return False

    def reset(self) -> None:
        """Clear all accumulated state. Call at phase boundaries."""
        self._last_x = None
        self._last_x_dir = 0
        self._reversal_ticks.clear()


def _validated_tuple(seq, length: int) -> tuple:
    """Convert to tuple and verify expected length."""
    t = tuple(seq)
    if len(t) != length:
        raise ValueError(f"Expected {length} elements, got {len(t)}")
    return t


def from_json(raw: str) -> InputMessage | None:
    """Parse a JSON line into an InputMessage. Returns None for any malformed input."""
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None

        if "pty_update" in data:
            payload = data["pty_update"]
            if not isinstance(payload, dict):
                return None
            size = _validated_tuple(payload["size"], 2)
            cells = [
                Cell(
                    character=c["character"],
                    coordinates=_validated_tuple(c["coordinates"], 2),
                    fg=_validated_tuple(c["fg"], 4) if c["fg"] is not None else None,
                    bg=_validated_tuple(c["bg"], 4) if c["bg"] is not None else None,
                )
                for c in payload.get("cells", [])
            ]
            cursor = _validated_tuple(payload.get("cursor", [0, 0]), 2)
            return PTYUpdate(size=size, cells=cells, cursor=cursor)

        if "tty_resize" in data:
            payload = data["tty_resize"]
            if not isinstance(payload, dict):
                return None
            return TTYResize(width=payload["width"], height=payload["height"])

        return None
    except (json.JSONDecodeError, KeyError, TypeError, IndexError, ValueError):
        return None


# How every pty_update from tattoy begins and ends (serde writes the fields in this order).
# The digits are limited because int() raises an error for thousands of them.
_PAIR = r"\s*:\s*\[\s*([0-9]{1,9})\s*,\s*([0-9]{1,9})\s*\]"
_PTY_HEAD = re.compile(r'\s*\{\s*"pty_update"\s*:\s*\{\s*"size"' + _PAIR + r'\s*,\s*"cells"\s*:\s*\[')
_PTY_TAIL = re.compile(r'\]\s*,\s*"cursor"' + _PAIR + r"\s*\}\s*\}\s*\Z")


class LazyPTYUpdate(PTYUpdate):
    """A PTYUpdate that decodes its cells the first time they are read.

    A full screen takes milliseconds to decode, and most are replaced before anything looks at the text.
    """
    __slots__ = ("_raw", "_cells")

    def __init__(self, size: tuple[int, int], cursor: tuple[int, int], raw: str) -> None:
        self.size = size
        self.cursor = cursor
        self._raw: str | None = raw
        self._cells: list[Cell] = []

    @property
    def cells(self) -> list[Cell]:  # type: ignore[override]
        if self._raw is not None:
            full = from_json(self._raw)
            self._raw = None
            if isinstance(full, PTYUpdate):  # otherwise the cells were malformed: treat the screen as blank
                self._cells = full.cells
        return self._cells


# A cell's character and position, as tattoy writes them
_CELL_TEXT = re.compile(r'"character"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"coordinates"' + _PAIR)


def screen_text(update: PTYUpdate) -> dict[tuple[int, int], str]:
    """What is on screen, by position, without the spaces."""
    raw = update._raw if isinstance(update, LazyPTYUpdate) else None
    if raw is not None and "\\u" not in raw:
        # Reading only the text is several times quicker than decoding every cell
        found = _CELL_TEXT.findall(raw)
        if len(found) == raw.count('"coordinates"'):
            try:
                return {(int(x), int(y)): json.loads(f'"{ch}"') if "\\" in ch else ch for ch, x, y in found if ch != " "}
            except ValueError:
                pass  # a bad escape: the full decode treats a malformed screen as blank
    return {cell.coordinates: cell.character for cell in update.cells if cell.character != " "}


def read_message(raw: str) -> InputMessage | None:
    """from_json(), but a screen's cells are left undecoded until needed."""
    head = _PTY_HEAD.match(raw)
    tail = _PTY_TAIL.search(raw, max(head.end() - 1, len(raw) - 100)) if head else None
    if head is None or tail is None:
        return from_json(raw)  # a resize, or anything unexpected
    return LazyPTYUpdate((int(head[1]), int(head[2])), (int(tail[1]), int(tail[2])), raw)
