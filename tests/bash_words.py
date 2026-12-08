"""The words bash makes of a command kaiusap prints for the user to paste: the check that a path in it stays whole."""
import os
import subprocess
from subprocess import Popen  # bash is run on purpose, past the tests' guard on commands: it is the shell checked

from skips import BASH


def words(command, home):
    """The words bash gives the programs `command` runs, one list for the whole line, with each `&&` kept as a word:
    bash prints them with printf instead of running them, `~` expanding to `home`."""
    line = 'printf "%s\\n" ' + command.replace(" && ", " '&&' ")
    process = Popen([BASH, "--noprofile", "--norc", "-c", line], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env={**os.environ, "HOME": str(home)})
    out, err = process.communicate(timeout=30)
    assert process.returncode == 0, err.decode(errors="replace")
    return out.decode("utf-8").splitlines()
