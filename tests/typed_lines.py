"""A resume line as kaiusap writes it on this machine, from how it is written on macOS and Linux."""
import shlex

from kaiusap import system


def as_typed(line):
    """`line`, a `cd <directory> && <command>` with POSIX quoting, as this machine writes it: unchanged on macOS
    and Linux; on native Windows PowerShell's `cd -ErrorAction Stop '<directory>'; <command>`, the directory in
    single quotes with each `'` doubled. A line with no `cd` is the same everywhere."""
    if not system.WINDOWS or not line.startswith("cd "):
        return line
    head, command = line.split(" && ", 1)
    directory = shlex.split(head)[1]
    return "cd -ErrorAction Stop '" + directory.replace("'", "''") + "'; " + command
