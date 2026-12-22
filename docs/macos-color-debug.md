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

## Black-and-white effects (cause unconfirmed)

Effects were once reported as black and white under tattoy in a Mac terminal, while the demos
were in colour.

### What is confirmed

- **`COLORTERM` is not the cause.** Tattoy sets `COLORTERM=truecolor` itself at startup (`run.rs`),
  and its output is in full colour whether or not the variable was set beforehand.
- **Tattoy and the demos write colours differently.** Tattoy uses the colon form,
  `ESC[38:2::R:G:Bm`. Demo mode uses the older semicolon form, `ESC[38;2;R;G;Bm`.
- **Some terminals only read the semicolon form.** That is the maintainer's explanation for the
  same symptom in `xst`: [tattoy #105](https://github.com/tattoy-org/tattoy/issues/105).

### What is not confirmed

Whether Apple's Terminal reads the colon form. Run this in it, outside `clippy`:

```bash
printf '\033[38:2::255:80:0mCOLONS\033[0m  \033[38;2;255;80;0mSEMICOLONS\033[0m\n'
```

- **Both words orange:** the colon form works, so look for another cause.
- **Only `SEMICOLONS` orange:** this is the cause. Use another terminal, or fix it in tattoy.
