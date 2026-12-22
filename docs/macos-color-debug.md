# Clippy on macOS: debugging notes

Checked in December 2026 on macOS 27.2 (Apple Silicon) with tattoy 0.1.8 and Python 3.15.

## Clippy never appears (fixed)

Tattoy opened a normal-looking shell with no mascot, and shaking the cursor did nothing.
Tattoy hides plugin errors, so nothing was reported. There were two causes:

- Tattoy ran `clippy/unified_runner.py` in place. Python puts a script's folder first on
  `sys.path`, so `clippy/types.py` shadowed the standard library's `types` and the plugin crashed
  on Python 3.15. The launcher now runs a copy from `~/.cache/clippys-revenge/`.
- `bin/clippy` used `python3 -m clippy.launcher`, which prefers a `clippy/` folder in the current
  directory. Running an installed `clippy` inside a checkout used the checkout's code.

## Black-and-white effects in Apple's Terminal (worked around)

Effects were in colour with `--demo`, but black and white under tattoy.

- **Cause:** tattoy writes colours with colons, `ESC[38:2::R:G:Bm`. Terminal skips the colons, so it
  reads one meaningless number and ignores it. Demo mode uses the older semicolon form,
  `ESC[38;2;R;G;Bm`, which Terminal does read.
- **Workaround:** in Terminal, `clippy` runs tattoy inside a pseudo-terminal and rewrites its colour
  codes with semicolons (`clippy/color_compat.py`). Other terminals still launch tattoy directly.
- **Not the cause:** `COLORTERM`. Tattoy sets it to `truecolor` itself (`run.rs`), and no tattoy
  setting changes the colour format.

### When it switches on

Only when `TERM_PROGRAM=Apple_Terminal` and `COLORTERM=truecolor`. Terminal sets `COLORTERM` only
when its full-colour support is active. Without that support (older macOS versions, or a profile not
declared as `xterm-256color`), the rewritten codes would show up as blinking or inverted text.

```bash
CLIPPY_COLOR_COMPAT=off clippy   # never convert
CLIPPY_COLOR_COMPAT=on clippy    # always convert, e.g. over SSH from Terminal
```

`on` also suits other terminals with this problem, as long as they read the semicolon form. To check
one, run this in it, outside `clippy`. Conversion helps if only `SEMICOLONS` is orange:

```bash
printf '\033[38:2::255:80:0mCOLONS\033[0m  \033[38;2;255;80;0mSEMICOLONS\033[0m\n'
```

### Cost

With fire burning on a 200x60 screen (Apple M6, no Rust module), the converter used 0.7% of a CPU
core, next to about 20% each for fire and tattoy. The frame rate did not change.

### When it can go

Once tattoy can write the semicolon form itself. Its maintainer has suggested a setting for that:
[tattoy #105](https://github.com/tattoy-org/tattoy/issues/105).
