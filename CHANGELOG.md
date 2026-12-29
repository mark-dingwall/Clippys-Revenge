# Changelog

## Unreleased

- **Effects use about a quarter of the CPU they did**, and waiting beside a busy terminal costs almost nothing. They look the same as before, except that fire now looks the same for everyone: the Rust module drew a slightly different one.
- **The Rust module is gone**, because plain Python is now faster than it was. `--optimised`, `CLIPPY_FORCE_PYTHON` and `CLIPPY_NO_TOAST` have gone with it, so remove `--optimised` from any alias or script. If 1.0.0 built the module, `python3 -m pip uninstall clippy-native` removes it.
- **Updating works again if 1.0.0 built the Rust module**: the build changed a file that stopped the installer updating.
- **Security: Clippy no longer runs a `pip.py` from the current folder.** The Rust build did that when it fetched maturin, and the build has gone.
- **Clippy appears again under tattoy on Python 3.15**: the plugin crashed at startup because `clippy/types.py` shadowed the standard library's `types` module.
- **Colour in Apple's Terminal**: effects were black and white under tattoy because Terminal can't read its colour codes. Clippy now converts them there. `CLIPPY_COLOR_COMPAT=off` turns this off, and `on` forces it for other terminals.
- **Installed `clippy` always runs the installed code**, even from inside a checkout.
- **Demo mode no longer smears**: cells that invaders and grove move out of are restored.
- **macOS installs**: `install.sh --from-local` works in an empty home folder, and the Python, tattoy and shell startup file suggestions now suit macOS. If Homebrew's Python is hidden behind Apple's older one, the installer offers to put Homebrew first on your PATH, and the uninstaller offers to undo it.
- **`--sleep-only` screensaver mode**: effects fire only after the terminal has been genuinely idle for the full `CLIPPY_INTERVAL`. Any screen activity (typing or background output) restarts the countdown, including mid-windup, and the cursor-shake summon is disabled. Shaking to cancel a *running* effect is unchanged. Also settable via `CLIPPY_SLEEP_ONLY=1`; no-op in `--demo`.

## 1.0.0

Initial release.

### Effects

- **Fire** — terminal conflagration with heat simulation, ember system, and simplex noise smoke
- **Invaders** — bombardment phase followed by full alien invasion with procedural sprites
- **Grove** — nature reclaims the terminal: grass, flowers, trees, birds, butterflies
- **Microbes** — colorful organisms dash along curved Catmull-Rom spline paths
- **Paperclips** — exponential paperclip replication consumes the screen, then the world
- **Mascot** — Clippy watches from the corner (demo-only standalone overlay)

### Theme System

- 35 bundled color themes (Tokyo Night, Dracula, Catppuccin, Nord, Gruvbox, Solarized, One Dark, Monokai, Rose Pine, and more)
- Interactive TUI theme browser with search filtering (`--themes`)
- Apply themes by name (`--theme dracula`), persisted across runs
- Import custom color scheme JSON files or URLs (`--theme-import`)
- Palette generation for tattoy (ANSI 0-15 from theme, 16-231 xterm cube, 232-255 grayscale)
- Default theme: Tokyo Night

### CLI

- `--version` / `-V` — show version
- `--effects` / `-e` — comma-separated effect name(s) (default: cycle all)
- `--list` / `-l` — list available effects
- `--demo NAME` — standalone ANSI preview, no tattoy required
- `--themes` — interactive theme browser
- `--theme NAME` — apply a named theme
- `--theme-import PATH` — import color scheme JSON (file or URL)
- `--theme-list` — list theme names (non-interactive)
- `--theme-reset` — reset to default theme
- `--optimised on|off` — force Rust acceleration on or off (default: auto-detect)
- `--shake off|N` — disable or tune cursor-shake sensitivity
- `--startup-pause` — pause after startup diagnostics and wait for Enter before launching
- ALT+T keybinding to toggle effects on/off while running

### Features

- Unified effect lifecycle with mascot overlay (WATCHING → IMMINENT → ACTIVE → CACKLING)
- Cursor shake detection (5 L+R reversals within 2s) for skipping idle or cancelling effects
- Effect cycling with anti-repeat shuffle in live mode
- Demo mode with VS Code-style IDE background template
- tattoy plugin protocol: line-delimited JSON on stdin/stdout

### Optional Rust Acceleration

- PyO3 extension module (`clippy_native`) via maturin
- 7 accelerated functions: `serialize_cells`, `serialize_pixels`, `tint_color`, `fade_color`, `noise3`, `compute_heat`, `native_version`
- Auto-build on first run when `cargo` is available
- Pure-Python fallback for every native function — Rust is never required
- `CLIPPY_FORCE_PYTHON=1` env var to disable native dispatch
- `--optimised on|off` flag for explicit control

### Performance

- Hand-rolled JSON serialization (no `json.dumps` overhead in hot path)
- Centralized compositor in `UnifiedEffect` — single `output_cells` message per frame

### Infrastructure

- Zero third-party dependencies (stdlib only, Python 3.10+)
- Golden file testing for wire format correctness
- Property-based testing for coordinate bounds and color ranges
- 703 tests across 19 test files
- File logging to `~/.cache/clippys-revenge/logs/` (never stdout — protects protocol)
- Shell fallback chain: `$SHELL` → `bash` → `/bin/sh`
- Environment variables: `CLIPPY_FPS`, `CLIPPY_LOG_LEVEL`, `CLIPPY_EFFECTS`, `CLIPPY_INTERVAL`, `CLIPPY_FORCE_PYTHON`, `CLIPPY_NO_TOAST`, `CLIPPY_SHAKE`
- install.sh / uninstall.sh (`~/.local/share/clippys-revenge`, symlink to `~/.local/bin/clippy`)
- PEP 561 py.typed marker
