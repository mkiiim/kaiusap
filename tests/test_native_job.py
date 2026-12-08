"""On Windows the native program holds the Python it starts in a job: Python ends with it, or at a hook's limit,
and a service Python started on purpose, through a tool that has ended, stays."""
import json
import os
import signal
import subprocess
import time

import pytest

from conftest import NATIVE
from kaiusap import system

pytestmark = pytest.mark.skipif(not system.WINDOWS, reason="only Windows uses jobs")

SERVICE = "import time; time.sleep(60)"
TOOL = f"""import subprocess, sys
print(subprocess.Popen([sys._base_executable, "-c", {SERVICE!r}], stdin=-3, stdout=STDOUT, stderr=-3,
                       creationflags=subprocess.DETACHED_PROCESS).pid, file=sys.stderr, flush=True)
"""
# Takes the place of kaiusap's Python: it starts the tool, says who runs, and does as the test asks.
STAND_IN = """import os, sys
if '__MARK__' not in os.environ and sys.argv[:1] == ['-m']:
    import json, subprocess, time
    if sys.orig_argv[3:4] == ['hook']:
        sys.stdin.buffer.read()
    holds = os.environ.get('HOLDS_STDOUT')
    tool = subprocess.run([sys._base_executable, '-c', TOOL_TEXT], stdin=-3, stdout=None if holds else -3,
                          stderr=-1, env=dict(os.environ, __MARK__='1'))
    path = os.environ['PIDS']
    with open(path + '.new', 'w') as out:
        json.dump([os.getpid(), os.getppid(), int(tool.stderr)], out)
    os.replace(path + '.new', path)
    time.sleep(float(os.environ['STAYS']))
    print('{"hookSpecificOutput": {"hookEventName": "x", "additionalContext": "note"}}', flush=True)
    os._exit(0)
"""


def read(path):
    """The file's JSON, once it is there and the rename that put it there has let go of it."""
    end = time.monotonic() + 8
    while True:
        try:
            return json.loads(path.read_text())
        except (FileNotFoundError, PermissionError):
            if time.monotonic() > end:
                raise
            time.sleep(.01)


class Running:
    """A process by its id and start time, so that a later process with the same id isn't taken for it."""

    def __init__(self, pid):
        self.pid, self.started = pid, system.process_started(pid)
        assert self.started

    def runs(self):
        return system.process_started(self.pid) == self.started

    def ends(self, seconds=3):
        end = time.monotonic() + seconds
        while self.runs() and time.monotonic() < end:
            time.sleep(.02)
        return not self.runs()


@pytest.fixture
def start(tmp_path, monkeypatch):
    started = []

    def start(arguments, stays, holds_stdout=False):
        tool = TOOL.replace("STDOUT", "None" if holds_stdout else "-3")
        (tmp_path / "sitecustomize.py").write_text(STAND_IN.replace("TOOL_TEXT", repr(tool)), encoding="utf-8")
        pids = tmp_path / "pids"
        pids.unlink(missing_ok=True)
        monkeypatch.setenv("PYTHONPATH", str(tmp_path))
        monkeypatch.setenv("PIDS", str(pids))
        monkeypatch.setenv("STAYS", str(stays))
        if holds_stdout:
            monkeypatch.setenv("HOLDS_STDOUT", "1")
        native = subprocess.Popen([str(NATIVE), *arguments], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        native.stdin.write(json.dumps({"session_id": "s1", "cwd": "C:/x", "source": "startup", "prompt": "hi",
                                       "transcript_path": "C:/x/s1.jsonl"}).encode())
        native.stdin.close()
        python, redirector, service = map(Running, read(pids))
        started.extend([python, redirector, service])
        return native, python, redirector, service
    yield start
    for process in started:
        if process.runs():
            os.kill(process.pid, signal.SIGTERM)


HOOKS = [("SessionStart", 3), ("UserPromptSubmit", 1)]


@pytest.mark.parametrize("event,limit", HOOKS)
@pytest.mark.parametrize("holds_stdout", [False, True])
def test_a_hook_that_succeeds_leaves_a_service_it_started(start, event, limit, holds_stdout):
    native, python, redirector, service = start(["hook", "claude", event], .3, holds_stdout)
    began = time.monotonic()
    out = native.stdout.read()  # ends when the native program does: the service has no hold on it
    assert native.wait(5) == 0 and time.monotonic() - began < limit
    assert json.loads(out)["hookSpecificOutput"]["additionalContext"] == "note"
    assert python.ends() and redirector.ends()
    time.sleep(.3)
    assert service.runs()


@pytest.mark.parametrize("event,limit", HOOKS)
@pytest.mark.parametrize("holds_stdout", [False, True])
def test_a_hook_past_its_limit_ends_python_and_leaves_the_service(start, event, limit, holds_stdout):
    began = time.monotonic()
    native, python, redirector, service = start(["hook", "claude", event], 30, holds_stdout)
    assert native.stdout.read() == b"" and native.wait(5) == 0
    assert time.monotonic() - began < limit + .5
    assert python.ends() and redirector.ends()
    time.sleep(.3)
    assert service.runs()


@pytest.mark.parametrize("arguments", [["hook", "claude", "SessionStart"], ["mcp", "claude"], ["who"]])
def test_killing_the_native_program_ends_python_and_leaves_the_service(start, arguments):
    native, python, redirector, service = start(arguments, 30)
    assert python.runs() and redirector.runs()
    native.kill()
    native.wait()
    assert python.ends() and redirector.ends()
    time.sleep(.3)
    assert service.runs()
