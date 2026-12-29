"""Unified effect — single state machine wrapping an inner effect + mascot overlay."""
from __future__ import annotations

import gc
import logging
import math
import os
import random
from collections.abc import Iterable
from enum import IntEnum
from itertools import chain, compress
from operator import is_, is_not

logger = logging.getLogger(__name__)

from clippy.harness import Effect, resolve_fps
from clippy.mascot_render import (
    BLINK_DURATION,
    BLINK_PERIOD,
    CACKLE_FLIP_TICKS,
    EYE_PULSE_PERIOD,
    FACE_H,
    FACE_W,
    MARGIN,
    render_mascot,
)
from clippy.types import (
    Cell,
    Color,
    CursorShakeDetector,
    OutputCells,
    OutputMessage,
    PTYUpdate,
    TTYResize,
    _color_cache,
    cell_json,
    cells_json,
)

FPS = 30
_DESTROYED_BG: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)


# ---------------------------------------------------------------------------
# Phase enum
# ---------------------------------------------------------------------------

class UnifiedPhase(IntEnum):
    WATCHING = 0
    IMMINENT_EARLY = 1
    IMMINENT_DEEP = 2
    ACTIVE = 3
    CACKLING = 4
    DONE = 5


# ---------------------------------------------------------------------------
# UnifiedEffect
# ---------------------------------------------------------------------------

