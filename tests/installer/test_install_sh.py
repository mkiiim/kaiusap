"""install.sh's own checks, run in a real shell with stand-ins for Python, uv and rustc: every problem in one list
before anything changes, and the installer started only when nothing stops it. macOS and Linux keep their texts; on
Windows (Git Bash) it also passes over the Microsoft Store's Python, checks that rustc can link, and reports whether
~/.local/bin is on the PATH; in WSL it asks first whether to install for WSL's Linux."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from kaiusap import system

ROOT = Path(__file__).resolve().parents[2]


def git_bash():
    git = shutil.which("git")
    for folder in Path(git).parents if git else ():
        if (folder / "bin" / "bash.exe").exists() and (folder / "usr" / "bin" / "bash.exe").exists():
            return folder
    return None


# Found here, before a test's PATH holds no program.
GIT = git_bash() if system.WINDOWS else None
# Git Bash's own bash, which takes the PATH as given; bin\bash.exe would put Git's folders ahead of it.
SHELL = str(GIT / "usr" / "bin" / "bash.exe") if GIT else shutil.which("sh")
TOOLS = {name: shutil.which(name) for name in ("dirname", "uname", "mktemp", "rm", "tr", "chmod")}
START = subprocess.Popen
REAL_RUSTC = shutil.which("rustc")

PYTHON = """#!/bin/sh
echo "$0 $*" >> "$STAND_LOG"
case "$2" in
    *sys.exit*) [ "$STAND_PYTHON" = ok ] ;;
    *print*) echo "$STAND_VERSION" ;;
    *sys.executable*) printf "%s${STAND_EXECUTABLE_END:-}" "${STAND_EXECUTABLE:-$0}" ;;  # its own path, as Python says it
esac
"""
UV = """#!/bin/sh
echo "uv $*" >> "$STAND_LOG"
case "$1" in
    python) [ -n "${STAND_UV_PYTHON:-}" ] && echo "$STAND_UV_PYTHON" ;;
    run) echo "installer started: $*"; echo "PYTHONPATH=$PYTHONPATH"; echo "KAIUSAP_INSTALLER_PYTHONPATH=$KAIUSAP_INSTALLER_PYTHONPATH"
         if [ -n "${KAIUSAP_INSTALL_PYTHON:-}" ]; then echo "KAIUSAP_INSTALL_PYTHON=$KAIUSAP_INSTALL_PYTHON"; fi ;;
esac
"""
RUSTC = """#!/bin/sh
echo "rustc $*" >> "$STAND_LOG"
case "$*" in
    *--version*) [ "$STAND_RUSTC" != broken ] ;;
    *-o*)
        [ "$STAND_LINKER" = ok ] || { echo "error: linker link.exe not found" >&2; exit 1; }
        out=$3; printf '#!/bin/sh\\necho ran >> "$STAND_LOG"\\n' > "$out"; chmod +x "$out"
        echo "trial folder: $(cygpath -w "$(dirname "$out")" 2>/dev/null || dirname "$out")" >> "$STAND_LOG" ;;
esac
"""
UNAME = "#!/bin/sh\necho MINGW64_NT-10.0-22631\n"  # Git Bash's, for a macOS or Linux machine to check the Windows texts
# macOS and Linux: this machine's system name, and a kernel release no WSL kernel has, unless a test gives either
# (run in WSL, the real release would name Microsoft).
ELSEWHERE_UNAME = """#!/bin/sh
case "$1" in
    -r) echo "${STAND_RELEASE:-6.8.0-52-generic}" ;;
    *) if [ -n "${STAND_SYSTEM:-}" ]; then echo "$STAND_SYSTEM"; else exec "%s" "$@"; fi ;;
esac
"""
CYGPATH = "#!/bin/sh\necho \"$2\"\n"


def stand_in(folder, name, text):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8", newline="\n")
    (folder / name).chmod(0o755)


def run(tmp_path, monkeypatch, have=("python3", "uv", "rustc"), windows=False, path_has_bin=False, args=("--plan",),
        **settings):
    """install.sh with only the stand-ins `have` and the shell's own tools on the PATH; (exit code, output, log)."""
    environ, log = machine(tmp_path, have, windows, path_has_bin, settings)
    monkeypatch.setattr(subprocess, "Popen", lambda argv, *a, **o: START(argv, *a, **o) if argv[0] == SHELL else None)
    done = subprocess.run([SHELL, str(ROOT / "install.sh"), *args], capture_output=True, env=environ, timeout=60,
                          stdin=subprocess.DEVNULL)
    return done.returncode, done.stdout.decode("utf-8").replace("\r\n", "\n"), log.read_text()


