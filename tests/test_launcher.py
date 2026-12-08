"""The Windows launcher, native/launcher.rs, built and run: it starts the version that the current-version file
names and adds nothing. The version is a stand-in: the real native program beside a virtual environment's
python.exe, and Python code in the place of kaiusap's."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
from subprocess import Popen  # the launcher is this module's own build, which the tests' guard on commands can't know
import sys
import threading
import time
import venv

import pytest

from conftest import NATIVE
from kaiusap import system
from skips import BASH
from test_tools import Running, read

REPO = Path(__file__).resolve().parents[1]
ENVIRON = {name: value for name, value in os.environ.items()
           if not name.upper().startswith(("CLAUDE", "CODEX", "KAIUSAP", "PYTHON"))}
RUSTC = shutil.which("rustc")
SHELLS = {"git bash": BASH,
          "powershell 7": shutil.which("pwsh"), "powershell 5.1": shutil.which("powershell"),
          "cmd": os.environ.get("COMSPEC"), "no shell": ""}

pytestmark = [pytest.mark.skipif(not system.WINDOWS, reason="only Windows has a launcher"),
              pytest.mark.skipif(not RUSTC, reason="the launcher is built with rustc")]

STAND_IN = r'''
import os, sys
mode = os.environ.get("STAND_IN")
if mode and sys.orig_argv[1:3] == ["-m", "kaiusap"]:
    import json, signal, subprocess, time
    del os.environ["STAND_IN"]
    given = sys.orig_argv[3:]
    if mode == "arguments":
        sys.stdout.buffer.write(json.dumps([a.encode("utf-16-le", "surrogatepass").hex() for a in given]).encode())
        sys.stdout.flush()
        os._exit(0)
    if mode == "copy":
        data = sys.stdin.buffer.read()
        sys.stdout.buffer.write(data)
        sys.stderr.buffer.write(b"E" + data[:3])
        sys.stdout.flush(); sys.stderr.flush()
        os._exit(int(given[0]))
    if mode == "version":
        print(os.path.basename(sys.prefix), flush=True)
        os._exit(0)
    if mode == "server":
        for line in sys.stdin:
            print(os.path.basename(sys.prefix), line.strip(), flush=True)
        os._exit(0)
    if mode == "streams":
        said = []
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            try:
                said.append(stream is not None and stream.fileno() >= 0 and os.fstat(stream.fileno()) is not None)
            except (OSError, ValueError):
                said.append(False)
        with open(os.environ["PIDS"], "w") as out:
            json.dump(said, out)
        os._exit(9)
    if mode in ("stays", "ignores ctrl-c", "obeys ctrl-c"):
        if given[:1] == ["hook"]:
            sys.stdin.buffer.read()
        sys.path.insert(0, os.environ["SOURCE"])
        from kaiusap import system
        system.popen([sys._base_executable, "-c", os.environ["TOOL"]], stdin=-3, stdout=-3, stderr=-3)
        pids = None
        while pids is None:
            try:
                with open(os.environ["PIDS"] + ".tool") as found:
                    pids = [os.getppid(), os.getpid(), *json.load(found)]
            except OSError:  # not there yet, or just being put there
                time.sleep(.01)
        if mode == "ignores ctrl-c":
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            with open(os.environ["PIDS"] + ".new", "w") as out:
                json.dump(pids, out)
            os.replace(os.environ["PIDS"] + ".new", os.environ["PIDS"])
            time.sleep(60)
        except KeyboardInterrupt:
            os._exit(77)
'''
TOOL = '''import json, os, subprocess, sys, time
service = subprocess.Popen([sys._base_executable, "-c", "import time; time.sleep(60)"], stdin=-3, stdout=-3, stderr=-3,
                           creationflags=subprocess.DETACHED_PROCESS)
with open(os.environ["PIDS"] + ".tool.new", "w") as out:
    json.dump([os.getpid(), service.pid], out)
os.replace(os.environ["PIDS"] + ".tool.new", os.environ["PIDS"] + ".tool")
time.sleep(60)
'''


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """A home with the launcher in .local/bin, and two versions, `v1` and `v2`."""
    home = tmp_path_factory.mktemp("home with a space")
    launcher = home / ".local" / "bin" / "kaiusap.exe"
    launcher.parent.mkdir(parents=True)
    done = subprocess.run([RUSTC, "--edition=2021", "-C", "opt-level=3", "-o", str(launcher), str(REPO / "native" / "launcher.rs")],
                          capture_output=True, text=True)
    assert done.returncode == 0 and "warning" not in done.stderr, done.stderr
    versions = home / ".local" / "share" / "kaiusap" / "versions"
    for name in ("v1", "v2"):
        venv.EnvBuilder(with_pip=False, symlinks=False).create(versions / name)
        shutil.copy(NATIVE, versions / name / "Scripts" / "kaiusap.exe")
        (versions / name / "kaiusap-version.json").write_text(json.dumps({"name": name}), encoding="utf-8")
        (versions / name / "Lib" / "site-packages" / "sitecustomize.py").write_text(STAND_IN, encoding="utf-8")
    return home, launcher, versions


@pytest.fixture
def home(built, tmp_path):
    """The built home, with its current version `v1`, and the environment to run it in."""
    home, launcher, versions = built
    (versions / "current").unlink(missing_ok=True)
    (versions / "current").write_bytes(b"v1\n")

    class Home:
        pids = tmp_path / "pids"

        def environ(self, **extra):
            return {**ENVIRON, "USERPROFILE": str(home), "HOME": str(home), "KAIUSAP_HOME": str(tmp_path / "store"),
                    "PIDS": str(self.pids), "TOOL": TOOL, "SOURCE": str(REPO / "src"), **extra}

        def run(self, arguments, data=b"", program=launcher, **extra):
            process = Popen([str(program), *arguments], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=self.environ(**extra))
            out, err = process.communicate(data, timeout=30)
            return process.returncode, out, err
    Home.home, Home.launcher, Home.versions = home, launcher, versions
    return Home()


def test_the_unit_tests(built):
    program = built[0] / "unit.exe"
    process = Popen([RUSTC, "--edition=2021", "--test", "-o", str(program), str(REPO / "native" / "launcher.rs")],
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=ENVIRON)
    assert process.communicate()[1] == "" and process.returncode == 0
    process = Popen([str(program)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=ENVIRON)
    out = process.communicate(timeout=60)[0]
    assert process.returncode == 0, out


# ----- arguments ------------------------------------------------------------------------------------------

MARK = "MARK.txt"
VALUES = ["a&b", f"x&echo P>{MARK}", "%PATH%", "100%", "a^b", "a!b", "!PATH!", "a|b", f"x|echo P>{MARK}", "a<b", f"a>{MARK}",
          'say "hi"', f'"&echo P>{MARK}&"', f'a" & echo P>{MARK} & "b', 'a"b', "C:\\dir\\", "C:\\my dir\\", 'a\\"b', "",
          "caf\u00e9 \u2615 \u65e5\u672c \U0001f600", "line1\nline2", f"x\necho P>{MARK}", "a\r\nb", "a b", "(a) b", "it's",
          "a;b,c=d", "*", "$HOME `x` $(x)", f'a^"&echo P>{MARK}&^"', f"%CMDCMDLINE:~-1%&echo P>{MARK}&"]


def through(shell, program, value, folder):
    """The command that runs `program` with `value` and END from the shell, quoted as that shell has it."""
    command = [*map(str, program), value, "END"]
    if shell == "git bash":
        script = folder / "run.sh"
        quoted = ["'" + part.replace("'", "'\\''") + "'" for part in [p.replace("\\", "/") for p in map(str, program)] + command[-2:]]
        script.write_bytes((" ".join(quoted) + "\n").encode())
        return [SHELLS[shell], str(script)]
    if shell.startswith("powershell"):
        script = folder / "run.ps1"
        script.write_bytes(b"\xef\xbb\xbf" + ("& " + " ".join("'" + part.replace("'", "''") + "'" for part in command)).encode())
        return [SHELLS[shell], "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    if shell == "cmd":
        def quote(part):
            return subprocess.list2cmdline([part]) if part == "" or set(part) & set(' \t"') else \
                '"' + part + "\\" * (len(part) - len(part.rstrip("\\"))) + '"'
        return SHELLS[shell] + ' /d /s /c "' + " ".join(['"' + str(part) + '"' for part in program] + [quote(value), "END"]) + '"'
    return command


@pytest.mark.parametrize("value", VALUES, ids=ascii)
@pytest.mark.parametrize("shell", SHELLS)
def test_arguments_arrive_as_python_itself_would_get_them(home, tmp_path, shell, value):
    if SHELLS[shell] is None:
        pytest.skip(f"no {shell} here")
    control = tmp_path / "control.py"
    control.write_text("import json, sys; print(json.dumps([a.encode('utf-16-le', 'surrogatepass').hex() for a in sys.argv[1:]]))")
    python = home.versions / "v1" / "Scripts" / "python.exe"
    got, marked = [], []
    for name, program in (("python", [python, control]), ("launcher", [home.launcher])):
        folder = tmp_path / name
        folder.mkdir()
        process = Popen(through(shell, program, value, folder), cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, env=home.environ(STAND_IN="arguments"))
        out = process.communicate(timeout=60)[0]
        got.append(json.loads(out) if out.strip() else out)
        marked.append((folder / MARK).exists())
    assert got[0] == got[1] and marked[0] == marked[1]
    if shell == "no shell":
        assert [bytes.fromhex(part).decode("utf-16-le") for part in got[1]] == [value, "END"] and not marked[1]


# ----- streams and exit code ------------------------------------------------------------------------------

@pytest.mark.parametrize("data", [b"", bytes(range(256)) * 4, b"a\x1ab", b"a\r\nb\nc\r", "\u2615".encode(), os.urandom(1 << 20)],
                         ids=["empty", "every byte", "ctrl-z", "line ends", "utf-8", "1 MB"])
@pytest.mark.parametrize("code", [0, 1, 64, 255])
def test_bytes_and_exit_code(home, data, code):
    assert home.run([str(code)], data, STAND_IN="copy") == (code, data, b"E" + data[:3])


@pytest.mark.parametrize("closed", [(), (0,), (1,), (2,), (0, 1, 2)], ids=str)
@pytest.mark.parametrize("console", [True, False])
def test_closed_streams_and_no_console(home, tmp_path, closed, console):
    code = ("import json, os, subprocess, sys\n"
            f"import ctypes; k = ctypes.windll.kernel32; [k.SetStdHandle(n, 0) for n in {[(-10, -11, -12)[i] for i in closed]!r}]\n"
            "import _winapi\n"
            f"p, t, pid, tid = _winapi.CreateProcess(None, '\"{home.launcher.as_posix()}\" who', None, None, False, 0, None, None, None)\n"
            "_winapi.WaitForSingleObject(p, 20000); os._exit(_winapi.GetExitCodeProcess(p))\n")
    flags = subprocess.CREATE_NO_WINDOW if console else subprocess.DETACHED_PROCESS
    process = Popen([sys._base_executable, "-c", code], env=home.environ(STAND_IN="streams"), creationflags=flags)
    assert process.wait(30) == 9  # the stand-in ran, and its exit code came back
    assert len(read(home.pids)) == 3


PROBE = """use std::ffi::c_void;
extern "system" { fn GetFinalPathNameByHandleW(h: *mut c_void, p: *mut u16, n: u32, f: u32) -> u32; }
fn main() {
    let handle: usize = std::env::var("HELD").unwrap().parse().unwrap();
    let mut path = [0u16; 1024];
    let length = unsafe { GetFinalPathNameByHandleW(handle as *mut c_void, path.as_mut_ptr(), 1024, 0) } as usize;
    print!("{}", if length < 1024 { String::from_utf16_lossy(&path[..length]) } else { String::new() });
}
"""


def test_the_child_inherits_only_the_standard_handles(home, tmp_path):
    """A version whose program says what the handle HELD is for it, which the launcher inherited."""
    import msvcrt
    scripts = home.versions / "probe" / "Scripts"
    scripts.mkdir(parents=True)
    (tmp_path / "probe.rs").write_text(PROBE)
    process = Popen([RUSTC, "--edition=2021", "-o", str(scripts / "kaiusap.exe"), str(tmp_path / "probe.rs")], env=ENVIRON,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert process.wait(60) == 0
    (home.versions / "probe" / "kaiusap-version.json").write_text(json.dumps({"name": "probe"}), encoding="utf-8")
    shutil.copy(home.versions / "v1" / "pyvenv.cfg", home.versions / "probe" / "pyvenv.cfg")  # a finished version
    (home.versions / "current").write_bytes(b"probe\n")
    with open(tmp_path / "held", "w") as held:
        handle = msvcrt.get_osfhandle(held.fileno())
        os.set_handle_inheritable(handle, True)
        for program, expected in ((scripts / "kaiusap.exe", True), (home.launcher, False)):
            process = Popen([str(program), "who"], close_fds=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=home.environ(HELD=str(handle)), text=True)
            out = process.communicate(timeout=30)[0]
            assert process.returncode == 0 and out.endswith("held") == expected, out
    shutil.rmtree(home.versions / "probe")


# ----- the current-version file ---------------------------------------------------------------------------

def end(*processes):
    for process in processes:
        if process.runs():
            os.kill(process.pid, signal.SIGTERM)


BAD = {"missing": None, "empty": b"", "a line end": b"\n", "spaces": b"  \n", "no such version": b"v9\n", "up": b"..\n",
       "a path": b"..\\versions\\v1\n", "slashes": b"./v1\n", "a full path": b"C:\\Windows\n", "a stream": b"v1:x\n",
       "a space after": b"v1 \n", "a dot after": b"v1.\n", "a BOM": b"\xef\xbb\xbfv1\n", "UTF-16": "v1\n".encode("utf-16"),
       "not UTF-8": b"v\xe9\n", "two lines": b"v1\nv2\n", "a zero byte": b"v1\0\n", "too long": b"v" * 5000, "a device": b"NUL\n",
       "itself": b"current\n"}


def fails_safely(home, what):
    """Anything fails with the message; a hook is told, and no tool call is refused; nothing is started."""
    for arguments in ([], ["who"], ["mcp", "x"], ["Hook"], ["x", "hook"]):
        code, out, err = home.run(arguments, STAND_IN="version")
        assert (code, out) == (1, b"") and what in err.decode(), (arguments, err)
    for arguments in (["hook"], ["hook", "x", "y"], ["hook", "any", "ToolCall"]):
        code, out, err = home.run(arguments, b'{"tool_name": "x"}', STAND_IN="version")
        assert (code, err) == (0, b"") and list(json.loads(out)) == ["systemMessage"]
        assert what in json.loads(out)["systemMessage"] and "./install.sh" in json.loads(out)["systemMessage"]


@pytest.mark.parametrize("content", BAD.values(), ids=BAD)
def test_a_bad_current_file_starts_nothing(home, content):
    current = home.versions / "current"
    current.unlink()
    if content is not None:
        current.write_bytes(content)
    fails_safely(home, "versions\\current")


@pytest.mark.parametrize("content", [b"v1", b"v1\n", b"v1\r\n", b"V1\n"], ids=ascii)
def test_a_good_current_file(home, content):
    (home.versions / "current").write_bytes(content)
    assert home.run(["who"], STAND_IN="version")[:2] == (0, b"v1\r\n")


@pytest.mark.parametrize("held_ms", [5, 200])
def test_a_current_file_held_for_a_moment_is_read_once_free(home, held_ms):
    """Held open without sharing, as the moment of a rename can look: a few ms later it is read; held on, it isn't."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                     wintypes.DWORD, wintypes.HANDLE]
    handle = kernel32.CreateFileW(str(home.versions / "current"), 0x80000000, 0, None, 3, 0, None)  # no sharing
    assert handle not in (None, wintypes.HANDLE(-1).value)
    threading.Timer(held_ms / 1000, kernel32.CloseHandle, [wintypes.HANDLE(handle)]).start()
    code, out, err = home.run(["who"], STAND_IN="version")
    time.sleep(held_ms / 1000 + .05)
    if held_ms == 5:
        assert (code, out) == (0, b"v1\r\n"), err
    else:
        assert code == 1 and b"current can't be read" in err


