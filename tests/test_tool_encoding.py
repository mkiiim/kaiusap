"""On Windows the output of the programs kaiusap runs is read as UTF-8, whatever the code page; output that
isn't UTF-8 is a failed call."""
import json
import os
import subprocess
import sys
import time

import pytest

from kaiusap import hooks, system
from kaiusap.adapters import adapter_class
from kaiusap.adapters.daemon import Deadline, DaemonError, find_daemon
from kaiusap.system import run_command

windows = pytest.mark.skipif(not system.WINDOWS, reason="elsewhere the locale's encoding is used")

STAND_IN = """import os, sys
there = os.path.dirname(os.path.abspath(__file__))
read = lambda name: open(os.path.join(there, name), 'rb').read()
if sys.argv[1:2] == ['__hook_record']:
    with open(os.path.join(there, 'in'), 'wb') as given:
        given.write(sys.stdin.buffer.read())
sys.stderr.buffer.write(read('err'))
sys.stdout.buffer.write(read('out'))
"""


@pytest.fixture
def says(tmp_path, monkeypatch):
    """Stand-in claude, codex and opencode programs that print exact bytes."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "stand_in.py").write_text(STAND_IN, encoding="utf-8")
    for name in ("claude", "codex", "opencode"):
        launcher = f'@"{sys._base_executable}" -S "%~dp0..\\stand_in.py" %*\n'
        (tmp_path / "bin" / f"{name}.cmd").write_text(launcher, encoding="ascii")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    def says(out, err=b""):
        (tmp_path / "out").write_bytes(out)
        (tmp_path / "err").write_bytes(err)
    return says


def listing():
    return adapter_class("claude")(None, environ=dict(os.environ)).listing()


def rows(*names):
    return [{"pid": n, "sessionId": str(n), "name": name, "cwd": f"C:/x/{name}"} for n, name in enumerate(names)]


NAMES = ["plain", "Zo\u00eb", "\u65e5\u672c", "\u00c1ngel", "\U0001f600"]  # the UTF-8 of \u00c1 has a byte code page 1252 lacks


@windows
@pytest.mark.parametrize("name", [*NAMES, "all"], ids=ascii)
def test_names_and_folders_arrive_whole(says, name):
    wanted = rows(*NAMES) if name == "all" else rows(name)
    says(json.dumps(wanted, ensure_ascii=False).encode())
    assert listing() == wanted


@windows
@pytest.mark.parametrize("raw", [b"Zo\xeb", b"\x81", b"\xe6\x97", b"\xed\xa0\x80"], ids=ascii)
def test_output_that_is_not_utf8_is_a_failed_call(says, raw):
    says(b'[{"pid": 1, "sessionId": "s", "cwd": "C:/x/' + raw + b'"}]')
    with pytest.raises(ValueError):
        run_command(["claude", "agents", "--json"], 20)
    assert listing() is False


@windows
def test_error_output_in_another_code_page_changes_nothing(says):
    says(json.dumps(rows("Zo\u00eb"), ensure_ascii=False).encode(), b"Zo\x89 \x81")
    assert listing() == rows("Zo\u00eb")


@windows
def test_line_ends_are_translated(says):
    says(b"a\r\nb\rc\n\r\n")
    assert run_command(["claude"], 20) == (0, "a\nb\nc\n\n")


@windows
def test_the_daemons_socket_path_arrives_whole(says, tmp_path):
    path = tmp_path / "\u65e5\u672c-Zo\u00eb.sock"
    path.write_bytes(b"")
    says(json.dumps({"socketPath": str(path), "appServerVersion": "0.1"}, ensure_ascii=False).encode())
    assert find_daemon(run_command, Deadline(20), dict(os.environ)) == (str(path), "0.1")
    says(b'{"socketPath": "\xeb"}')
    with pytest.raises(DaemonError, match="failed: UnicodeDecodeError"):
        find_daemon(run_command, Deadline(20), dict(os.environ))


def native_record(tmp_path, payload):
    hooks.native_record(str(tmp_path / "bin" / "claude.cmd"), "claude", "x", payload, time.monotonic() + 20)


@windows
def test_a_prompt_reaches_the_native_record_whole(says, tmp_path):
    says(b'{"recorded": true}\n')
    payload = {"prompt": "Zo\u00eb \u65e5\u672c \U0001f600 \ud800\r\nx"}
    native_record(tmp_path, payload)
    given = (tmp_path / "in").read_bytes()
    assert given.isascii() and json.loads(given) == payload


@windows
def test_the_native_records_answer_is_read_as_utf8(says, tmp_path):
    says('{"recorded": true, "x": "\u00c1"}'.encode())
    native_record(tmp_path, {})
    says(b'{"recorded": true, "x": "\xeb"}')
    with pytest.raises(ValueError):
        native_record(tmp_path, {})


def test_macos_and_linux_read_as_before(monkeypatch):
    seen = []

    def run(argv, **options):
        seen.append((argv, {name: value for name, value in options.items() if name != "timeout" and value is not None}))
        return subprocess.CompletedProcess(argv, 0, '{"recorded": true}', "")
    monkeypatch.setattr(system, "run", run)
    monkeypatch.setattr(system, "WINDOWS", False)
    assert run_command(["claude"], 5) == (0, '{"recorded": true}')
    hooks.native_record("entry", "claude", "x", {}, time.monotonic() + 5)
    assert seen == [(["claude"], {"capture_output": True, "text": True, "stdin": subprocess.DEVNULL}),
                    (["entry", "__hook_record", "claude", "x"], {"input": "{}", "text": True, "capture_output": True})]