def machine(tmp_path, have, windows, path_has_bin, settings):
    """The stand-ins, the tools and the environment install.sh runs with; (environment, log)."""
    bins = tmp_path / "stand-ins"
    for name in have:
        stand_in(bins, name, {"uv": UV, "rustc": RUSTC}.get(name, PYTHON))
    if GIT:
        tools = [str(GIT / "usr" / "bin")]  # Git Bash's own: no Python, uv or rustc among them
    else:
        (tmp_path / "tools").mkdir()
        for name, found in TOOLS.items():
            if found and name != "uname":
                (tmp_path / "tools" / name).symlink_to(found)
        if windows:
            stand_in(tmp_path / "tools", "uname", UNAME)
            stand_in(tmp_path / "tools", "cygpath", CYGPATH)
        else:
            stand_in(tmp_path / "tools", "uname", ELSEWHERE_UNAME % TOOLS["uname"])
        tools = [str(tmp_path / "tools")]
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    first = [settings.pop("PATH_FIRST")] if "PATH_FIRST" in settings else []
    path = [*first, str(bins), *([str(home / ".local" / "bin")] if path_has_bin else []), *tools]
    log = tmp_path / "log"
    log.write_text("")
    environ = {"PATH": os.pathsep.join(path), "HOME": str(home), "USERPROFILE": str(home),
               "STAND_LOG": str(log), "STAND_PYTHON": "ok", "STAND_VERSION": "3.12", "STAND_LINKER": "ok",
               "SystemRoot": os.environ.get("SystemRoot", ""), **settings}
    return environ, log


elsewhere = pytest.mark.skipif(system.WINDOWS, reason="macOS and Linux")
on_windows = pytest.mark.skipif(not system.WINDOWS, reason="Windows, in Git Bash")
HEAD = "Checking this machine. Nothing is changed yet.\n"
PYTHON_FIX = "       fix: install Python 3.12 or later (https://www.python.org/downloads/, or: uv python install 3.12)\n"
CURL = "       fix: install uv: curl -LsSf https://astral.sh/uv/install.sh | sh, then open a new terminal\n"
WINGET = "       fix: install uv: winget install --id=astral-sh.uv -e, then open a new terminal\n"
RUST = "       kaiusap's hook program is built with Rust.\n"
RUST_FIX = "       fix: install Rust from https://rustup.rs, then open a new terminal\n"
RUSTUP_FIX = "       fix: rustup default stable (or install Rust from https://rustup.rs), then open a new terminal\n"
LINKER = ("  ✗ linker                 rustc couldn't build a program\n"
          "       rustc on Windows needs the Visual Studio C++ build tools to link.\n"
          "       fix: winget install Microsoft.VisualStudio.2022.BuildTools --override \"--passive --wait --add "
          "Microsoft.VisualStudio.Workload.VCTools --includeRecommended\", then open a new terminal\n")
STORE_LINE = "  ✗ Python                 the Microsoft Store's Python can't be used\n"
NOTE = ("  ! ~/.local/bin           isn't on the PATH; kaiusap works without it\n"
        "       to run kaiusap by name in a terminal, add %USERPROFILE%\\.local\\bin to your user PATH yourself\n")


def stop(n):
    return f"\n{'1 problem' if n == 1 else f'{n} problems'}. Nothing was changed.\nFix them, then run ./install.sh again.\n"


# ----- macOS and Linux: today's texts, exactly -----------------------------------------------------------------------

@elsewhere
def test_with_everything_the_installer_starts(tmp_path, monkeypatch):
    code, out, log = run(tmp_path, monkeypatch)
    bins = tmp_path / "stand-ins"
    assert code == 0 and out.splitlines() == [
        f"installer started: run --quiet --no-project --python {bins}/python3 "
        "--with tomlkit python -m installer --plan",
        f"PYTHONPATH={ROOT}:{ROOT}/src", "KAIUSAP_INSTALLER_PYTHONPATH="]
    assert "rustc -" not in log.replace("rustc --version", "")  # nothing is built elsewhere


@elsewhere
@pytest.mark.parametrize("case,have,settings,expected", [
    ("no python", ("uv", "rustc"), {}, HEAD + "  ✗ Python                 not found\n" + PYTHON_FIX + "  ✓ uv                     installs kaiusap\n"
     "  ✓ rustc                  builds kaiusap's hook program\n" + stop(1)),
    ("old python", ("python3", "uv", "rustc"), {"STAND_PYTHON": "old", "STAND_VERSION": "3.10"},
     HEAD + "  ✗ Python 3.10            needs 3.12 or later\n" + PYTHON_FIX + "  ✓ uv                     installs kaiusap\n"
     "  ✓ rustc                  builds kaiusap's hook program\n" + stop(1)),
    ("no uv", ("python3", "rustc"), {}, HEAD + "  ✓ Python 3.12            needs 3.12 or later\n  ✗ uv                     not found\n" + CURL
     + "  ✓ rustc                  builds kaiusap's hook program\n" + stop(1)),
    ("nothing", (), {}, HEAD + "  ✗ Python                 not found\n" + PYTHON_FIX + "  ✗ uv                     not found\n" + CURL
     + "  ✗ rustc                  not found\n" + RUST + RUST_FIX + stop(3)),
    ("broken rustc, no uv", ("python3", "rustc"), {"STAND_RUSTC": "broken"}, HEAD + "  ✓ Python 3.12            needs 3.12 or later\n"
     "  ✗ uv                     not found\n" + CURL + "  ✗ rustc                  found, but rustc --version fails\n" + RUST + RUSTUP_FIX + stop(2)),
], ids=lambda value: value if isinstance(value, str) and len(value) < 30 else "")
def test_every_problem_is_listed_in_todays_words(tmp_path, monkeypatch, case, have, settings, expected):
    code, out, log = run(tmp_path, monkeypatch, have=have, **settings)
    assert (code, out) == (1, expected)
    assert "installer started" not in out


