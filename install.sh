#!/bin/sh
# kaiusap's installer. Run from a checkout:
#   ./install.sh                 install, or upgrade, or finish a stopped run
#   ./install.sh --plan          print the check and the plan, change nothing
#   ./install.sh --uninstall     remove what the installer added
#   ./install.sh --rollback      go back to the version the last upgrade replaced
#   --opencode 1|2  --opencode-command CMD  --opencode-config DIR   as `kaiusap setup` takes them
#
# This script checks only what the installer itself needs to start: Python 3.12 or later, uv and rustc,
# every problem in one list. The installer checks everything else, still before changing anything.
# On Windows it runs in Git Bash, and also checks that rustc can link a program and whether ~/.local/bin is on the
# PATH, which it only reports. In WSL it first asks whether to install for WSL's Linux rather than for Windows.

# Windows: opened from File Explorer through Git for Windows' .sh association, this file is read by the window's own
# shell (an interactive login bash, straight under mintty, with the user's aliases and functions), and the window closes
# when it ends. Then it runs again in sh as a child, as when typed, and the window waits for Enter at any exit, keeping
# the exit code. Ctrl-C stops the child as it would a typed run; this shell gets it too and only notes it, and at the
# prompt Ctrl-C closes the window, still with the child's exit code.
kaiusap_held=""
case "$-" in
    *i*)
        kaiusap_parent=""
        read -r kaiusap_parent 2>/dev/null < "/proc/$PPID/exename"  # no newline at its end: read sets it and returns 1
        case "$(command uname -s 2>/dev/null)" in
            MINGW*|MSYS*) [ "$kaiusap_parent" = /usr/bin/mintty ] && { : < /dev/tty; } 2>/dev/null && kaiusap_held=1 ;;
        esac ;;
esac
if [ -n "$kaiusap_held" ]; then
    trap : INT
    command sh "$0" "$@"
    kaiusap_status=$?
    trap 'exit "$kaiusap_status"' INT
    printf '\nPress Enter to close this window. '
    read -r _ < /dev/tty
    exit "$kaiusap_status"
fi
set -u

# Git Bash names itself MINGW or MSYS. Cygwin's own programs would build a kaiusap Windows can't run.
windows=""
case "$(uname -s 2>/dev/null)" in
    MINGW*|MSYS*) windows=1 ;;
    CYGWIN*)
        echo "Run ./install.sh in Git Bash (https://git-scm.com/downloads/win), not in Cygwin. Nothing was changed." >&2
        exit 1 ;;
esac

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd) || exit 1
if [ ! -f "$here/installer/flow.py" ] || [ ! -f "$here/pyproject.toml" ]; then
    echo "Run ./install.sh from a kaiusap checkout. Nothing was changed." >&2
    exit 1
fi

# WSL: an install here is for WSL's Linux, which Claude Code and Codex on Windows don't use, so it is asked about
# first. WSL sets WSL_DISTRO_NAME in what it starts, and its kernel names Microsoft in its release; a cleared
# environment (env -i) loses the variable, not the release. --plan only warns; --uninstall and --rollback act on
# what was installed here, and -h and --help install nothing, so they go on without a word.
wsl=""
if [ -z "$windows" ]; then
    [ -n "${WSL_DISTRO_NAME-}" ] && wsl=1
    case "$(uname -r 2>/dev/null)" in *[Mm][Ii][Cc][Rr][Oo][Ss][Oo][Ff][Tt]*) wsl=1 ;; esac
fi
action=install
for arg in "$@"; do
    case "$arg" in
        --plan) [ "$action" = install ] && action=plan ;;
        --uninstall|--rollback|-h|--help) action=other ;;
    esac
done
if [ -n "$wsl" ] && [ "$action" != other ]; then
    echo "This is Linux in WSL. ./install.sh here installs kaiusap for this Linux, not for Windows:"
    echo "Claude Code and Codex on Windows won't use it. To install for Windows, run ./install.sh in Git Bash,"
    echo "which comes with Git for Windows (https://git-scm.com/downloads/win)."
    echo
    if [ "$action" = install ]; then
        # Asked as the installer asks: on the terminal, and only when the output goes to it.
        if [ -t 1 ] && { : < /dev/tty; } 2>/dev/null; then
            printf "Install for WSL's Linux? [y/N] "
            answer=""
            read -r answer < /dev/tty || answer=""  # read drops the spaces around it
            case "$(printf '%s' "$answer" | tr 'A-Z' 'a-z')" in
                y|yes) echo ;;
                *) echo "Nothing was changed."; exit 0 ;;
            esac
        else
            echo "There's no terminal to ask on, so nothing was changed. Run ./install.sh in a terminal to answer."
            exit 0
        fi
    fi
