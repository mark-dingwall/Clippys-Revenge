"""UnifiedEffect and the effects only redo what changed. The result must be the same as redoing everything."""
import json
import random

import pytest

from clippy.effects.fire import FireEffect
from clippy.effects.grove import GroveEffect
from clippy.effects.invaders import InvadersEffect
from clippy.effects.microbes import MicrobesEffect
from clippy.effects.paperclips import PaperclipsEffect
from clippy.harness import step
from clippy.types import Cell, OutputCells, PTYUpdate, TTYResize
from clippy.unified import _DESTROYED_BG, UnifiedEffect

EFFECTS = [FireEffect, GroveEffect, InvadersEffect, MicrobesEffect, PaperclipsEffect]
W, H = 50, 18


class PlainEffect:
    """Someone else's effect: no `grid`, stacked cells, and some off screen."""
    destructive = False

    def __init__(self, seed=None, idle_secs=0):
        self._tick, self.is_done = 0, False

    def on_pty_update(self, update): pass

    def on_resize(self, resize): pass

    def cancel(self):
        self.is_done = True

    def tick(self):
        self._tick += 1
        x = self._tick % W
        red, blue = (1.0, 0.0, 0.0, 1.0), (0.0, 0.0, 1.0, 1.0)
        return [
            OutputCells([Cell("a", (x, 2), red, blue), Cell("b", (x, 2), blue, None), Cell("c", (x, 3), red, None)]),
            OutputCells([Cell("d", (x, 3), blue, None), Cell("e", (-1, 99), red, None)]),
        ]


class CheckedEffect(UnifiedEffect):
    """Checks every frame against one layered from scratch."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.checked = 0
        self.destroyed = set()

    def _init_persistent_frame(self):
        super()._init_persistent_frame()
        self.destroyed = set()

    def _layer(self, frame, cells):
        """A cell without a background takes the one beneath it, or else the terminal's."""
        for cell in cells:
            pos, bg = cell.coordinates, cell.bg
            if bg is None and pos in frame:
                bg = frame[pos].bg
            if bg is None and pos in self._bg_buffer:
                bg = self._bg_buffer[pos].bg
            frame[pos] = Cell(cell.character, pos, cell.fg, bg)

    def _composite(self, inner_outputs):
        cells = [cell for message in inner_outputs for cell in message.cells]
        frame = {pos: Cell(" ", pos, None, _DESTROYED_BG) for pos in self.destroyed}
        self._layer(frame, cells)
        self._layer(frame, [cell for message in self._render_mascot() for cell in message.cells])
        destructive = getattr(self._inner, "destructive", True)
        self.destroyed |= {cell.coordinates for cell in cells if destructive or cell.bg is not None}

        outputs = super()._composite(inner_outputs)
        sent = outputs[0].cells if outputs else []
        assert {cell.coordinates: cell for cell in sent} == frame
        assert len(sent) == len(frame)
        if outputs:  # the JSON made along the way says the same
            assert json.loads(outputs[0].to_json()) == json.loads(OutputCells(sent).to_json())
        self.checked += 1
        return outputs


def screen(w, h, seed, cursor=(3, 1)):
    """A terminal with ragged lines of text, some of it on a coloured background."""
    rng = random.Random(seed)
    cells = [
        {"character": rng.choice("ab #"), "coordinates": [x, y], "fg": None, "bg": None if x % 5 else [0.2, 0.3, 0.5, 1.0]}
        for y in range(h) for x in range(rng.randint(0, w))
    ]
    return json.dumps({"pty_update": {"size": [w, h], "cells": cells, "cursor": list(cursor)}})


@pytest.mark.parametrize("effect_class", EFFECTS + [PlainEffect])
def test_layering_matches_starting_from_scratch(effect_class):
    unified = CheckedEffect([effect_class], seed=11, idle_secs=0)
    phases = set()
    for tick in range(460):
        messages = [screen(W, H, 0)] if tick == 0 else []
        if tick == 60:
            messages = [json.dumps({"tty_resize": {"width": W - 9, "height": H - 4}})]
        if tick == 150:
            messages = [screen(W + 6, H + 3, 1)]
        if 330 <= tick < 338:  # shake it off
            messages = [screen(W + 6, H + 3, 1, cursor=(2 + 6 * (tick % 2), 1))]
        step(unified, messages)
        phases.add(unified._phase.name)
        phases.add(getattr(getattr(unified._inner, "_phase", None), "name", None))
    assert unified.checked > 150
    assert "DONE" in phases
    if effect_class is not PlainEffect:
        assert phases & {"FADING", "CANCEL_FADING"}


def _forget(effect):
    """Empty the caches that only save time. An effect's other dicts hold its state."""
    if isinstance(effect, FireEffect):
        effect._burning_cells.clear()
    elif isinstance(effect, GroveEffect):
        for plant in effect._trees + effect._bushes:
            plant.drawn_for = None
    elif isinstance(effect, InvadersEffect):
        effect._rubble_cells.clear()
    elif isinstance(effect, PaperclipsEffect):
        effect._scenery = {}


@pytest.mark.parametrize("effect_class", [e for e in EFFECTS if e is not MicrobesEffect])
def test_reused_cells_are_never_out_of_date(effect_class):
    """Layering can't notice if an effect hands it an old cell."""
    effect, forgetful = (effect_class(seed=5, idle_secs=0) for _ in range(2))
    text = [Cell("x", (x, y), None, None) for y in range(H) for x in range(0, W, 2)]
    for both in (effect, forgetful):
        both.on_pty_update(PTYUpdate((W, H), text, (0, 0)))
    drawn = 0
    for tick in range(700):
        if tick in (90, 450):  # early on, and during paperclips' earth scene
            for both in (effect, forgetful):
                both.on_resize(TTYResize(W - 8 - tick // 90, H - 3))
        if tick == 640:
            for both in (effect, forgetful):
                both.cancel()
        _forget(forgetful)
        frame = effect.tick()
        assert frame == forgetful.tick(), f"tick {tick}"
        drawn += bool(frame)
    assert drawn > 400
