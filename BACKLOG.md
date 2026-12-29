# Backlog

Known issues and ideas, in no particular order.

## Remember which Python to use

`clippy` runs whichever `python3` comes first on the PATH. When that is Apple's 3.9, `install.sh`
offers to put Homebrew first on the PATH, and stops if the answer is no.

Instead, the installer could record the Python it found (such as `/opt/homebrew/bin/python3`) and
`bin/clippy` could run that one, falling back to `python3` if it has gone. The PATH question and its
undo in `uninstall.sh` could then go. The uninstaller should keep offering the undo for a while, for
people who already said yes.

## Dark patches behind effects

Under tattoy, effect characters drawn over existing text get a dark background, but over empty cells
they are transparent. Tattoy reports the theme's default background for every text cell, and
`_composite` in `clippy/unified.py` copies it to effect cells that have none.

Treating the default background as "none" should fix it, but the plugin needs a way to know what the
default is. Real backgrounds, and the deliberate black left by destroyed cells, must stay. Check
every effect.

## Upgrades can be blocked by a file mode

`install.sh` runs `chmod +x` on `clippy/effects/*.py`. Git tracks `__init__.py` there as not
executable, so every git-based install has a local change. If a release changes that file,
`git pull --ff-only` will fail. The other effect files are already executable in git, so the loop can
probably go. Existing installs also need that change undone before they pull.

## Report tattoy's repeated input

When a lot of input arrives at once, such as a 100-line paste, tattoy 0.1.8 can lose or repeat parts
of it. `consume_stdin()` appears to send everything read so far once per key. Report it to
[tattoy](https://github.com/tattoy-org/tattoy/issues).

## Fire in very large windows on slower computers

In a 240x67 window on an i7-11800H laptop with Python 3.10, fire drops below 30 fps for a few seconds
while it spreads. First try writing frames from a second thread in `run()`: in a trial, it cut the
slowest frames from 49 to 33 ms. It needs tests for frame order, the final clearing frame, a broken
pipe, and stopping while tattoy isn't reading. A newer Python also helps.

## Grove crashes in very narrow terminals

Below 24 columns, grove raises a `ValueError` when it starts.

## Paperclips run on its own

Running paperclips as a plugin by itself, without `UnifiedEffect`, gives its earth scene a black
background instead of the terminal's own. Normal use and demos aren't affected.
