"""A fake program for tests: a Python body that runs by name, as the program it stands in for, on every system."""
import sys

from kaiusap import system

# Isolated and without site: a fake needs only the standard library, and starts faster without the rest.
# Its output keeps its "\n" line ends on Windows too, so every system reads the same bytes.
START = "-IS"
PREAMBLE = "import sys\nsys.stdout.reconfigure(newline='\\n')\n"


def fake_program(directory, name, body):
    """Write the program `name` into `directory`, running the Python `body` with its arguments in sys.argv[1:]:
    elsewhere a script with this interpreter's shebang, on Windows (which runs only .exe and .cmd files by name) a
    `name`.cmd starting `name`.py. Returns the path that runs it."""
    directory.mkdir(parents=True, exist_ok=True)
    if system.WINDOWS:
        script = directory / f"{name}.py"
        script.write_text(PREAMBLE + body + "\n", encoding="utf-8")
        program = directory / f"{name}.cmd"
        program.write_text(f'@echo off\r\n"{sys.executable}" {START} "{script}" %*\r\nexit /b %ERRORLEVEL%\r\n',
                           encoding="utf-8", newline="")
        return program
    program = directory / name
    program.write_text(f"#!{sys.executable} {START}\n" + PREAMBLE + body + "\n", encoding="utf-8")
    program.chmod(0o755)
    return program