def test_a_current_file_missing_for_a_moment_is_read_once_back(home):
    """As in the moment of a rename: gone for a few ms, then there. A file that stays away is reported within 20 ms
    of tries, not 50."""
    current = home.versions / "current"
    current.unlink()
    threading.Timer(.003, current.write_bytes, [b"v1\n"]).start()
    code, out, err = home.run(["who"], STAND_IN="version")
    assert (code, out) == (0, b"v1\r\n"), err
    current.unlink()
    began = time.monotonic()
    code, out, err = home.run(["who"], STAND_IN="version")
    took = time.monotonic() - began
    current.write_bytes(b"v1\n")
    assert code == 1 and b"current is missing" in err and took < .2, took


def test_a_current_file_that_cant_be_read(home):
    current = home.versions / "current"
    current.unlink()
    current.mkdir()
    try:
        fails_safely(home, "versions\\current")
    finally:
        current.rmdir()


def test_a_folder_without_its_finished_mark_isnt_a_version(home):
    shutil.copytree(home.versions / "v1", home.versions / "v5")
    (home.versions / "v5" / "kaiusap-version.json").unlink()
    try:
        (home.versions / "current").write_bytes(b"v5\n")
        fails_safely(home, "names v5, which isn't installed")
    finally:
        shutil.rmtree(home.versions / "v5")


