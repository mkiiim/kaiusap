"""The installer's world: the environment, every external command, every prompt and all
output go through one `Context`, so tests drive the whole flow with fakes and never touch the machine.

- `run(argv, limit, env, cwd) -> (exit code, output)`: the one runner. The real one starts each command in its own
  session (on Windows, its own process group), so a Ctrl-C at the terminal reaches the installer only, and the change
  in progress finishes.
- `ask(prompt) -> str`: the one input; raises EOFError when there is nothing to read.
- `write(text)`: the one output.
- HOME (USERPROFILE on Windows), KAIUSAP_HOME and PATH come from `environ`, never from the process.
"""
from datetime import datetime
import functools
import os
from pathlib import Path
import sys

from kaiusap import system

REPO = Path(__file__).resolve().parent.parent


class StepFailed(Exception):
    """A change that didn't finish: its reason and the command's output, if any."""

    def __init__(self, reason, output=""):
        super().__init__(reason)
        self.reason = reason
        self.output = output or ""


# The command each kind of run is run again with, and the one that undoes an install: written here only. Every
# text that says how to finish or retry a run reads ctx.again, which main sets from the options.
RUN = {"install": "./install.sh", "uninstall": "./install.sh --uninstall", "rollback": "./install.sh --rollback"}


class Stop(Exception):
    """The installer stops before any change, with its message and exit code."""

    def __init__(self, message, code=1):
        super().__init__(message)
        self.message = message
        self.code = code


# ----- Windows ------------------------------------------------------------------------------------------------

def windows_streams():
    """What the installer prints, as UTF-8 to a pipe or a file; a console takes any character as it is."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


class Terminal:
    """Prompts read from /dev/tty (on Windows, the console), so `curl … | sh` can still ask; without a terminal the
    installer changes nothing."""

    def __init__(self):
        try:
            self.tty = open("CONIN$" if system.WINDOWS else "/dev/tty", encoding="utf-8")
        except OSError:
            self.tty = None

    @property
    def interactive(self):
        return self.tty is not None and sys.stdout.isatty()

    def ask(self, prompt):
        sys.stdout.write(prompt)
        sys.stdout.flush()
        if self.tty is None:
            raise EOFError
        line = self.tty.readline()
        if not line:
            raise EOFError
        return line.rstrip("\n")


class Context:
    def __init__(self, environ=None, run=None, ask=None, write=None, interactive=False, repo=None, now=None,
                 python_version=None, windows=None, command_lines=None):
        self.environ = dict(os.environ if environ is None else environ)
        self.windows = system.WINDOWS if windows is None else windows
        self._command_lines = command_lines
        # install.sh put this checkout on PYTHONPATH for the installer alone; the commands it runs get the caller's.
        # The interpreter install.sh found, for a Windows version folder: the path it gave, so a uv-managed Python
        # is kept by its minor version's link.
        self.install_python = self.environ.pop("KAIUSAP_INSTALL_PYTHON", None) or getattr(sys, "_base_executable",
                                                                                          sys.executable)
        if "KAIUSAP_INSTALLER_PYTHONPATH" in self.environ:
            caller = self.environ.pop("KAIUSAP_INSTALLER_PYTHONPATH")
            if caller:
                self.environ["PYTHONPATH"] = caller
            else:
                self.environ.pop("PYTHONPATH", None)
        self._run = run or functools.partial(system.run_command, own_group=True, with_errors=True, errors="replace")
        self._ask = ask
        self.write = write or (lambda text: print(text, flush=True))
        self.interactive = interactive
        self.repo = Path(repo) if repo else REPO
        self.now = now or datetime.now
        self.python_version = tuple(python_version or sys.version_info[:3])
        self.home = Path(self.environ.get("USERPROFILE" if self.windows else "HOME") or Path.home())
        self.kaiusap_home = Path(self.environ.get("KAIUSAP_HOME") or self.home / ".kaiusap")
        self.stamp = system.local_stamp(self.now())  # one per run: every backup this run makes carries it
        self.stop_requested = False  # set by Ctrl-C while a change runs
        self.again = RUN["install"]  # the command this run is run again with: main sets it from the options

    # ----- the one runner, the one input ---------------------------------------------------------------

    def run(self, argv, limit=None, env=None, cwd=None):
        return self._run([str(a) for a in argv], limit, self.environ if env is None else env,
                         None if cwd is None else str(cwd))

    def ask(self, prompt):
        if self._ask is None:
            raise EOFError
        return self._ask(prompt)

    def say(self, *lines):
        for line in lines:
            self.write(line)

    # ----- the environment ---------------------------------------------------------------------------

    def command_lines(self):
        """Windows: every running program's command line, as `ps -axww -o args=` prints them elsewhere."""
        if self._command_lines is not None:
            return self._command_lines()
        from kaiusap.adapters.daemon import windows_args
        table = system.processes() or {}
        return [line for line in (windows_args(pid, table) for pid in table) if line]

    @property
    def bin_dir(self):
        """Where `uv tool install` puts `kaiusap`: UV_TOOL_BIN_DIR, else XDG_BIN_HOME, else ~/.local/bin. On Windows,
        ~/.local/bin, where the installer puts the launcher the plugins name."""
        if self.windows:
            return self.home / ".local" / "bin"
        given = self.environ.get("UV_TOOL_BIN_DIR") or self.environ.get("XDG_BIN_HOME")
        return Path(given) if given else self.home / ".local" / "bin"

    @property
    def kaiusap_bin(self):
        return self.bin_dir / ("kaiusap.exe" if self.windows else "kaiusap")

    def iso_now(self):
        return self.now().astimezone().isoformat(timespec="seconds")
