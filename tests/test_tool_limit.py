"""system.run beside subprocess.run: the same results, and on Windows a time limit that holds whatever keeps the
tool's output open."""
import ctypes
import gc
import json
import os
import random
import signal
import subprocess
import sys
import threading
import time

import pytest

from kaiusap import hooks, system
from kaiusap.system import run_command
from test_tools import Running, read

windows = pytest.mark.skipif(not system.WINDOWS, reason="elsewhere this is subprocess.run itself")
PYTHON = [sys.executable, "-S", "-c"]

WRITER = r'''
import os, random, sys, time
seed, out, err, how, reads, code, stop = eval(sys.argv[1])
r = random.Random(seed)
def blob(n):
    return ("a\u00e9\u2615\r\n\r\n\rb" * (n // 10 + 1)).encode()[:n]
if reads == "all":
    sys.stdin.buffer.read()
elif reads == "part":
    os.read(0, 1000)
elif reads == "slow":
    while os.read(0, 60000):
        time.sleep(.0005)
jobs = [[1, memoryview(blob(out))], [2, memoryview(blob(err))]]
while any(len(left) for _, left in jobs):
    for job in jobs if how != "one after" else [next(j for j in jobs if len(j[1]))]:
        if len(job[1]):
            n = {"bytes": 1, "bursts": r.choice([1, 7, 4095, 4096, 4097, 65536]), "alternate": 8192}.get(how, 1 << 20)
            job[1] = job[1][os.write(job[0], job[1][:n]):]
    if stop and r.random() < .02:
        os.close(stop)
        jobs = [j for j in jobs if j[0] != stop]
        stop = 0
os._exit(code)
'''


def outcome(function, argv, options):
    try:
        done = function(argv, **options)
        return done.args, done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired as exc:
        return exc.cmd, exc.timeout, exc.output, exc.stdout, exc.stderr
    except Exception as exc:
        return type(exc), str(exc)