@elsewhere
def test_without_rustc_the_installer_still_starts_and_lists_it_itself(tmp_path, monkeypatch):
    code, out, _ = run(tmp_path, monkeypatch, have=("python3", "uv"))
    assert code == 0 and out.startswith("installer started")


# ----- Windows: what Git Bash's checks add ----------------------------------------------------------------------------

def windows_run(tmp_path, monkeypatch, **options):
    if not system.WINDOWS and not all(TOOLS.values()):
        pytest.skip("this system's shell tools aren't all found")
    return run(tmp_path, monkeypatch, windows=True, **options)


def test_windows_starts_the_installer_with_windows_paths_and_builds_one_trial_program(tmp_path, monkeypatch):
    code, out, log = windows_run(tmp_path, monkeypatch, path_has_bin=True)
    lines = out.splitlines()
    assert code == 0 and len(lines) == 4
    assert lines[0].startswith("installer started: run --quiet --no-project --python ")
    # the interpreter, for the version folder, as a Windows path
    assert lines[3].startswith("KAIUSAP_INSTALL_PYTHON=") and lines[3].replace("\\", "/").endswith("/stand-ins/python3")
    root = lines[1].removeprefix("PYTHONPATH=").split(";")
    assert len(root) == 2 and root[1] == root[0] + "\\src" and ":" not in lines[1].replace(":\\", "")
    built = [line for line in log.splitlines() if line.startswith("rustc --edition=2021 -o ")]
    assert len(built) == 1 and log.splitlines()[-1] != "ran" and "ran" in log.splitlines()
    trial = Path(next(line for line in log.splitlines() if line.startswith("trial folder: ")).removeprefix("trial folder: "))
    assert trial.name and not trial.exists()  # the trial's folder is removed


def test_windows_lists_a_linker_that_doesnt_link_with_the_others(tmp_path, monkeypatch):
    code, out, _ = windows_run(tmp_path, monkeypatch, have=("python3", "rustc"), path_has_bin=True, STAND_LINKER="none")
    assert (code, out) == (1, HEAD + "  ✓ Python 3.12            needs 3.12 or later\n  ✗ uv                     not found\n" + WINGET
                           + "  ✓ rustc                  builds kaiusap's hook program\n" + LINKER + stop(2))


def test_windows_stops_for_a_linker_alone(tmp_path, monkeypatch):
    code, out, _ = windows_run(tmp_path, monkeypatch, path_has_bin=True, STAND_LINKER="none")
    assert code == 1 and LINKER in out and out.endswith(stop(1)) and "installer started" not in out


def test_windows_reports_local_bin_missing_from_the_path_and_goes_on(tmp_path, monkeypatch):
    code, out, _ = windows_run(tmp_path, monkeypatch)
    assert code == 0 and out.startswith(NOTE + "\ninstaller started")
    code, out, _ = windows_run(tmp_path / "with-a-problem", monkeypatch, have=("python3", "rustc"))
    assert code == 1 and NOTE in out and out.endswith(stop(1))  # listed with the problems, never counted as one


def test_windows_passes_over_the_microsoft_stores_python(tmp_path, monkeypatch):
    store = tmp_path / "Microsoft" / "WindowsApps"
    stand_in(store, "python3", PYTHON)
    stand_in(store, "python", PYTHON)
    store_path = {"PATH_FIRST": str(store)}
    code, out, log = windows_run(tmp_path, monkeypatch, have=("uv", "rustc"), path_has_bin=True, **store_path)
    assert code == 1 and STORE_LINE in out and PYTHON_FIX in out  # it would have passed the version check
    assert "WindowsApps" not in log
    stand_in(tmp_path / "real", "python3", PYTHON)
    code, out, log = windows_run(tmp_path / "uv-finds-one", monkeypatch, have=("uv", "rustc"), path_has_bin=True,
                                 STAND_UV_PYTHON=str(tmp_path / "real" / "python3"), **store_path)
    assert code == 0 and out.splitlines()[0].replace("\\", "/").endswith(
        "/real/python3 --with tomlkit python -m installer --plan") and "WindowsApps" not in log