@pytest.mark.parametrize("cfg", ["home = {gone}\nversion_info = 3.12\n", "version_info = 3.12\n", None],
                         ids=["its Python gone", "no home line", "no pyvenv.cfg"])
def test_a_version_whose_python_is_gone(home, tmp_path, cfg):
    shutil.copytree(home.versions / "v1", home.versions / "v6")
    gone = tmp_path / "uninstalled" / "cpython-3.12"
    if cfg is None:
        (home.versions / "v6" / "pyvenv.cfg").unlink()
    else:
        (home.versions / "v6" / "pyvenv.cfg").write_text(cfg.format(gone=gone), encoding="utf-8")
    try:
        (home.versions / "current").write_bytes(b"v6\n")
        fails_safely(home, f"the Python that v6 was built with is gone ({gone})" if "gone" in (cfg or "") else
                     "names v6, which isn't installed")
    finally:
        shutil.rmtree(home.versions / "v6")


def test_a_version_whose_folder_or_program_is_gone(home):
    for made in ((), ("v3",), ("v3", "Scripts"), ("v3", "Scripts", "kaiusap.exe")):
        home.versions.joinpath(*made).mkdir(parents=True, exist_ok=True)
        (home.versions / "current").write_bytes(b"v3\n")
        try:
            fails_safely(home, "isn't installed")
        finally:
            if made:
                shutil.rmtree(home.versions / "v3")