@pytest.mark.parametrize("part", range(4))
def test_random_programs_give_what_subprocess_gives(part):
    seed = int(os.environ.get("TOOL_SEED", 0)) or random.randrange(1 << 30)
    print("TOOL_SEED =", seed)  # shown when it fails: the same seed gives the same cases
    r = random.Random(seed + part)
    for _ in range(15):
        how = r.choice(["bytes", "bursts", "alternate", "one after"])
        sizes = [r.choice([0, 1, 4095, 4096, 4097, r.randrange(70000), r.randrange(1 << 20)]) for _ in "oe"]
        sizes = [size % 1000 if how == "bytes" else min(size, 200000) if how == "bursts" else size for size in sizes]
        given = r.choice([None, b"", r.randbytes(r.choice([1, 4096, 70000, 500000]))])
        mode = r.choice([{}, {"encoding": "utf-8", "errors": "replace"}, {"text": True, "errors": "replace"}, {"encoding": "latin-1"}])
        options = {"capture_output": True, "timeout": 60, **mode}
        if given is None:
            options["stdin"] = subprocess.DEVNULL
        else:
            options["input"] = given if not mode else "a\nb\r\nc\r\u00e9" * (len(given) // 8)
        about = (r.randrange(1 << 30), *sizes, how, r.choice(["all", "slow", "part", "none"]),
                 r.choice([0, 1, 255, 256, 70000]) if system.WINDOWS else r.choice([0, 1, 255]), r.choice([0, 0, 0, 1, 2]))
        argv = [*PYTHON, WRITER, repr(about)]
        assert outcome(system.run, argv, options) == outcome(subprocess.run, argv, options), (seed, part, about, mode)


NOTHING = "import sys; sys.stdout.write(sys.stdin.read()); sys.exit(3)"
SLEEPS = "import sys, time; sys.stdout.write('so far'); sys.stdout.flush(); time.sleep(20)"


@pytest.mark.parametrize("code,options", [
    (NOTHING, {"input": b"x", "stdin": -3}), (NOTHING, {"capture_output": True, "stdout": -1}),
    (NOTHING, {"capture_output": True, "stderr": -2}), (NOTHING, {"input": b"x", "text": True, "capture_output": True}),
    (NOTHING, {"input": "\u2615", "encoding": "ascii", "capture_output": True}), (NOTHING, {"nope": 1, "stdin": -3}),
    (NOTHING, {"text": True, "universal_newlines": False, "capture_output": True, "stdin": -3}),
    (NOTHING, {"encoding": "nope", "capture_output": True, "stdin": -3}),
    (NOTHING, {"input": bytearray(b"ab"), "capture_output": True}), (NOTHING, {"input": memoryview(b"ab"), "capture_output": True}),
    (NOTHING, {"input": "", "capture_output": True}), (NOTHING, {"stdin": -1, "stdout": -1, "stderr": -2}),
    (NOTHING, {"bufsize": 0, "input": b"ab", "capture_output": True}), (NOTHING, {"universal_newlines": True, "input": "a\n", "stdout": -1}),
    (SLEEPS, {"timeout": 1.5, "capture_output": True, "stdin": -3}), (SLEEPS, {"timeout": 1.5, "encoding": "utf-8", "stdout": -1, "stdin": -3}),
    (SLEEPS, {"timeout": 0, "stdin": -3, "stdout": -1}),
], ids=str)
def test_each_option_and_exception_is_subprocesss(code, options):
    argv = [*PYTHON, code]
    ours, theirs = outcome(system.run, argv, options), outcome(subprocess.run, argv, options)
    assert ours == theirs
    if options.get("timeout"):
        assert ours[2] in (b"so far", "so far")  # what it wrote before its limit


@windows
def test_nothing_is_lost_when_a_program_writes_and_ends_at_once():
    for code in ("import os; os.write(1, bytes(range(256)) * 256); os._exit(7)",
                 "import os; os.write(2, b'e' * 4096); os.write(1, b'o' * 4096); os._exit(0)"):
        theirs = outcome(subprocess.run, [*PYTHON, code], {"capture_output": True, "stdin": -3})
        for _ in range(60):
            assert outcome(system.run, [*PYTHON, code], {"capture_output": True, "stdin": -3, "timeout": 60}) == theirs


HOLDER = ("import os, subprocess, sys; subprocess.Popen([sys._base_executable, '-S', '-c', "
          "'import os, time; time.sleep(%s); os.write(1, b\"late\")'], stdin=-3); os.write(1, b'own'); os._exit(5)")


@windows
def test_a_program_that_ended_is_waited_for_while_something_holds_its_output():
    done = system.run([*PYTHON, HOLDER % 1], capture_output=True, stdin=-3, timeout=20)
    assert (done.returncode, done.stdout) == (5, b"ownlate")  # the holder really held it


@windows
def test_the_limit_holds_while_something_holds_the_output_of_a_program_that_ended():
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        system.run([*PYTHON, HOLDER % 6], capture_output=True, stdin=-3, timeout=1)
    assert time.monotonic() - began < 1.5 and (caught.value.stdout, caught.value.timeout) == (b"own", 1)


@windows
def test_what_a_program_wrote_last_before_its_limit_is_read_once_it_has_ended(monkeypatch):
    def limit(process, left, data, timeout):  # it runs out just as the program writes, with nothing read so far
        time.sleep(1)
        raise subprocess.TimeoutExpired(process.args, timeout)
    monkeypatch.setattr(system, "_exchange", limit, raising=False)
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        system.run([*PYTHON, SLEEPS], capture_output=True, stdin=-3, timeout=1)
    assert caught.value.stdout == b"so far"


def test_text_input_reaches_the_program_as_subprocess_sends_it():
    code = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    code = code.replace(".buffer.read())", ".buffer.read().hex().encode())")
    for options in ({"text": True}, {"encoding": "utf-8"}, {"errors": "replace"}):
        options = {"input": "a\nb\r\nc\r", "stdout": -1, **options}
        assert outcome(system.run, [*PYTHON, code], options) == outcome(subprocess.run, [*PYTHON, code], options)


@windows
def test_the_limit_holds_for_a_program_that_closed_its_output_and_names_the_limit_it_was_given():
    code = "import os, time; os.close(1); os.close(2); time.sleep(20)"
    for options in ({"capture_output": True}, {}):
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            system.run([*PYTHON, code], stdin=-3, timeout=.8, **options)
        assert caught.value.timeout == .8


@windows
def test_waiting_costs_little_processor_time():
    began = time.process_time()
    system.run([*PYTHON, "import time; time.sleep(3)"], capture_output=True, stdin=-3, timeout=20)
    assert time.process_time() - began < .3


@windows
def test_the_limit_holds_for_input_nobody_reads(tmp_path):
    (tmp_path / "bin").mkdir()
    entry = tmp_path / "bin" / "codex.cmd"  # a stand-in for the native program, which never reads its input
    entry.write_text(f'@"{sys._base_executable}" -S -c "import time; time.sleep(5)"\n')
    for size in (10, 300000):
        began = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            hooks.native_record(str(entry), "codex", "x", {"prompt": "x" * size}, time.monotonic() + .6)
        assert time.monotonic() - began < .9


@windows
@pytest.mark.parametrize("raised", [KeyboardInterrupt, RuntimeError])
@pytest.mark.parametrize("options", [{"stdin": -3}, {"input": b"x" * 300000}], ids=["output held", "input unread"])
def test_an_exception_ends_the_program_and_closes_every_pipe(monkeypatch, raised, options):
    started = []
    popen = system.popen
    monkeypatch.setattr(system, "popen", lambda *a, **o: started.append(popen(*a, **o)) or started[0])

    def stop(signum, frame):
        raise raised("stop")
    before = signal.signal(signal.SIGINT, stop)
    timer = threading.Timer(.8, signal.raise_signal, [signal.SIGINT])
    timer.start()
    began = time.monotonic()
    try:
        with pytest.raises(raised):
            system.run([*PYTHON, (HOLDER % 5).replace("os._exit(5)", "__import__('time').sleep(20)")],
                       capture_output=True, timeout=20, **options)
    finally:
        timer.cancel()
        signal.signal(signal.SIGINT, before)
    assert time.monotonic() - began < 1.5
    process, = started
    assert process.poll() is not None and all(pipe.closed for pipe in (process.stdin, process.stdout, process.stderr) if pipe)


def handles():
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    count = ctypes.c_ulong()
    kernel32.GetProcessHandleCount(ctypes.c_void_p(kernel32.GetCurrentProcess()), ctypes.byref(count))
    return count.value


@windows
def test_threads_at_once_neither_mix_nor_hold_each_other_up(tmp_path):
    stop, wrong = threading.Event(), []
    with open(tmp_path / "ours", "w+") as ours:  # a handle that a pipe closed twice could close
        ours.write("keep")
        ours.flush()

        def long():
            while not stop.is_set():
                system.run([*PYTHON, "import time; time.sleep(2)"], input=b"", capture_output=True, timeout=20)

        def short(n):
            for i in range(10):
                began = time.monotonic()
                done = system.run([*PYTHON, "import sys; print(sys.stdin.read() * 50)"], input=f"<{n}.{i}>", text=True,
                                  capture_output=True, timeout=20)
                # An end of its pipe in another's program would keep it from ending until that one does.
                if done.stdout != f"<{n}.{i}>" * 50 + "\n" or time.monotonic() - began > 1.5:
                    wrong.append((n, i, done.stdout[:20], time.monotonic() - began))
        longs = [threading.Thread(target=long) for _ in range(2)]
        shorts = [threading.Thread(target=short, args=[n]) for n in range(6)]
        for thread in longs + shorts:
            thread.start()
        for thread in shorts:
            thread.join()
        stop.set()
        for thread in longs:
            thread.join()
        ours.seek(0)
        assert not wrong and ours.read() == "keep"


@windows
def test_limits_leave_no_threads_and_no_handles_while_their_output_is_held():
    def limit():
        with pytest.raises(subprocess.TimeoutExpired):
            system.run([*PYTHON, HOLDER % 12], capture_output=True, input=b"x" * 10000, timeout=.2)
        gc.collect()
    limit()
    limit()  # what a first call loads stays
    threads, count = threading.active_count(), handles()
    for _ in range(20):
        limit()
    assert threading.active_count() == threads and handles() <= count + 2


NODE = '''import json, os, subprocess, sys, time
if sys.argv[1] == "outer":
    sys.exit(subprocess.call([sys._base_executable, "-S", __file__, "inner"]))
holds = os.environ["HOLDS"] == "1"
service = subprocess.Popen([sys._base_executable, "-S", "-c", "import time; time.sleep(30)"], stdin=-3,
                           stdout=None if holds else -3, stderr=None if holds else -3, creationflags=0x8)
with open(os.environ["PIDS"] + ".new", "w") as out:
    json.dump([os.getpid(), service.pid], out)
os.replace(os.environ["PIDS"] + ".new", os.environ["PIDS"])
time.sleep(30)
'''
PROGRAMS = {"claude agents --json": ["claude", "agents", "--json"], "claude --version": ["claude", "--version"],
            "daemon version": ["codex", "app-server", "daemon", "version"], "opencode --version": ["opencode", "--version"],
            "record": None}


@windows
@pytest.mark.parametrize("holds", ["1", "0"], ids=["service holds the output", "service doesn't"])
@pytest.mark.parametrize("chain", [True, False], ids=["cmd chain", "exe"])
@pytest.mark.parametrize("program", PROGRAMS)
def test_every_program_meets_its_limit_and_its_service_stays(tmp_path, monkeypatch, program, chain, holds):
    (tmp_path / "bin").mkdir()
    (tmp_path / "node.py").write_text(NODE)
    argv = PROGRAMS[program]
    name = argv[0] if argv else "codex"
    launcher = tmp_path / "bin" / f"{name}.cmd"
    launcher.write_text(f'@"{sys._base_executable}" -S "{tmp_path / "node.py"}" outer %*\n')
    pids = tmp_path / "pids"
    environ = dict(os.environ, PATH=str(tmp_path / "bin"), PIDS=str(pids), HOLDS=holds)
    monkeypatch.setenv("PIDS", str(pids))
    monkeypatch.setenv("HOLDS", holds)
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        if not chain:
            run_command([sys.executable, "-S", str(tmp_path / "node.py"), "inner"], 1.2, environ)
        elif argv:
            run_command(argv, 1.2, environ)
        else:
            hooks.native_record(str(launcher), "codex", "x", {}, time.monotonic() + 1.2)
    took = time.monotonic() - began
    tool, service = read(pids)
    service = Running(service)
    tool = Running(tool) if system.process_started(tool) else None
    try:
        assert took < 1.35 and service.runs()
        assert bool(tool) == chain  # what a .cmd started stays; an .exe is the tool itself, and is ended
    finally:
        for process in (tool, service):
            if process and process.runs():
                os.kill(process.pid, signal.SIGTERM)


@windows
def test_a_hook_whose_tool_ran_out_of_time_still_gives_its_output(tmp_path, monkeypatch):
    from conftest import NATIVE
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "claude.cmd").write_text(f'@"{sys._base_executable}" -S -c "import time; time.sleep(6)"\n')
    (tmp_path / "sitecustomize.py").write_text(
        "import os, subprocess, sys\nif sys.orig_argv[1:4] == ['-m', 'kaiusap', 'hook']:\n"
        "    from kaiusap.system import run_command\n"
        "    try:\n        run_command(['claude', 'agents', '--json'], .2, dict(os.environ))\n"
        "    except subprocess.TimeoutExpired:\n        pass\n")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(tmp_path), os.path.dirname(os.path.dirname(system.__file__))]))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    sid = "12345678-1234-1234-1234-123456789abc"
    given = json.dumps({"session_id": sid, "cwd": "C:/x", "source": "startup", "transcript_path": f"C:/x/{sid}.jsonl"})
    began = time.monotonic()
    done = subprocess.run([str(NATIVE), "hook", "claude", "SessionStart"], input=given, text=True, capture_output=True, timeout=20)
    assert time.monotonic() - began < 2.5 and json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