@on_windows
def test_git_bash_with_the_real_rustc_links(tmp_path, monkeypatch):
    rustc = REAL_RUSTC
    if rustc is None:
        pytest.skip("rustc isn't installed")
    run(tmp_path, monkeypatch, have=("python3", "uv"), path_has_bin=True)  # the stand-ins for Python and uv
    # The real rustc's folder after the stand-ins: the trial program needs the real linker.
    environ_path = os.pathsep.join([str(tmp_path / "stand-ins"), str(Path(rustc).parent), str(GIT / "usr" / "bin")])
    done = subprocess.run([SHELL, str(ROOT / "install.sh"), "--plan"], capture_output=True, timeout=120, stdin=subprocess.DEVNULL,
                          env={**os.environ, "PATH": environ_path, "HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
                               "STAND_LOG": str(tmp_path / "log"), "STAND_PYTHON": "ok", "STAND_VERSION": "3.12",
                               "SystemRoot": os.environ["SystemRoot"], "RUSTUP_HOME": os.environ.get("RUSTUP_HOME", ""),
                               "RUSTUP_TOOLCHAIN": os.environ.get("RUSTUP_TOOLCHAIN", ""), "TEMP": str(tmp_path),
                               "TMP": str(tmp_path)})
    out = done.stdout.decode("utf-8")
    assert done.returncode == 0 and "installer started" in out and "linker" not in out, out


def test_windows_takes_local_bin_on_the_path_whatever_its_case(tmp_path, monkeypatch):
    home_bin = str(tmp_path / "home" / ".local" / "bin")
    code, out, _ = windows_run(tmp_path, monkeypatch, PATH_FIRST=home_bin.upper() if system.WINDOWS else home_bin)
    assert code == 0 and "~/.local/bin" not in out


def test_cygwin_is_refused_before_anything(tmp_path, monkeypatch):
    stand_in(tmp_path / "cygwin", "uname", "#!/bin/sh\necho CYGWIN_NT-10.0\n")
    if not system.WINDOWS and not all(TOOLS.values()):
        pytest.skip("this system's shell tools aren't all found")
    code, out, log = run(tmp_path, monkeypatch, PATH_FIRST=str(tmp_path / "cygwin"))
    assert code == 1 and out == "" and log == ""


STORE = "C:/Users/x/AppData/Local/Microsoft/WindowsApps/PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0/python.exe"


@pytest.mark.parametrize("found", [STORE, STORE.replace("/", "\\"), STORE.replace("WindowsApps", "windowsapps")])
def test_windows_passes_over_a_store_python_uv_finds(tmp_path, monkeypatch, found):
    code, out, log = windows_run(tmp_path, monkeypatch, have=("uv", "rustc"), path_has_bin=True, STAND_UV_PYTHON=found)
    assert code == 1 and STORE_LINE + PYTHON_FIX in out and out.endswith(stop(1))
    assert "WindowsApps" not in log.replace("uv python find", "") and "windowsapps" not in log


OLD_PYTHON = """#!/bin/sh
echo "$0 $*" >> "$STAND_LOG"
case "$2" in
    *sys.exit*) exit 1 ;;
    *print*) echo 3.10 ;;
esac
"""


@pytest.mark.parametrize("name", ["python", "python3"])
@pytest.mark.parametrize("store_from", ["path", "uv"])
def test_windows_names_an_older_python_before_the_stores(tmp_path, monkeypatch, name, store_from):
    """An older python.exe, the usual name on Windows, or python3, beside the Store's: the older one is named, being
    the one the user runs and can upgrade; the fix line covers both."""
    stand_in(tmp_path / "older", name, OLD_PYTHON)
    # The Store's under the other name: one of the same name first on the PATH would hide the older one.
    stand_in(tmp_path / "Microsoft" / "WindowsApps", "python3" if name == "python" else "python", PYTHON)
    first = os.pathsep.join([str(tmp_path / "Microsoft" / "WindowsApps"), str(tmp_path / "older")])
    settings = {"PATH_FIRST": first} if store_from == "path" else {"PATH_FIRST": str(tmp_path / "older"),
                                                                    "STAND_UV_PYTHON": STORE}
    code, out, _ = windows_run(tmp_path, monkeypatch, have=("uv", "rustc"), path_has_bin=True, **settings)
    assert code == 1 and "  ✗ Python 3.10            needs 3.12 or later\n" + PYTHON_FIX in out and STORE_LINE not in out


def test_windows_names_the_store_when_it_hides_an_older_python_of_the_same_name(tmp_path, monkeypatch):
    stand_in(tmp_path / "older", "python3", OLD_PYTHON)
    stand_in(tmp_path / "Microsoft" / "WindowsApps", "python3", PYTHON)
    first = os.pathsep.join([str(tmp_path / "Microsoft" / "WindowsApps"), str(tmp_path / "older")])
    code, out, _ = windows_run(tmp_path, monkeypatch, have=("uv", "rustc"), path_has_bin=True, PATH_FIRST=first)
    assert code == 1 and STORE_LINE + PYTHON_FIX in out  # the shell finds only the first python3