def test_a_folder_that_leads_out_isnt_a_version(home, tmp_path):
    import _winapi
    link = home.versions / "v4"
    shutil.copytree(home.versions / "v1", tmp_path / "elsewhere")
    _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(link))
    try:
        (home.versions / "current").write_bytes(b"v4\n")
        fails_safely(home, "leads out")
    finally:
        os.rmdir(link)


@pytest.mark.parametrize("profile", ["", "relative", "C:relative", "C:\\no such folder"])
def test_a_home_folder_without_versions(home, profile):
    code, out, err = home.run(["who"], STAND_IN="version", USERPROFILE=profile)
    assert (code, out) == (1, b"") and b"kaiusap can't start" in err


# ----- versions replaced while one runs -------------------------------------------------------------------

def test_a_new_version_is_for_what_starts_next(home):
    server = Popen([str(home.launcher), "mcp", "x"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                   env=home.environ(STAND_IN="server"), text=True)

    def ask(word):
        server.stdin.write(word + "\n")
        server.stdin.flush()
        return server.stdout.readline().strip()
    assert ask("a") == "v1 a"
    failed, ran, stop = [], [], threading.Event()

    def hooks():
        while not stop.is_set():
            code, out, err = home.run(["who"], STAND_IN="version")
            ran.append(out)
            if code or out not in (b"v1\r\n", b"v2\r\n"):
                failed.append((code, out, err))
    threads = [threading.Thread(target=hooks) for _ in range(4)]
    for thread in threads:
        thread.start()
    end_at = time.monotonic() + 3
    while time.monotonic() < end_at:
        for name in ("v2", "v1", "v2"):
            (home.versions / "current.new").write_bytes(name.encode() + b"\n")
            system.replace(home.versions / "current.new", home.versions / "current", time.monotonic() + 2)
    stop.set()
    for thread in threads:
        thread.join()
    assert not failed and len(ran) > 10
    assert ask("b") == "v1 b" and home.run(["who"], STAND_IN="version")[1] == b"v2\r\n"
    server.stdin.close()
    assert server.wait(10) == 0


# ----- ending it ------------------------------------------------------------------------------------------

HOOK_INPUT = json.dumps({"session_id": "s1", "cwd": "C:/x", "source": "startup", "transcript_path": "C:/x/s1.jsonl"}).encode()


@pytest.mark.parametrize("arguments", [["hook", "claude", "SessionStart"], ["mcp", "claude"], ["who"]], ids=" ".join)
def test_killing_the_launcher_ends_kaiusap_and_leaves_the_service(home, arguments):
    process = Popen([str(home.launcher), *arguments], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    env=home.environ(STAND_IN="stays"))
    process.stdin.write(HOOK_INPUT)
    process.stdin.close()
    redirector, python, tool, service = map(Running, read(home.pids))
    table = system.processes()
    native = Running(table[redirector.pid][0])
    assert table[native.pid] == (process.pid, "kaiusap.exe")
    try:
        assert all(p.runs() for p in (native, redirector, python, tool, service))
        process.kill()
        process.wait()
        assert native.ends() and redirector.ends() and python.ends() and tool.ends()
        time.sleep(.3)
        assert service.runs()
    finally:
        end(native, redirector, python, tool, service)


CTRL_C = """import ctypes, json, subprocess, sys, time
k = ctypes.windll.kernel32
k.SetConsoleCtrlHandler(None, False)
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print('started', flush=True)
sys.stdin.readline()
k.SetConsoleCtrlHandler(None, True)
began = time.monotonic()
k.GenerateConsoleCtrlEvent(0, 0)
code = p.wait(20)
print(json.dumps([code & 0xFFFFFFFF, time.monotonic() - began]), flush=True)
"""


@pytest.mark.parametrize("arguments", [["mcp", "claude"], ["who"]], ids=" ".join)
@pytest.mark.parametrize("mode,code,least,most", [("obeys ctrl-c", 77, 0, 1), ("ignores ctrl-c", 0xC000013A, .9, 2.5)])
def test_ctrl_c_reaches_the_whole_chain_and_leaves_nothing(home, arguments, mode, code, least, most):
    process = Popen([sys._base_executable, "-c", CTRL_C, str(home.launcher), *arguments], stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, text=True, env=home.environ(STAND_IN=mode), creationflags=subprocess.CREATE_NO_WINDOW)
    assert process.stdout.readline() == "started\n"
    redirector, python, tool, service = map(Running, read(home.pids))
    native = Running(system.processes()[redirector.pid][0])
    try:
        process.stdin.write("now\n")
        process.stdin.flush()
        got, took = json.loads(process.stdout.readline())
        assert got == code and least <= took < most, (hex(got), took)
        left = [name for name, p in (("native", native), ("redirector", redirector), ("python", python), ("tool", tool)) if not p.ends()]
        assert not left and service.runs()
    finally:
        end(native, redirector, python, tool, service)
        process.stdin.close()
        process.wait(10)
