#!/bin/bash
# Clippy's Revenge — uninstaller

set -euo pipefail

INSTALL_DIR="$HOME/.local/share/clippys-revenge"
BIN_LINK="$HOME/.local/bin/clippy"
TMP_DIR="${TMPDIR:-/tmp}/clippys-revenge"
CACHE_DIR="$HOME/.cache/clippys-revenge"

info() { printf '\033[1;34m::\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m::\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m::\033[0m %s\n' "$*"; }
err()  { printf '\033[1;31m::\033[0m %s\n' "$*" >&2; }

failed=0

info "Uninstalling Clippy's Revenge..."

# -- Remove symlink ---------------------------------------------------------

if [ -L "$BIN_LINK" ] || [ -f "$BIN_LINK" ]; then
    if rm -f "$BIN_LINK"; then
        ok "Removed $BIN_LINK"
    else
        err "Cannot remove $BIN_LINK (permission denied)."
        failed=1
    fi
fi

# -- Remove install directory -----------------------------------------------

if [ -d "$INSTALL_DIR" ]; then
    if rm -rf "$INSTALL_DIR"; then
        ok "Removed $INSTALL_DIR"
    else
        err "Cannot remove $INSTALL_DIR (permission denied)."
        failed=1
    fi
fi

# -- Remove temp directory --------------------------------------------------

if [ -d "$TMP_DIR" ]; then
    if rm -rf "$TMP_DIR"; then
        ok "Removed $TMP_DIR"
    else
        err "Cannot remove $TMP_DIR (permission denied)."
        failed=1
    fi
fi

# -- Remove cache directory ----------------------------------------------------

if [ -d "$CACHE_DIR" ]; then
    if rm -rf "$CACHE_DIR"; then
        ok "Removed $CACHE_DIR"
    else
        err "Cannot remove $CACHE_DIR (permission denied)."
        failed=1
    fi
fi

# -- Offer to undo the Homebrew PATH line -----------------------------------

# Only the exact comment and line that install.sh writes, one after the other,
# never the user's own line.
HOMEBREW_COMMENT="# Added by Clippy's Revenge installer: put Homebrew first"

# Print the file without them. Fails if they aren't there.
without_homebrew_line() {
    awk -v comment="$HOMEBREW_COMMENT" '
        { line[NR] = $0 }
        END {
            for (i = 1; i < NR; i++)
                if (line[i] == comment && line[i+1] ~ /^eval "\$\(.*\/brew shellenv\)"$/) {
                    found = skip[i] = skip[i+1] = 1
                    if (line[i-1] == "") skip[i-1] = 1
                }
            for (i = 1; i <= NR; i++) if (!(i in skip)) print line[i]
            exit !found
        }' "$1"
}

for rc_file in "$HOME/.zprofile" "$HOME/.bash_profile" "$HOME/.bash_login" "$HOME/.profile"; do
    [ -f "$rc_file" ] && without_homebrew_line "$rc_file" >/dev/null || continue
    echo ""
    warn "The installer added a line to $rc_file that puts Homebrew first on your PATH."
    warn "Clippy needed it to find a newer Python than Apple's."
    warn "Anything that relies on Homebrew's Python, or on other Homebrew programs, may"
    warn "break without it. Only remove it if you're sure nothing else needs it."
    answer=""
    printf '    Remove it? [y/N] '
    { read -r answer </dev/tty; } 2>/dev/null || true
    case "$answer" in
        [Yy]*)
            # Write into the file, not over it: it may be a symlink.
            if new="$(without_homebrew_line "$rc_file" && echo end)" &&
                printf '%s' "${new%end}" > "$rc_file"; then
                ok "Removed the line from $rc_file (applies to new terminals)"
            else
                err "Cannot update $rc_file."
                failed=1
            fi
            ;;
        *) info "Left $rc_file as it is." ;;
    esac
done

# -- Result -----------------------------------------------------------------

echo ""
if [ "$failed" -ne 0 ]; then
    if [ "${EUID:-$(id -u)}" -ne 0 ]; then
        err "Some files could not be removed due to permissions."
        err "Re-run with sudo:  sudo bash uninstall.sh"
    else
        err "Some files could not be removed even as root."
        err "Check the paths above and remove them manually."
    fi
    exit 1
fi

ok "Clippy's Revenge uninstalled."
info "Note: tattoy was not removed. Uninstall it separately if desired."