def test_windows_without_any_python_says_not_found(tmp_path, monkeypatch):
    code, out, _ = windows_run(tmp_path, monkeypatch, have=("uv", "rustc"), path_has_bin=True)
    assert code == 1 and "  ✗ Python                 not found\n" + PYTHON_FIX in out


@elsewhere
def test_elsewhere_a_python_uv_finds_is_taken_wherever_it_is(tmp_path, monkeypatch):
    stand_in(tmp_path / "WindowsApps", "python3", PYTHON)
    code, out, _ = run(tmp_path, monkeypatch, have=("uv", "rustc"), STAND_UV_PYTHON=str(tmp_path / "WindowsApps" / "python3"))
    assert code == 0 and out.splitlines()[0].endswith("WindowsApps/python3 --with tomlkit python -m installer --plan")


def test_windows_names_the_first_older_python_it_tries(tmp_path, monkeypatch):
    stand_in(tmp_path / "older", "python3", OLD_PYTHON)
    stand_in(tmp_path / "oldest", "python", OLD_PYTHON.replace("echo 3.10", "echo 3.9"))
    first = os.pathsep.join([str(tmp_path / "older"), str(tmp_path / "oldest")])
    code, out, _ = windows_run(tmp_path, monkeypatch, have=("uv", "rustc"), path_has_bin=True, PATH_FIRST=first)
    assert code == 1 and "  ✗ Python 3.10            needs 3.12 or later\n" in out  # python3 is tried first


@elsewhere
def test_elsewhere_only_python3_names_an_older_version_as_before(tmp_path, monkeypatch):
    stand_in(tmp_path / "older", "python", OLD_PYTHON.replace("echo 3.10", "echo 2.7"))
    code, out, log = run(tmp_path, monkeypatch, have=("uv", "rustc"), PATH_FIRST=str(tmp_path / "older"))
    assert code == 1 and "  ✗ Python                 not found\n" + PYTHON_FIX in out
    # As today, the old python is asked only whether it is 3.12 or later, never for its version.
    assert [line for line in log.splitlines() if "/older/python " in line] == [
        f"{tmp_path / 'older' / 'python'} -c import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"]


# ----- WSL: an install for WSL's Linux is asked about first ------------------------------------------------------------

WARNING = ("This is Linux in WSL. ./install.sh here installs kaiusap for this Linux, not for Windows:\n"
           "Claude Code and Codex on Windows won't use it. To install for Windows, run ./install.sh in Git Bash,\n"
           "which comes with Git for Windows (https://git-scm.com/downloads/win).\n\n")
NO_TERMINAL = "There's no terminal to ask on, so nothing was changed. Run ./install.sh in a terminal to answer.\n"
QUESTION = "Install for WSL's Linux? [y/N] "
# What WSL gives: its variable (WSL 2 here; env -i clears it), or only its kernel's release (WSL 2, WSL 1).
WSL = {"variable": {"WSL_DISTRO_NAME": "Ubuntu"}, "WSL 2 kernel": {"STAND_RELEASE": "6.18.58.1-microsoft-standard-WSL2"},
       "WSL 1 kernel": {"STAND_RELEASE": "4.4.0-19041-Microsoft"}}


def on_a_terminal(tmp_path, answer, args=(), output_to_a_file=False, **settings):
    """install.sh on a pseudo-terminal that is its controlling terminal, `answer` typed ahead; (exit code, output, log)."""
    import pty
    import select
    import signal
    environ, log = machine(tmp_path, ("python3", "uv", "rustc"), False, False, settings)
    argv = [SHELL, str(ROOT / "install.sh"), *args]
    if output_to_a_file:
        environ["STAND_OUT"] = str(tmp_path / "out")
        argv = [SHELL, "-c", 'exec "$0" "$@" > "$STAND_OUT"', *argv]
    pid, fd = pty.fork()
    if pid == 0:
        import termios
        terminal = termios.tcgetattr(0)
        terminal[3] &= ~termios.ECHO  # what is typed isn't shown back
        termios.tcsetattr(0, termios.TCSANOW, terminal)
        os.execve(argv[0], argv, environ)
    out, end = b"", time.monotonic() + 30
    try:
        while time.monotonic() < end:
            ready, _, _ = select.select([fd], [], [], 1)
            if ready:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                if not out:  # typed once install.sh has started, so after echo is off
                    os.write(fd, answer.encode() + b"\n")
                out += chunk
    except OSError:  # the terminal closes when install.sh ends
        pass
    finally:
        if time.monotonic() >= end:
            os.kill(pid, signal.SIGKILL)
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        os.close(fd)
    text = (tmp_path / "out").read_text() if output_to_a_file else out.decode("utf-8").replace("\r\n", "\n")
    return code, text, log.read_text()