class UnifiedEffect:
    EFFECT_META = {
        "name": "unified",
        "description": "Unified lifecycle: mascot + inner effect",
    }

    def __init__(
        self,
        effect_classes,
        *,
        seed: int | None = None,
        idle_secs: float | None = None,
        sleep_only: bool | None = None,
        fps: int | None = None,
    ) -> None:
        self._rng = random.Random(seed)
        # Normalize: accept single class or list
        if isinstance(effect_classes, list):
            self._effect_classes = list(effect_classes)
        else:
            self._effect_classes = [effect_classes]
        self._effect_queue: list = []
        self._last_played = None  # anti-repeat across shuffle boundaries
        self._advance_queue()
        if idle_secs is None:
            idle_secs = float(os.environ.get("CLIPPY_INTERVAL", "300"))
        self._idle_secs = idle_secs
        self._demo_mode = idle_secs == 0
        if sleep_only is None:
            sleep_only = os.environ.get("CLIPPY_SLEEP_ONLY", "").lower() in ("1", "true", "yes")
        self._sleep_only = sleep_only and not self._demo_mode
        self._fps = resolve_fps(FPS if fps is None else fps)
        self._phase = UnifiedPhase.WATCHING
        self._shake = CursorShakeDetector()
        self._inner: Effect | None = None
        self._tick_count = BLINK_DURATION  # match mascot init
        self._width = 0
        self._height = 0
        self._received_first_update = False

        # Last PTYUpdate for forwarding to inner effect on creation
        self._last_pty_update: PTYUpdate | None = None
        # Background buffer: snapshot of terminal content at ACTIVE start
        self._bg_buffer: dict[tuple[int, int], Cell] = {}
        # Positions the effect has ever touched (destroyed — stay blank)
        self._touched: set[tuple[int, int]] = set()
        # Mascot render cache: (cache_key) → output, ready to send
        self._mascot_cache_key: tuple | None = None
        self._mascot_cache: list[OutputMessage] = []
        # What was sent last frame during ACTIVE: each cell, and its JSON
        self._frame: dict[tuple[int, int], Cell] = {}
        self._frame_text: dict[tuple[int, int], str] = {}
        # What the effect and mascot drew last frame, and the positions they destroyed for the first time
        self._grid: dict[tuple[int, int], Cell] = {}
        self._mascot_grid: dict[tuple[int, int], Cell] = {}
        self._fresh: set[tuple[int, int]] = set()

        # Timing
        self._imminent_early_start = 0
        self._imminent_deep_start = 0
        self._effect_start = 0
        self._cackle_start = 0
        self._cackle_end = 0

    # -- Timing -----------------------------------------------------------

    def _compute_timing(self) -> None:
        if self._demo_mode:
            # Demo: skip straight to ACTIVE (no IMMINENT_DEEP / CACKLING)
            self._imminent_early_start = 0
            self._imminent_deep_start = 0
            self._effect_start = 0
        else:
            # The harness dispatches input immediately before tick(), so the
            # first post-activity tick represents zero elapsed frame periods.
            # Sleep-only therefore uses a conservative threshold one tick past
            # the rounded-up interval. Legacy timing remains byte-for-byte
            # compatible when the mode is disabled.
            if self._sleep_only:
                total = math.ceil(self._idle_secs * self._fps) + 1
                windup_fps = self._fps
            else:
                total = round(self._idle_secs * FPS)
                windup_fps = FPS
            self._imminent_early_start = total - round(10 * windup_fps)
            self._imminent_deep_start = total - round(5 * windup_fps)
            self._effect_start = total
            # cackle_start/end set when entering CACKLING

    def _reset_idle(self) -> None:
        """Return to WATCHING and restart the countdown (--sleep-only)."""
        # No _compute_timing() needed: its thresholds are absolute, and the only
        # writer that makes _effect_start relative is the summon branch, which is
        # gated off whenever _sleep_only is set. No _shake.reset() either — the
        # detector is never fed during WATCHING/IMMINENT_* under sleep-only.
        self._phase = UnifiedPhase.WATCHING
        self._tick_count = 0

    # -- Protocol callbacks -----------------------------------------------

    def _invalidate_on_resize(self) -> None:
        self._mascot_cache_key = None

    def on_pty_update(self, update: PTYUpdate) -> None:
        old_size = (self._width, self._height)
        self._width, self._height = update.size
        if update.size != old_size:
            self._invalidate_on_resize()
        self._last_pty_update = update

        # Forward to inner effect during ACTIVE
        if self._inner is not None and self._phase == UnifiedPhase.ACTIVE:
            self._inner.on_pty_update(update)

        # L+R only during WATCHING and ACTIVE
        if self._phase == UnifiedPhase.WATCHING:
            if self._sleep_only:
                self._reset_idle()
            elif self._shake.update(update.cursor):
                self._phase = UnifiedPhase.IMMINENT_DEEP
                self._effect_start = self._tick_count + round(5 * FPS)
                self._shake.reset()
        elif self._sleep_only and self._phase in (
            UnifiedPhase.IMMINENT_EARLY,
            UnifiedPhase.IMMINENT_DEEP,
        ):
            self._reset_idle()
        elif self._phase == UnifiedPhase.ACTIVE:
            if self._shake.update(update.cursor):
                if self._inner is not None:
                    self._inner.cancel()
                self._shake.reset()
        # All other phases: don't call _shake.update() at all

        if not self._received_first_update:
            self._received_first_update = True
            self._compute_timing()
            if self._demo_mode:
                self._start_inner_effect()

    def on_resize(self, resize: TTYResize) -> None:
        old_size = (self._width, self._height)
        self._width, self._height = resize.width, resize.height
        if (resize.width, resize.height) != old_size:
            self._invalidate_on_resize()
        # Inner effects initialize from PTYUpdate and intentionally ignore
        # TTYResize while IDLE. Keep an authoritative, resized PTY snapshot so
        # the next inner effect starts at the current dimensions even when a
        # resize is the first or latest waiting-phase event.
        if self._last_pty_update is None:
            cells: list[Cell] = []
            cursor = (0, 0)
        else:
            cells = [
                cell for cell in self._last_pty_update.cells
                if 0 <= cell.coordinates[0] < resize.width
                and 0 <= cell.coordinates[1] < resize.height
            ]
            old_cursor = self._last_pty_update.cursor
            cursor = (
                min(max(old_cursor[0], 0), max(resize.width - 1, 0)),
                min(max(old_cursor[1], 0), max(resize.height - 1, 0)),
            )
        self._last_pty_update = PTYUpdate(
            size=(resize.width, resize.height),
            cells=cells,
            cursor=cursor,
        )
        if self._inner is not None and self._phase == UnifiedPhase.ACTIVE:
            self._inner.on_resize(resize)
        if self._sleep_only and self._phase in (
            UnifiedPhase.WATCHING,
            UnifiedPhase.IMMINENT_EARLY,
            UnifiedPhase.IMMINENT_DEEP,
        ):
            self._reset_idle()
        if not self._received_first_update:
            self._received_first_update = True
            self._compute_timing()
            if self._demo_mode:
                self._start_inner_effect()

    # -- Phase transitions ------------------------------------------------

    @property
    def phase(self) -> UnifiedPhase:
        return self._phase

    def cancel(self) -> None:
        if self._inner is not None and self._phase == UnifiedPhase.ACTIVE:
            self._inner.cancel()
        if self._phase != UnifiedPhase.DONE:
            self._phase = UnifiedPhase.DONE
            self._inner = None
            self._bg_buffer = {}
            self._touched = set()
            self._init_persistent_frame()

    @property
    def is_done(self) -> bool:
        return self._phase == UnifiedPhase.DONE

    def _update_phase(self) -> None:
        t = self._tick_count
        if self._sleep_only and self._phase in (
            UnifiedPhase.WATCHING,
            UnifiedPhase.IMMINENT_EARLY,
            UnifiedPhase.IMMINENT_DEEP,
        ):
            # Short intervals can put multiple windup thresholds in the past.
            # Resolve the highest reached threshold in one tick so activation
            # is not delayed beyond the configured deadline.
            if t >= self._effect_start:
                self._start_inner_effect()
            elif t >= self._imminent_deep_start:
                self._phase = UnifiedPhase.IMMINENT_DEEP
            elif t >= self._imminent_early_start:
                self._phase = UnifiedPhase.IMMINENT_EARLY
            return
        if self._phase == UnifiedPhase.WATCHING and t >= self._imminent_early_start:
            self._phase = UnifiedPhase.IMMINENT_EARLY
        elif self._phase == UnifiedPhase.IMMINENT_EARLY and t >= self._imminent_deep_start:
            self._phase = UnifiedPhase.IMMINENT_DEEP
        elif self._phase == UnifiedPhase.IMMINENT_DEEP and t >= self._effect_start:
            self._start_inner_effect()

    def _advance_queue(self) -> None:
        """Shuffle all effect classes into the queue, with anti-repeat."""
        self._effect_queue = list(self._effect_classes)
        self._rng.shuffle(self._effect_queue)
        # If first item matches last played, rotate it to the end
        if (len(self._effect_queue) > 1
                and self._effect_queue[0] is self._last_played):
            self._effect_queue.append(self._effect_queue.pop(0))

    def _next_effect_class(self):
        """Pop the next effect class from the queue, refilling when empty."""
        if not self._effect_queue:
            self._advance_queue()
        return self._effect_queue.pop(0)

    def _start_inner_effect(self) -> None:
        self._capture_background()
        self._init_persistent_frame()
        _color_cache.clear()  # some effects mix thousands of colours; don't keep them for ever
        # Frames make thousands of short-lived objects but no cycles, so look for cycles less often
        gc.set_threshold(100_000)
        inner_seed = self._rng.randrange(2**32)
        effect_class = self._next_effect_class()
        self._last_played = effect_class
        try:
            self._inner = effect_class(seed=inner_seed, idle_secs=0)
        except Exception:
            logger.exception("Inner effect constructor failed")
            if self._demo_mode:
                self._phase = UnifiedPhase.DONE
            else:
                self._start_cackling()
            return
        self._phase = UnifiedPhase.ACTIVE
        if self._last_pty_update is not None:
            self._inner.on_pty_update(self._last_pty_update)
        self._shake.reset()

    def _start_cackling(self) -> None:
        self._phase = UnifiedPhase.CACKLING
        self._inner = None
        self._bg_buffer = {}
        self._touched = set()
        self._init_persistent_frame()
        self._cackle_start = self._tick_count
        self._cackle_end = self._tick_count + round(5 * FPS)

    # -- Compositing ------------------------------------------------------

    def _capture_background(self) -> None:
        """Snapshot the terminal content as the background buffer."""
        self._bg_buffer = {}
        if self._last_pty_update is not None:
            for cell in self._last_pty_update.cells:
                self._bg_buffer[cell.coordinates] = cell
        self._touched = set()

    def _init_persistent_frame(self) -> None:
        """Start with nothing on screen: every position is transparent."""
        self._frame = {}
        self._frame_text = {}
        self._grid = {}
        self._mascot_grid = {}
        self._fresh = set()

    def _composite(self, inner_outputs: list[OutputMessage]) -> list[OutputMessage]:
        """Layer the effect and mascot over the terminal.

        Every visible cell has to be sent every frame, but few of them change, so each one's JSON is
        kept and only rebuilt when it does.
        """
        if self._width <= 0 or self._height <= 0:
            return inner_outputs

        passthrough: list[OutputMessage] = []
        effect_cells: list[Cell] = []
        for msg in inner_outputs:
            if isinstance(msg, OutputCells):
                effect_cells.extend(msg.cells)
            else:
                passthrough.append(msg)
        mascot = self._render_mascot()
        mascot_cells = mascot[0].cells if mascot else []  # type: ignore[union-attr]

        grid = inner_outputs[0].grid if len(inner_outputs) == 1 and isinstance(inner_outputs[0], OutputCells) else None
        if grid is None:
            grid = {}
            for cell in effect_cells:
                pos = cell.coordinates
                if cell.bg is None and pos in grid and grid[pos].bg is not None:
                    cell = Cell(cell.character, pos, cell.fg, grid[pos].bg)  # stacked on an earlier cell
                grid[pos] = cell
        mascot_grid = {cell.coordinates: cell for cell in mascot_cells}

        # Which of the effect's cells differ from last frame, and which positions it left
        last = self._grid
        gone: Iterable[tuple[int, int]] = ()
        if len(grid) == len(last) and all(map(is_, grid, last)):  # the same positions in the same order
            changed: Iterable[Cell] = compress(grid.values(), map(is_not, grid.values(), last.values()))
        else:
            get = last.get
            changed = [cell for pos, cell in grid.items() if get(pos) is not cell]
            gone = last.keys() - grid.keys()
        # These need another look even if their cell is the same
        again = [grid[pos] for pos in chain(self._fresh, self._mascot_grid, mascot_grid) if pos in grid]

        # A cell without a background takes the one beneath it: black if the position was destroyed
        # in an earlier frame, else the terminal's.
        frame, text = self._frame, self._frame_text
        touched, behind = self._touched, self._bg_buffer
        destructive = getattr(self._inner, 'destructive', True)
        fresh: set[tuple[int, int]] = set()  # destroyed this frame, so they turn black in the next
        under: dict[tuple[int, int], Color | None] = {}

        def show(pos: tuple[int, int], character: str, fg: Color | None, bg: Color | None) -> None:
            old = frame.get(pos)
            if old is None or old.bg != bg or old.fg != fg or old.character != character:
                frame[pos] = Cell(character, pos, fg, bg)
                text[pos] = cell_json(character, pos, fg, bg)

        for cell in chain(changed, again):
            pos = cell.coordinates
            bg = cell.bg
            if pos not in touched or pos in fresh:
                if destructive or bg is not None:
                    touched.add(pos)
                    fresh.add(pos)
                if bg is None and pos in behind:
                    bg = behind[pos].bg
            elif bg is None:
                bg = _DESTROYED_BG
            if pos in mascot_grid:
                under[pos] = bg
            else:
                show(pos, cell.character, cell.fg, bg)
        for pos, cell in mascot_grid.items():
            bg = cell.bg or under.get(pos) or (_DESTROYED_BG if pos in touched and pos not in grid else None)
            if bg is None and pos in behind:
                bg = behind[pos].bg
            show(pos, cell.character, cell.fg, bg)
        for pos in chain(gone, self._mascot_grid):
            if pos in grid or pos in mascot_grid:
                continue
            if pos in touched:
                show(pos, " ", None, _DESTROYED_BG)
            else:  # transparent again: the terminal shows through
                frame.pop(pos, None)
                text.pop(pos, None)
        self._grid, self._mascot_grid, self._fresh = grid, mascot_grid, fresh

        if not frame:
            return passthrough
        return passthrough + [OutputCells(list(frame.values()), cells_json(text.values()))]

    _PHASE_TO_STATE = {
        UnifiedPhase.WATCHING: "watching",
        UnifiedPhase.IMMINENT_EARLY: "imminent_early",
        UnifiedPhase.IMMINENT_DEEP: "imminent_deep",
        UnifiedPhase.ACTIVE: "active",
        UnifiedPhase.CACKLING: "cackling",
    }

    def _mascot_cache_key_for(self, state: str) -> tuple:
        t = self._tick_count
        if state == "watching":
            blink = t % BLINK_PERIOD < BLINK_DURATION
            return (state, blink, self._width, self._height)
        elif state == "cackling":
            frame = (t // CACKLE_FLIP_TICKS) % 2
            return (state, frame, self._width, self._height)
        else:
            # imminent_early is static; imminent_deep/active pulse by period
            pulse_phase = t % EYE_PULSE_PERIOD
            return (state, pulse_phase, self._width, self._height)

    def _render_mascot(self) -> list[OutputMessage]:
        state = self._PHASE_TO_STATE.get(self._phase)
        if state is None:
            return []
        key = self._mascot_cache_key_for(state)
        if key != self._mascot_cache_key:
            cells = render_mascot(state, self._tick_count, self._width, self._height)
            self._mascot_cache = [OutputCells(cells, OutputCells(cells).to_json())] if cells else []
            self._mascot_cache_key = key
        return self._mascot_cache

    # -- Main tick --------------------------------------------------------

    def tick(self) -> list[OutputMessage]:
        self._tick_count += 1
        if not self._received_first_update:
            return []

        self._update_phase()

        if self._phase == UnifiedPhase.DONE:
            return []

        if self._phase == UnifiedPhase.ACTIVE:
            assert self._inner is not None
            inner_outputs = self._inner.tick()
            if self._inner.is_done:
                if self._demo_mode:
                    self._phase = UnifiedPhase.DONE
                    return self._composite(inner_outputs)
                self._start_cackling()
            return self._composite(inner_outputs)

        if self._phase == UnifiedPhase.CACKLING:
            if self._tick_count >= self._cackle_end:
                if self._demo_mode:
                    self._phase = UnifiedPhase.DONE
                    return []
                else:
                    # Loop back to WATCHING
                    self._tick_count = 0 if self._sleep_only else BLINK_DURATION
                    self._phase = UnifiedPhase.WATCHING
                    self._compute_timing()
                    self._shake.reset()
            return self._render_mascot()

        # WATCHING, IMMINENT_EARLY, IMMINENT_DEEP — mascot only
        return self._render_mascot()
