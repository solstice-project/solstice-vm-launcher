#!/bin/sh
# Install the Linux/macOS manager without exposing its private Python setup.
set -eu

if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
    printf '%s\n' "Usage: ./install.sh" "Installs Solstice VM Manager for your user on Linux or macOS. On Ubuntu/Debian, offers missing Python prerequisites with approval."
    exit 0
fi
if [ "$#" -ne 0 ]; then
    echo "Usage: ./install.sh" >&2
    exit 2
fi
platform=$(uname -s)
case "$platform" in
    Linux|Darwin) ;;
    *) echo "This installer supports Linux and macOS." >&2; exit 1 ;;
esac
if [ "$(id -u)" -eq 0 ]; then
    echo "Run ./install.sh as your normal user, not with sudo. Linux may ask for sudo only if OS packages are missing." >&2
    exit 1
fi

root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
if [ ! -f "$root/install-desktop.py" ] || [ ! -f "$root/launch.py" ] || [ ! -f "$root/requirements-gui.txt" ]; then
    echo "Incomplete checkout. Run install.sh from a complete Solstice VM Manager checkout." >&2
    exit 1
fi

python=python3
python_supported() {
    "$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1
}
venv_supported() {
    "$python" -c 'import venv, ensurepip' >/dev/null 2>&1
}

# macOS is deliberately user-only and Homebrew-free. Prefer an existing
# checkout environment so repairs do not depend on the current PATH's Python.
if [ "$platform" = Darwin ]; then
    if [ ! -L "$root/.venv" ] && [ -x "$root/.venv/bin/python" ]; then
        python="$root/.venv/bin/python"
    fi
    if ! command -v "$python" >/dev/null 2>&1 || ! python_supported || ! venv_supported; then
        echo "macOS requires Python 3.11 or newer with venv and ensurepip. Install a supported Python from python.org (or use your existing installation), then rerun ./install.sh. See docs/MACOS_INSTALL.md. No OS packages were installed." >&2
        exit 1
    fi
    exec "$python" "$root/install-desktop.py"
fi

# Only offer the distro's default packages; never add package sources or
# replace a Python installation that is too old for the manager.
if ! command -v python3 >/dev/null 2>&1; then
    set -- python3 python3-venv
elif ! python_supported; then
    echo "Python 3.11 or newer is required. Install a supported Python and its venv support, then run ./install.sh again." >&2
    exit 1
elif ! venv_supported; then
    set -- python3-venv
else
    set --
fi

if [ "$#" -gt 0 ]; then
    if ! command -v apt-get >/dev/null 2>&1; then
        echo "Python or venv support is missing. Install Python 3.11+ with venv and ensurepip using your distribution's package manager, then retry." >&2
        exit 1
    fi
    if ! command -v sudo >/dev/null 2>&1 || [ ! -t 0 ]; then
        printf 'Missing OS packages: %s\nAsk your administrator to run: apt-get update && apt-get install %s\nThen rerun ./install.sh as your normal user.\n' "$*" "$*" >&2
        exit 1
    fi
    printf 'Missing OS packages: %s\nInstall these with sudo (apt-get update, then apt-get install)? [y/N] ' "$*"
    if ! IFS= read -r answer; then
        exit 1
    fi
    case "$answer" in
        y|Y|yes|YES|Yes) ;;
        *) echo "Installation cancelled; no OS packages installed." ; exit 1 ;;
    esac
    sudo apt-get update
    sudo apt-get install --no-install-recommends "$@"
fi

# Recheck the interpreter actually selected on PATH after any OS installation.
if ! command -v python3 >/dev/null 2>&1 || ! python_supported || ! venv_supported; then
    echo "Python 3.11+ with venv and ensurepip is still unavailable. Check which python3 is selected and install its matching venv support." >&2
    exit 1
fi
exec python3 "$root/install-desktop.py"
