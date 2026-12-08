"""The programs kaiusap starts end when its Python does, on Windows, and leave what they started on purpose."""
import ast
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from conftest import NATIVE
from kaiusap import system

SOURCE = Path(system.__file__).parent
windows = pytest.mark.skipif(not system.WINDOWS, reason="a program's children need a job only on Windows")

# A tool that starts a service as its first act, says who both are, and then never ends.
TOOL = """import json, os, subprocess, sys, time
service = subprocess.Popen([sys._base_executable, '-c', 'import time; time.sleep(60)'], stdin=-3, stdout=-3, stderr=-3,
                           creationflags=subprocess.DETACHED_PROCESS)
with open(os.environ['PIDS'] + '.new', 'w') as out:
    json.dump([os.getpid(), service.pid], out)
os.replace(os.environ['PIDS'] + '.new', os.environ['PIDS'])
time.sleep(60)
"""
STARTS = {
    "run_command": "from kaiusap.system import run_command; run_command([sys._base_executable, '-c', TOOL], 50)",
    "native_record": "import time; from kaiusap import hooks; hooks.native_record(TOOL_PROGRAM, 'x', 'y', {}, time.monotonic() + 50)",
    "popen": "from kaiusap import system; system.popen([sys._base_executable, '-c', TOOL]).wait()",
}


def read(path):
    """The file's JSON, once it is there and the rename that put it there has let go of it."""
    end = time.monotonic() + 10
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
    """Run Python code that starts the tool: (the process started, Python, the tool, the service)."""
    found = []
    pids, python = tmp_path / "pids", tmp_path / "python"
    monkeypatch.setenv("PIDS", str(pids))
    monkeypatch.setenv("PYTHONPATH", str(SOURCE.parent))

    def start(code, arguments=()):
        setup = (f"import json, os, sys; TOOL = {TOOL!r}; open({str(python) + '.new'!r}, 'w').write(str(os.getpid())); "
                 f"os.replace({str(python) + '.new'!r}, {str(python)!r})\n")
        if "TOOL_PROGRAM" in code:
            # native_record runs a program by its path with its own arguments: Python, told what to do by its environment.
            (tmp_path / "site").mkdir(exist_ok=True)
            (tmp_path / "site" / "sitecustomize.py").write_text(
                "import os\nif os.environ.get('AS_TOOL'):\n    del os.environ['AS_TOOL']\n    exec(os.environ['TOOL_TEXT'])\n")
            monkeypatch.setenv("TOOL_TEXT", TOOL)
            setup += ("TOOL_PROGRAM = sys._base_executable; os.environ['AS_TOOL'] = '1'; "
                      f"os.environ['PYTHONPATH'] = {str(tmp_path / 'site')!r}\n")
        child = subprocess.Popen([sys.executable, "-c", setup + code, *arguments], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        tool, service = read(pids)
        found.extend([Running(read(python)), Running(tool), Running(service)])
        return child, *found
    yield start
    for process in found:
        if process.runs():
            os.kill(process.pid, signal.SIGTERM)


@windows
@pytest.mark.parametrize("how", STARTS)
def test_a_tool_that_never_ends_goes_with_python_and_its_service_stays(start, how):
    child, python, tool, service = start(STARTS[how])
    assert tool.runs()
    os.kill(python.pid, signal.SIGTERM)
    assert python.ends() and tool.ends()
    time.sleep(.3)
    assert service.runs()


@windows
def test_a_tool_still_running_when_python_ends_by_itself_goes_with_it(start):
    child, python, tool, service = start("from kaiusap import system; import time; "
                                         "system.popen([sys._base_executable, '-c', TOOL]); time.sleep(1.5); sys.exit(64)")
    assert child.wait(10) == 64  # the job never changes Python's own exit code
    assert tool.ends()
    time.sleep(.3)
    assert service.runs()


@windows
def test_a_tools_own_time_limit_ends_it_and_leaves_its_service(start):
    child, python, tool, service = start("import subprocess; from kaiusap.system import run_command\n"
                                         "try: run_command([sys._base_executable, '-c', TOOL], 1.5)\n"
                                         "except subprocess.TimeoutExpired: sys.exit(5)")
    assert child.wait(10) == 5 and tool.ends()
    time.sleep(.3)
    assert service.runs()


@windows
def test_a_tool_runs_all_the_same_when_windows_refuses_the_job(monkeypatch):
    monkeypatch.setattr(system, "_tools", False, raising=False)
    done = system.run([sys.executable, "-c", "print('ran')"], capture_output=True, text=True, timeout=20)
    assert (done.returncode, done.stdout) == (0, "ran\n")


@windows
def test_a_hook_at_its_limit_takes_its_stuck_tool_and_leaves_the_service(tmp_path, monkeypatch):
    pids = tmp_path / "pids"
    (tmp_path / "sitecustomize.py").write_text(
        "import os, sys\nif sys.orig_argv[1:4] == ['-m', 'kaiusap', 'hook']:\n"
        "    from kaiusap.system import run_command\n"
        f"    run_command([sys._base_executable, '-c', {TOOL!r}], 50)\n")
    monkeypatch.setenv("PIDS", str(pids))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(tmp_path), str(SOURCE.parent)]))
    began = time.monotonic()
    native = subprocess.Popen([str(NATIVE), "hook", "claude", "UserPromptSubmit"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    native.stdin.write(json.dumps({"session_id": "s1", "cwd": "C:/x", "prompt": "hi"}).encode())
    native.stdin.close()
    tool, service = map(Running, read(pids))
    try:
        assert native.stdout.read() == b"" and native.wait(5) == 0 and time.monotonic() - began < 1.5
        assert tool.ends()
        time.sleep(.3)
        assert service.runs()
    finally:
        for process in (tool, service):
            if process.runs():
                os.kill(process.pid, signal.SIGTERM)


@pytest.mark.parametrize("options", [{}, {"text": True}, {"input": "caf\u00e9\n", "text": True, "encoding": "utf-8"},
                                     {"input": b"a\x00b"}, {"stdin": subprocess.DEVNULL}])
def test_run_gives_what_subprocess_gives(options):
    code = "import sys; d = sys.stdin.buffer.read(); sys.stdout.buffer.write(d); sys.stderr.write('e'); sys.exit(3)"
    argv = [sys.executable, "-c", code]
    options = {"stdin": subprocess.DEVNULL, **options} if "input" not in options else options
    ours = system.run(argv, capture_output=True, timeout=20, **options)
    theirs = subprocess.run(argv, capture_output=True, timeout=20, **options)
    assert (ours.args, ours.returncode, ours.stdout, ours.stderr) == (argv, 3, theirs.stdout, theirs.stderr)


def test_run_raises_what_subprocess_raises():
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        system.run([sys.executable, "-c", "import time; print('x', flush=True); time.sleep(30)"], capture_output=True,
                   text=True, timeout=1.5)
    assert caught.value.timeout == 1.5
    with pytest.raises((OSError, AssertionError)):  # AssertionError: the tests' own guard on commands
        system.run(["no-such-program-here"], timeout=1)


def test_every_program_is_started_through_system():
    """A program started any other way would outlive kaiusap's Python on Windows."""
    found = []
    for path in sorted(SOURCE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                    and (node.func.value.id, node.func.attr) in {("subprocess", name) for name in
                         ("run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput")}
                    | {("os", name) for name in ("system", "popen", "startfile", "spawnv", "spawnl", "spawnve")}):
                found.append(f"{path.relative_to(SOURCE).as_posix()}: {node.func.value.id}.{node.func.attr}")
    assert sorted(found) == ["system.py: subprocess.Popen", "system.py: subprocess.run"]