@elsewhere
@pytest.mark.parametrize("given", list(WSL))
def test_wsl_with_no_terminal_warns_and_changes_nothing(tmp_path, monkeypatch, given):
    code, out, log = run(tmp_path, monkeypatch, args=(), **WSL[given])
    assert (code, out, log) == (0, WARNING + NO_TERMINAL, "")


@elsewhere
@pytest.mark.parametrize("answer", ["y", "YES", " y "])
def test_wsl_answered_yes_goes_on_to_the_checks_and_the_installer(tmp_path, answer):
    code, out, log = on_a_terminal(tmp_path, answer, **WSL["variable"])
    bins = tmp_path / "stand-ins"
    assert code == 0 and out.splitlines() == [*WARNING.splitlines(), QUESTION,
        f"installer started: run --quiet --no-project --python {bins}/python3 --with tomlkit python -m installer",
        f"PYTHONPATH={ROOT}:{ROOT}/src", "KAIUSAP_INSTALLER_PYTHONPATH="]
    assert "uv run" in log


@elsewhere
@pytest.mark.parametrize("answer", ["n", "", "yep"])
def test_wsl_answered_anything_else_changes_nothing(tmp_path, answer):
    code, out, log = on_a_terminal(tmp_path, answer, **WSL["WSL 2 kernel"])
    assert (code, out, log) == (0, WARNING + QUESTION + "Nothing was changed.\n", "")


@elsewhere
def test_wsl_with_its_output_going_to_a_file_doesnt_ask(tmp_path):
    code, out, log = on_a_terminal(tmp_path, "y", output_to_a_file=True, **WSL["variable"])
    assert (code, out, log) == (0, WARNING + NO_TERMINAL, "")


@elsewhere
def test_wsl_plan_warns_and_goes_on_without_asking(tmp_path, monkeypatch):
    code, out, log = run(tmp_path, monkeypatch, **WSL["variable"])
    assert code == 0 and out.startswith(WARNING + "installer started: ") and out.splitlines()[4].endswith("-m installer --plan")


@elsewhere
@pytest.mark.parametrize("option", ["--uninstall", "--rollback", "-h", "--help"])
def test_wsl_uninstall_rollback_and_help_go_on_without_a_word(tmp_path, monkeypatch, option):
    code, out, log = run(tmp_path, monkeypatch, args=(option,), **WSL["variable"])
    assert code == 0 and out.startswith("installer started: ") and out.splitlines()[0].endswith(f"-m installer {option}")


@elsewhere
@pytest.mark.parametrize("system,release", [("Linux", "6.8.0-52-generic"), ("Darwin", "24.1.0")])
@pytest.mark.parametrize("args", [(), ("--plan",)])
def test_linux_and_macos_go_straight_on_as_before(tmp_path, monkeypatch, system, release, args):
    code, out, log = run(tmp_path, monkeypatch, args=args, STAND_SYSTEM=system, STAND_RELEASE=release)
    bins = tmp_path / "stand-ins"
    assert code == 0 and out.splitlines() == [
        f"installer started: run --quiet --no-project --python {bins}/python3 "
        f"--with tomlkit python -m installer{' --plan' if args else ''}",
        f"PYTHONPATH={ROOT}:{ROOT}/src", "KAIUSAP_INSTALLER_PYTHONPATH="]


def test_git_bash_is_never_taken_for_wsl(tmp_path, monkeypatch):
    code, out, _ = windows_run(tmp_path, monkeypatch, path_has_bin=True, args=(), **WSL["variable"], **WSL["WSL 2 kernel"])
    assert code == 0 and out.startswith("installer started: ") and "WSL" not in out


# ----- Windows: opened from File Explorer, the window waits for Enter ---------------------------------------------------
# Git for Windows opens a .sh file in a new mintty window, as `bash --login -i <file>`, and the window closes when that
# shell ends. These run install.sh in a real, hidden mintty the same way: mintty runs the shell itself, interactive. A
# mintty always gives its shell a terminal, so a readable /dev/tty can't be taken away while the other three hold.

MINTTY = str(GIT / "usr" / "bin" / "mintty.exe") if GIT else None
PROMPT = "Press Enter to close this window."
# the stand-in installer, ended by `exit`, or one that waits for Ctrl-C (a native Python, as the real one is)
EXITING_UV = '#!/bin/sh\necho "uv $*" >> "$STAND_LOG"\ncase "$1" in run) echo "installer started"; exit "$STAND_EXIT" ;; esac\n'
WAITING_UV = """#!/bin/sh
echo "uv $*" >> "$STAND_LOG"
case "$1" in run) exec "$STAND_REAL_PYTHON" -c '
import os, sys, time
note = os.path.join(os.path.dirname(os.environ["STAND_LOG"]), "installer")
open(note, "w").write("waiting")
try:
    print("installer waiting", flush=True)
    time.sleep(30)
except KeyboardInterrupt:
    open(note, "a").write(", stopped by Ctrl-C")
    print("installer stopped", flush=True)
    sys.exit(1)
' ;; esac
"""


