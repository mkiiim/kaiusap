"""Why a test doesn't run on a system: one mark per cause, with its reason, for every test it applies to."""

import os
from pathlib import Path
import shutil
import tempfile

import pytest

from kaiusap import system

# The bash a user pastes kaiusap's commands into: Git Bash on Windows (never the bash.exe that starts WSL), else the
# one on the PATH.
BASH = (next((str(p) for p in [Path(os.environ.get("ProgramFiles", ""), "Git", "bin", "bash.exe")] if p.exists()), None)
        if system.WINDOWS else shutil.which("bash"))
no_bash = pytest.mark.skipif(not BASH, reason="no bash to split the printed commands: Git Bash on Windows, bash "
                                              "elsewhere")

NO_TMUX = "Windows has no tmux"
no_tmux = pytest.mark.skipif(system.WINDOWS, reason=NO_TMUX)
no_opencode = pytest.mark.skipif(system.WINDOWS, reason="OpenCode isn't supported on native Windows yet; the "
                                                        "installer refuses it there")
posix_launcher = pytest.mark.skipif(system.WINDOWS, reason="on Windows the plugins name kaiusap.exe by its full path, "
                                                           "so this POSIX launcher isn't used there; Windows' launcher "
                                                           "is tested in test_launcher.py")
no_tzset = pytest.mark.skipif(system.WINDOWS, reason="Windows has no time.tzset, so the test can't set the time zone "
                                                     "it checks against")
windows_ancestry = pytest.mark.skipif(system.WINDOWS, reason="on Windows the MCP server finds its Claude ancestor in "
                                                             "Windows' process table, which no fake can stand in for; "
                                                             "that walk is tested in test_claude.py")
unix_inbox = pytest.mark.skipif(system.WINDOWS, reason="Claude's inbox is a Unix socket on macOS and Linux and a named "
                                                       "pipe on Windows; the pipe's delivery is tested in "
                                                       "test_claude_tokens.py")


def may_link():
    """Whether this process may make a symbolic link; Windows allows it only to an elevated process or in Developer
    Mode."""
    with tempfile.TemporaryDirectory() as folder:
        try:
            os.symlink(os.path.join(folder, "target"), os.path.join(folder, "link"))
        except OSError:
            return False
    return True


no_links = pytest.mark.skipif(not may_link(), reason="this process may not make a symbolic link: Windows allows it "
                                                     "only to an elevated process or in Developer Mode")