fi

problems=0
report=""
add() {
    report="$report$1
"
}
# One check line: mark, label padded to the installer's column, detail.
check() {
    add "$(printf '  %s %-22s %s' "$1" "$2" "$3")"
}

python=""
store=""  # Windows: a Microsoft Store Python was passed over
older=""  # Windows: the version of the first other Python found, too old
for candidate in python3 python python3.14 python3.13 python3.12; do
    found=$(command -v "$candidate" 2>/dev/null) || continue
    if [ -n "$windows" ]; then
        # The Microsoft Store's python and python3 in WindowsApps: aliases that offer to install Python, passed over.
        case "$found" in */[Ww][Ii][Nn][Dd][Oo][Ww][Ss][Aa][Pp][Pp][Ss]/*) store=1; continue ;; esac
    fi
    if "$found" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
        python=$found
        if [ -n "$windows" ]; then
            # Git Bash finds a program by a name without .exe, which uv can't use (uv's own python3.12 launcher, for one):
            # the interpreter's own path instead, as uv finds it. Written without a newline, and any CR dropped.
            # One that can't say is left to `uv python find` below.
            python=$("$found" -c 'import sys; sys.stdout.write(sys.executable)' 2>/dev/null) || python=""
            python=${python%"$(printf '\r')"}
            # A Python that turns out to be the Microsoft Store's is passed over too.
            case "$python" in *[\\/][Ww][Ii][Nn][Dd][Oo][Ww][Ss][Aa][Pp][Pp][Ss][\\/]*) python=""; store=1; continue ;; esac
        fi
        break
    fi
    if [ -n "$windows" ] && [ -z "$older" ]; then
        older=$("$found" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null) || older=""
    fi
done
# A Python uv manages, which needn't be on the PATH (`uv python install 3.12`); `find` never downloads one.
if [ -z "$python" ] && command -v uv >/dev/null 2>&1; then
    python=$(uv python find '>=3.12' 2>/dev/null) || python=""
    if [ -n "$windows" ]; then
        # uv also finds the Microsoft Store's Python in WindowsApps, after every other kind: passed over too.
        case "$python" in *[\\/][Ww][Ii][Nn][Dd][Oo][Ww][Ss][Aa][Pp][Pp][Ss][\\/]*) python=""; store=1 ;; esac
    fi
fi
if [ -n "$python" ]; then
    version=$("$python" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
    check ✓ "Python $version" "needs 3.12 or later"
else
    seen=""
    if [ -n "$windows" ]; then
        # Any Python tried, as python.exe on its own is the usual name on Windows; the Store's isn't one of them.
        seen=$older
    elif found=$(command -v python3 2>/dev/null); then
        seen=$("$found" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null) || seen=""
    fi
    # A Python that is only too old is named before the Store's: it is the one the user runs, and can upgrade.
    if [ -n "$seen" ]; then
        check ✗ "Python $seen" "needs 3.12 or later"
    elif [ -n "$store" ]; then
        check ✗ "Python" "the Microsoft Store's Python can't be used"
    else
        check ✗ "Python" "not found"
    fi
    add "       fix: install Python 3.12 or later (https://www.python.org/downloads/, or: uv python install 3.12)"
    problems=$((problems + 1))
fi

if command -v uv >/dev/null 2>&1; then
    check ✓ uv "installs kaiusap"
else
    check ✗ uv "not found"
    if [ -n "$windows" ]; then
        add "       fix: install uv: winget install --id=astral-sh.uv -e, then open a new terminal"
    else
        add "       fix: install uv: curl -LsSf https://astral.sh/uv/install.sh | sh, then open a new terminal"
    fi
    problems=$((problems + 1))
fi

if command -v rustc >/dev/null 2>&1 && rustc --version >/dev/null 2>&1; then
    check ✓ rustc "builds kaiusap's hook program"
elif command -v rustc >/dev/null 2>&1; then
    # Found but unusable, e.g. rustup with no default toolchain: the build would fail at the first change.
    check ✗ rustc "found, but rustc --version fails"
    add "       kaiusap's hook program is built with Rust."
    add "       fix: rustup default stable (or install Rust from https://rustup.rs), then open a new terminal"
    if [ -n "$python" ] && command -v uv >/dev/null 2>&1; then :; else problems=$((problems + 1)); fi
else
    check ✗ rustc "not found"
    add "       kaiusap's hook program is built with Rust."
    add "       fix: install Rust from https://rustup.rs, then open a new terminal"
    # With Python and uv present the installer runs anyway, so a missing rustc is listed with every other problem.
    if [ -n "$python" ] && command -v uv >/dev/null 2>&1; then :; else problems=$((problems + 1)); fi
fi

path_note=""
if [ -n "$windows" ]; then
    # rustc on Windows links with Microsoft's linker, which Git's own link.exe isn't: a tiny program is built and run,
    # in a folder made for it and removed after. The installer doesn't check this again.
    if command -v rustc >/dev/null 2>&1 && rustc --version >/dev/null 2>&1; then
        linked=1
        trial=$(mktemp -d 2>/dev/null) || trial=""
        if [ -n "$trial" ]; then
            printf 'fn main() {}\n' > "$trial/check.rs" &&
                rustc --edition=2021 -o "$trial/check.exe" "$trial/check.rs" >/dev/null 2>&1 &&
                "$trial/check.exe" && linked=0
            rm -rf "$trial"
        fi
        if [ "$linked" = 0 ]; then
            check ✓ "linker" "rustc builds a program"
        else
            check ✗ "linker" "rustc couldn't build a program"
            add "       rustc on Windows needs the Visual Studio C++ build tools to link."
            add "       fix: winget install Microsoft.VisualStudio.2022.BuildTools --override \"--passive --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended\", then open a new terminal"
            problems=$((problems + 1))
        fi
    fi
    # Reported only: the plugins name kaiusap by its full path, so it works without; the PATH is the user's to change.
    bin=$(cygpath -u "${USERPROFILE:-$HOME}" 2>/dev/null || printf '%s' "$HOME")/.local/bin
    lower() { printf '%s' "$1" | tr 'A-Z' 'a-z'; }
    case ":$(lower "$PATH"):" in
        *":$(lower "$bin"):"*|*":$(lower "$bin")/:"*) ;;
        *) path_note="$(printf '  %s %-22s %s' ! "~/.local/bin" "isn't on the PATH; kaiusap works without it")
       to run kaiusap by name in a terminal, add %USERPROFILE%\\.local\\bin to your user PATH yourself"
           add "$path_note" ;;
    esac
fi

if [ "$problems" -gt 0 ]; then
    echo "Checking this machine. Nothing is changed yet."
    printf '%s' "$report"
    echo
    if [ "$problems" -eq 1 ]; then echo "1 problem. Nothing was changed."; else echo "$problems problems. Nothing was changed."; fi
    echo "Fix them, then run ./install.sh again."
    exit 1
fi
if [ -n "$path_note" ]; then
    printf '%s\n\n' "$path_note"
fi

# The installer imports itself and kaiusap's checks from this checkout; the commands it runs must not (an installed
# kaiusap would import the checkout's code), so it puts the caller's PYTHONPATH back for them.
KAIUSAP_INSTALLER_PYTHONPATH="${PYTHONPATH-}"
if [ -n "$windows" ]; then
    # Python on Windows reads Windows paths, separated by ;.
    root=$(cygpath -w "$here")
    PYTHONPATH="$root;$root\\src${PYTHONPATH:+;$PYTHONPATH}"
    # The interpreter found here builds the version folder: a uv-managed one by its minor version's link.
    KAIUSAP_INSTALL_PYTHON=$(cygpath -w "$python")
    export KAIUSAP_INSTALL_PYTHON
else
    PYTHONPATH="$here:$here/src${PYTHONPATH:+:$PYTHONPATH}"
fi
export PYTHONPATH KAIUSAP_INSTALLER_PYTHONPATH
cd "$here" || exit 1
# tomlkit (format-preserving TOML) is the installer's own dependency, not kaiusap's. --quiet keeps uv's progress
# lines ("Installed 1 package") from the installer's first lines; uv still prints its errors.
exec uv run --quiet --no-project --python "$python" --with tomlkit python -m installer "$@"