def in_a_window(tmp_path, command, have=("python3", "uv", "rustc"), uv=EXITING_UV, keys=(), exit_code=0, uname=None,
                profile=""):
    """install.sh run by `command` in a hidden mintty. Each key goes once its text is in the stand-ins' log or the
    stand-in installer's note: Enter, Ctrl-C ("\\x03") or "close", a close request as the window's X sends. mintty writes
    its own log only when it ends. Returns what the window showed, the exit status of the window's shell (from its
    .bashrc, read by an interactive bash only), whether the window was open when each key went, and that shell's pid."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    environ, log = machine(tmp_path, have, False, True, {})
    if "uv" in have:
        stand_in(tmp_path / "stand-ins", "uv", uv)
    if uname:
        stand_in(tmp_path / "first", "uname", uname)
        environ["PATH"] = os.pathsep.join([str(tmp_path / "first"), environ["PATH"]])
    status, pid = tmp_path / "status", tmp_path / "shell-pid"
    (tmp_path / "home" / ".bashrc").write_text(f'cat /proc/$$/winpid > "{pid.as_posix()}"\n'
                                               f"trap 'echo $? > \"{status.as_posix()}\"' EXIT\n{profile}", newline="\n")
    environ.update(STAND_EXIT=str(exit_code), STAND_REAL_PYTHON=sys.executable, SystemRoot=os.environ["SystemRoot"])
    shown = tmp_path / "window"
    argv = [MINTTY, "--nodaemon", "-w", "hide", "--log", str(shown), "-e",
            *[str(ROOT / "install.sh") if part == "install.sh" else part for part in command]]
    window = START(argv, env=environ)  # the Popen found before the tests guard it
    note, opened = tmp_path / "installer", []
    try:
        handle = None
        for _ in range(200):
            found = []
            def each(hwnd, _):
                owner = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
                if owner.value == window.pid and not user32.GetParent(hwnd):
                    found.append(hwnd)
                return True
            user32.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(each), 0)
            if found:
                handle = found[0]
                break
            time.sleep(0.05)
        for wait_for, key in keys:
            end = time.monotonic() + 30
            while time.monotonic() < end and wait_for not in log.read_text() + (note.read_text() if note.exists() else ""):
                time.sleep(0.1)
            time.sleep(1)  # the installer's last lines, and the prompt
            opened.append(window.poll() is None)
            if key == "close":
                user32.PostMessageW(handle, 0x0010, 0, 0)  # WM_CLOSE
            else:
                user32.PostMessageW(handle, 0x0102, ord(key), 0)  # WM_CHAR
        window.wait(timeout=30)
    finally:
        if window.poll() is None:
            window.kill()
    text = shown.read_text(encoding="utf-8", errors="replace") if shown.exists() else ""
    return (text, int(status.read_text()) if status.exists() else None, opened,
            int(pid.read_text()) if pid.exists() else None)


def running(pid):
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32")
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    kernel32.CloseHandle(handle)
    return code.value == 259  # STILL_ACTIVE


@on_windows
@pytest.mark.parametrize("exit_code", [0, 3])
def test_opened_as_explorer_opens_it_the_window_waits_for_enter_and_keeps_the_exit_code(tmp_path, exit_code):
    text, status, opened, _ = in_a_window(tmp_path, ["/usr/bin/bash", "-i", "install.sh", "--plan"],
                                          keys=[("uv run", "\r")], exit_code=exit_code)
    assert opened == [True] and status == exit_code
    assert "installer started" in text and text.rstrip().endswith(PROMPT)


@on_windows
def test_an_early_stop_waits_too(tmp_path):
    text, status, opened, _ = in_a_window(tmp_path, ["/usr/bin/bash", "-i", "install.sh"], have=("python3", "rustc"),
                                          keys=[("rustc --version", "\r")])
    assert opened == [True] and status == 1
    assert "1 problem. Nothing was changed." in text and text.rstrip().endswith(PROMPT)


@on_windows
@pytest.mark.parametrize("missing,command,uname", [
    ("an interactive shell", ["/usr/bin/bash", "install.sh", "--plan"], None),
    ("mintty as the parent", ["/usr/bin/bash", "-c", "bash -i install.sh --plan; exit $?"], None),
    ("Git Bash", ["/usr/bin/bash", "-i", "install.sh", "--plan"], "#!/bin/sh\necho Linux\n"),
])
def test_with_any_one_missing_the_window_closes_by_itself(tmp_path, missing, command, uname):
    text, _, _, _ = in_a_window(tmp_path, command, uname=uname)
    assert "installer started" in text and PROMPT not in text


@on_windows
def test_ctrl_c_stops_the_installer_and_the_window_still_waits(tmp_path):
    text, status, opened, _ = in_a_window(tmp_path, ["/usr/bin/bash", "-i", "install.sh", "--plan"], uv=WAITING_UV,
                                          keys=[("waiting", "\x03"), ("stopped", "\r")])
    assert opened == [True, True] and (tmp_path / "installer").read_text() == "waiting, stopped by Ctrl-C"
    assert status == 130 and "installer stopped" in text and text.rstrip().endswith(PROMPT)


@on_windows
def test_ctrl_c_at_the_prompt_closes_the_window_with_the_exit_code(tmp_path):
    text, status, opened, _ = in_a_window(tmp_path, ["/usr/bin/bash", "-i", "install.sh", "--plan"],
                                          keys=[("uv run", "\x03")], exit_code=3)
    assert opened == [True] and status == 3 and text.rstrip().endswith(PROMPT)


@on_windows
def test_closing_the_waiting_window_ends_its_shell(tmp_path):
    _, _, opened, shell = in_a_window(tmp_path, ["/usr/bin/bash", "-i", "install.sh", "--plan"], keys=[("uv run", "close")])
    assert opened == [True] and shell and not running(shell)


@on_windows
def test_the_users_aliases_and_functions_reach_neither_the_check_nor_install_sh(tmp_path):
    """The window's shell is a login bash, with the user's profile read first; install.sh runs as typed regardless."""
    profile = ("uname() { echo Linux; }\nsh() { echo 'the sh function ran'; }\nrm() { echo 'the rm function ran'; }\n"
               "alias cd='echo the cd alias ran'\nset -o nounset\n")
    text, status, opened, _ = in_a_window(tmp_path, ["/usr/bin/bash", "-i", "install.sh", "--plan"],
                                          keys=[("uv run", "\r")], profile=profile)
    assert opened == [True] and status == 0 and "installer started" in text and text.rstrip().endswith(PROMPT)
    assert "function ran" not in text and "alias ran" not in text
    assert "rustc --edition=2021 -o " in (tmp_path / "log").read_text()  # the trial build ran, and its folder was removed


def test_the_guards_own_names_in_the_environment_change_nothing(tmp_path, monkeypatch):
    # an sh first on the PATH, which a typed run never starts by name: it stops a run that would start itself again
    stand_in(tmp_path / "first", "sh", '#!/bin/sh\necho "sh started by name" >> "$STAND_LOG"\nexit 9\n')
    code, out, log = windows_run(tmp_path, monkeypatch, path_has_bin=True, PATH_FIRST=str(tmp_path / "first"),
                                 kaiusap_held="1", kaiusap_parent="/usr/bin/mintty", kaiusap_status="7")
    assert code == 0 and out.startswith("installer started: ") and PROMPT not in out
    assert "sh started by name" not in log


# ----- Windows: the Python found is handed on by its own path -----------------------------------------------------------
# Git Bash finds a program by a name without .exe (uv's python3.12 launcher in ~/.local/bin, for one), which uv can't
# open; the interpreter's own path, as uv finds it, is what uv and the version folder get.

@pytest.mark.parametrize("ending", ["", r"\r\n"], ids=["bare", "CRLF"])
def test_windows_hands_on_the_interpreters_own_path_not_the_name_it_was_found_by(tmp_path, monkeypatch, ending):
    own = tmp_path / "managed" / "python.exe"
    stand_in(own.parent, own.name, PYTHON)
    code, out, log = windows_run(tmp_path, monkeypatch, have=("python3.12", "uv", "rustc"), path_has_bin=True,
                                 STAND_EXECUTABLE=str(own), STAND_EXECUTABLE_END=ending)
    lines = out.splitlines()
    assert code == 0 and "\r" not in out
    assert lines[0] == (f"installer started: run --quiet --no-project --python {own} "
                        "--with tomlkit python -m installer --plan")
    assert lines[3] == f"KAIUSAP_INSTALL_PYTHON={own}"
    assert "sys.stdout.write(sys.executable)" in log


def test_windows_passes_over_a_python_whose_own_path_is_the_stores(tmp_path, monkeypatch):
    store = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0\python.exe"
    code, out, _ = windows_run(tmp_path, monkeypatch, path_has_bin=True, STAND_EXECUTABLE=store)
    assert code == 1 and STORE_LINE in out and "installer started" not in out


@elsewhere
def test_elsewhere_the_python_found_is_used_as_found(tmp_path, monkeypatch):
    code, out, log = run(tmp_path, monkeypatch, STAND_EXECUTABLE="/somewhere/else/python3")
    assert code == 0
    assert out.startswith(f"installer started: run --quiet --no-project --python {tmp_path / 'stand-ins'}/python3 ")
    assert "sys.executable" not in log
