"""The programs kaiusap starts on Windows: found on the PATH only, never in the current folder, and a .cmd launcher's
arguments reach the program behind it unchanged, none read as commands by cmd.exe."""
import json
import os
from pathlib import Path
import sys

import pytest

from kaiusap import system
from kaiusap.adapters import daemon

pytestmark = pytest.mark.skipif(not system.WINDOWS, reason="Windows' program lookup and .cmd launchers")

# What a .cmd stand-in runs: it writes its arguments, as the program behind the launcher reads them, to its marker
# file and to stdout.
RECORD = """import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]), encoding="utf-8")
print(json.dumps(sys.argv[2:]))
"""
# Arguments cmd.exe would read as commands, redirections or variables if they weren't quoted.
AWKWARD = ["a&b", "%PATH%", "x|y", "<z>", "^", "100%", "a b", "(c)", "!d!"]


def stand_in(folder, name, marker):
    """A .cmd at `folder`/`name`, as npm installs a program, that records its arguments in `marker`."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "record.py"
    script.write_text(RECORD, encoding="utf-8")
    (folder / name).write_text(f'@"{sys.executable}" "{script}" "{marker}" %*\r\n', encoding="ascii")
    return folder / name


def env_with(path):
    return {**os.environ, "PATH": path}


def test_a_program_in_the_current_folder_or_a_relative_path_folder_never_runs(tmp_path, monkeypatch):
    here = tmp_path / "here"
    marker = tmp_path / "ran-from-here.json"
    stand_in(here, "claude.cmd", marker)
    stand_in(here / "bin", "claude.cmd", marker)
    monkeypatch.chdir(here)
    # Reachable only from the current folder: itself, ".", a relative folder, and a quoted empty entry.
    relative = os.pathsep.join([".", "bin", '""', str(tmp_path / "empty")])
    (tmp_path / "empty").mkdir()
    for path in (str(tmp_path / "empty"), relative):
        with pytest.raises(FileNotFoundError):
            system.run_command(["claude"], 10, env_with(path))
        assert system.which("claude", path) is None
    assert not marker.exists()
    elsewhere = tmp_path / "on-path"
    stand_in(elsewhere, "claude.cmd", tmp_path / "ran-from-path.json")
    code, out = system.run_command(["claude", "x"], 10, env_with(os.pathsep.join([relative, str(elsewhere)])))
    assert code == 0 and json.loads(out) == ["x"] and not marker.exists()


def test_a_cmd_launchers_arguments_reach_the_program_unchanged(tmp_path):
    marker = tmp_path / "args.json"
    folder = tmp_path / "bin"
    stand_in(folder, "claude.cmd", marker)
    code, out = system.run_command(["claude", *AWKWARD], 10, env_with(str(folder)))
    assert code == 0 and json.loads(out) == AWKWARD
    assert json.loads(marker.read_text(encoding="utf-8")) == AWKWARD
    assert not list(Path.cwd().glob("b")) and not list(folder.glob("z"))  # nothing ran or was redirected


def test_the_codex_proxy_gets_its_socket_path_unchanged(tmp_path):
    """A stand-in codex.cmd records its arguments and ends at once, so the connection fails; what it was given is
    what matters here."""
    marker = tmp_path / "proxy.json"
    folder = tmp_path / "bin"
    stand_in(folder, "codex.cmd", marker)
    socket_path = str(tmp_path / "a&b %PATH% x|y.sock")
    with pytest.raises(Exception):
        daemon.proxy_connect(socket_path, 5, env_with(str(folder)))
    assert json.loads(marker.read_text(encoding="utf-8")) == ["app-server", "proxy", "--sock", socket_path]
