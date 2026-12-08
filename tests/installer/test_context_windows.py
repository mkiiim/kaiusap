"""The installer's input, output and commands on Windows: what it prints reaches a console, a pipe and a file whatever
the code page; questions are read from the console; a .cmd gets its arguments exactly, never as commands; a Ctrl-C
leaves a command running to its end, and a command ends with the installer. The parts that don't need Windows run on
every system."""
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from installer.context import Context  # noqa: E402
from kaiusap import system
from kaiusap.system import cmd_line, short, which, windows_which  # noqa: E402

windows = pytest.mark.skipif(not system.WINDOWS, reason="Windows only")

STAND_IN = r'''use std::io::Write;
fn main() {
    let args: Vec<String> = std::env::args_os().skip(1).map(|a| {
        use std::os::windows::ffi::OsStrExt;
        a.encode_wide().map(|u| format!("{u:04x}")).collect::<String>()
    }).collect();
    if let Ok(path) = std::env::var("STAND_IN_PID") {
        std::fs::write(path, std::process::id().to_string()).unwrap();
    }
    if let Ok(ms) = std::env::var("STAND_IN_SLEEP") {
        std::thread::sleep(std::time::Duration::from_millis(ms.parse().unwrap()));
    }
    let mut out = std::io::stdout();
    write!(out, "{:?}\nZo\u{eb} \u{2713}\n", args).unwrap();
    write!(std::io::stderr(), "err \u{2717}\n").unwrap();
    out.flush().unwrap();
    std::process::exit(std::env::var("STAND_IN_EXIT").map_or(0, |code| code.parse().unwrap()));
}
'''


@pytest.fixture(scope="module")
def stand_in(tmp_path_factory):
    folder = tmp_path_factory.mktemp("stand-in")
    (folder / "main.rs").write_text(STAND_IN, encoding="utf-8")
    import shutil
    rustc = shutil.which("rustc")
    if rustc is None:
        pytest.skip("rustc isn't installed")
    subprocess.run([rustc, "--edition=2021", "-o", str(folder / "show.exe"), str(folder / "main.rs")], check=True,
                   capture_output=True, timeout=120)
    return folder / "show.exe"


def child(code, *, flags=0, env=None, timeout=60, python=sys.executable, **options):
    """Run `code` in a Python of its own that imports the installer from this checkout; the guard on programs a test
    may start lets Python through, and the child starts the rest."""
    prelude = f"import sys; sys.path[:0] = [{str(ROOT)!r}, {str(ROOT / 'src')!r}]\n"
    return subprocess.run([python, "-c", prelude + textwrap.dedent(code)], creationflags=flags, timeout=timeout,
                          env={**os.environ, **(env or {})}, **options)


def hidden_console():
    """Flags for a child with a console of its own, never shown."""
    return subprocess.CREATE_NEW_CONSOLE


def hidden():
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0  # SW_HIDE
    return info


# ----- commands ----------------------------------------------------------------------------------------------------

MARK = "MARK.txt"
SAFE = {
    "ampersand": "a&b", "ampersand, command": f"x&echo PWN>{MARK}", "%PATH%": "%PATH%", "percent": "100%", "caret": "a^b",
    "bang": "a!b", "!PATH!": "!PATH!", "pipe": "a|b", "pipe, command": f"x|echo PWN>{MARK}", "less": "a<b",
    "greater": f"a>{MARK}", "trailing backslash": "C:\\dir\\", "space, trailing backslash": "C:\\my dir\\",
    "empty": "", "non-ASCII": "caf\u00e9 \u2615 \u65e5\u672c \U0001f600", "space": "a b", "parens": "(a) b",
    "single quote": "it's", "separators": "a;b,c=d", "star": "*", "dollar": "$HOME `x` $(x)",
    "percent quote, command": f"%CMDCMDLINE:~-1%&echo PWN>{MARK}&", "percents": "%%a%% %1 %~dp0 %cd%",
    "path": "C:\\Users\\A b\\Zo\u00eb o'x\\a&b\\100% (1)\\[x]"}
REFUSED = {"quotes": 'say "hi"', "quote, command": f'"&echo PWN>{MARK}&"', "quotes inside, command": f'a" & echo PWN>{MARK} & "b',
           "odd quote": 'a"b', "backslash quote": 'a\\"b', "line break": "line1\nline2", "line break, command": f"x\necho PWN>{MARK}",
           "CRLF": "a\r\nb", "caret quote, command": f'a^"&echo PWN>{MARK}&^"'}


def run_in_child(folder, argv, path, env=None):
    done = child(f"""
        import json, os
        from installer.context import Context
        try:
            code, out = Context(dict(os.environ, PATH={path!r})).run({argv!r}, 30, cwd={str(folder)!r})
            print(json.dumps(["ran", code, out]))
        except Exception as exc:
            print(json.dumps([type(exc).__name__, str(exc)]))
        """, env=env, capture_output=True)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.decode("utf-8"))


def received(out):
    """The arguments the stand-in got, from its first line."""
    return [bytes.fromhex(a).decode("utf-16-be", "surrogatepass") for a in json.loads(out.splitlines()[0])]


@windows
def test_a_cmd_gets_every_argument_exactly_and_none_runs_as_a_command(tmp_path, stand_in):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "show.exe").write_bytes(stand_in.read_bytes())
    # As npm writes claude.cmd and codex.cmd: the program with every argument, through %*.
    (bin_dir / "tool.cmd").write_text('@"%~dp0show.exe" %*\r\n', encoding="ascii")
    work = tmp_path / "work"
    work.mkdir()
    values = list(SAFE.values())
    result = run_in_child(work, ["tool", *values, "END"], str(bin_dir))
    assert result[:2] == ["ran", 0], result
    assert received(result[2]) == [*values, "END"]
    for name, value in REFUSED.items():
        result = run_in_child(work, ["tool", value, "END"], str(bin_dir))
        assert result[0] == "ValueError" and "can't take a quote or a line break" in result[1], name
    assert not list(work.iterdir()) and not (bin_dir / MARK).exists(), "a value ran as a command"


@windows
def test_a_program_reachable_only_from_the_current_folder_isnt_run(tmp_path, stand_in):
    work = tmp_path / "work"
    (work / "rel").mkdir(parents=True)
    (tmp_path / "empty").mkdir()
    for folder in (work, work / "rel"):
        (folder / "tool.exe").write_bytes(stand_in.read_bytes())
    path = os.pathsep.join([".", "rel", '""', str(tmp_path / "empty")])
    done = child(f"""
        import json, os
        from installer.context import Context
        try:
            print(json.dumps(["ran", *Context(dict(os.environ, PATH={path!r})).run(["tool"], 30)]))
        except Exception as exc:
            print(json.dumps([type(exc).__name__, str(exc)]))
        """, capture_output=True, cwd=str(work))
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.decode("utf-8"))[0] == "FileNotFoundError"


@windows
def test_an_exe_gets_its_arguments_as_given(tmp_path, stand_in):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "tool.exe").write_bytes(stand_in.read_bytes())
    values = [*SAFE.values(), *REFUSED.values()]
    result = run_in_child(tmp_path, ["tool", *values], str(tmp_path / "bin"))
    assert result[:2] == ["ran", 0] and received(result[2]) == values


@windows
def test_output_is_read_as_utf8_and_a_failure_adds_its_errors(tmp_path, stand_in):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "tool.exe").write_bytes(stand_in.read_bytes())
    code, out = run_in_child(tmp_path, ["tool"], str(tmp_path / "bin"))[1:]
    assert code == 0 and out.splitlines()[1:] == ["Zo\u00eb \u2713"]
    code, out = run_in_child(tmp_path, ["tool"], str(tmp_path / "bin"), env={"STAND_IN_EXIT": "3"})[1:]
    assert code == 3 and out.splitlines()[1:] == ["Zo\u00eb \u2713", "err \u2717"]


@pytest.mark.skipif(system.WINDOWS, reason="macOS and Linux")
def test_elsewhere_a_command_runs_in_a_session_of_its_own_and_a_failure_adds_its_errors():
    ctx = Context()
    code, out = ctx.run([sys.executable, "-c", "import os; print(os.getsid(0))"], 30)
    assert code == 0 and int(out) != os.getsid(0)  # a Ctrl-C at the terminal reaches the installer only
    code, out = ctx.run([sys.executable, "-c", "import sys; print('out'); sys.stderr.write('err'); sys.exit(3)"], 30)
    assert (code, out) == (3, "out\nerr")


@windows
def test_a_program_not_found_is_an_error_like_elsewhere(tmp_path):
    assert run_in_child(tmp_path, ["nothing-by-this-name"], str(tmp_path))[0] == "FileNotFoundError"


def tool(folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(b"")
    return str(folder / name)


def test_windows_finds_exe_then_cmd_in_each_folder_in_turn(tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    path = os.pathsep.join([str(first), str(second)])
    in_second = tool(second, "tool.exe")
    assert windows_which("tool", path) == in_second
    in_first = tool(first, "tool.cmd")
    assert windows_which("tool", path) == in_first  # an earlier folder first, as the shells do
    assert windows_which("tool", path) == windows_which("tool", f'"{first}"{os.pathsep}{second}')
    exe = tool(first, "tool.exe")
    assert windows_which("tool", path) == exe  # .exe before .cmd in one folder
    assert windows_which("tool.cmd", path) == in_first and windows_which("tool.exe", path) == exe
    tool(first, "tool.bat")
    tool(first, "tool.ps1")
    assert windows_which("other", path) is None
    monkeypatch.chdir(first)
    tool(first, "here.exe")
    assert windows_which("here", str(second)) is None  # not from the current folder
    (first / "rel").mkdir()
    tool(first / "rel", "here.cmd")
    assert windows_which("here", os.pathsep.join([".", "rel", '""', str(second)])) is None  # nor through PATH
    assert windows_which(str(first / "here.exe"), "") == str(first / "here.exe")
    assert which("tool", path, windows=True) == exe  # the lookup the installer makes on Windows


def test_the_cmd_line_quotes_each_argument_and_breaks_every_percent():
    line = cmd_line("C:\\bin\\tool.cmd", ["a b", "100%", "%PATH%", "&x", "", "C:\\d\\\\"])
    shell = os.path.join(os.environ.get("SystemRoot") or "C:\\Windows", "System32", "cmd.exe")
    assert line == (f'"{shell}" /d /v:off /s /c ""C:\\bin\\tool.cmd" "a b" "100%%cd:~,%" "%%cd:~,%PATH%%cd:~,%" '
                    '"&x" "" "C:\\d\\\\\\\\""')
    for bad in ['a"b', "a\nb", "a\rb", "a\0b"]:
        with pytest.raises(ValueError, match="can't take a quote or a line break"):
            cmd_line("C:\\bin\\tool.cmd", ["ok", bad])
    with pytest.raises(ValueError):
        cmd_line('C:\\a"b\\tool.cmd', [])


# ----- Ctrl-C, and ending with the installer ---------------------------------------------------------------------

@windows
def test_a_ctrl_c_at_the_console_leaves_the_command_running_to_its_end(tmp_path, stand_in):
    """In a console of its own, the child installs a Ctrl-C handler as the installer does, starts a command that takes
    1.5 s, and sends Ctrl-C to every process on that console. The command finishes; the child sees the Ctrl-C."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "slow.exe").write_bytes(stand_in.read_bytes())
    report = tmp_path / "report.json"
    child(f"""
        import ctypes, json, os, signal, threading, time
        from installer.context import Context
        seen = []
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, 0)  # what started the test may have passed it on switched off
        signal.signal(signal.SIGINT, lambda *_: seen.append(time.monotonic()))
        threading.Timer(.5, lambda: ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0)).start()
        began = time.monotonic()
        code, out = Context(dict(os.environ, PATH={str(tmp_path / 'bin')!r}, STAND_IN_SLEEP="1500")).run(["slow"], 30)
        time.sleep(.3)
        open({str(report)!r}, "w").write(json.dumps([code, out.splitlines()[1:2], len(seen), time.monotonic() - began]))
        """, flags=hidden_console(), startupinfo=hidden())
    code, text, ctrl_c, took = json.loads(report.read_text())
    assert (code, text, ctrl_c) == (0, ["Zo\u00eb \u2713"], 1) and took > 1.4


@windows
def test_a_command_ends_with_the_installer(tmp_path, stand_in):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "slow.exe").write_bytes(stand_in.read_bytes())
    pid = tmp_path / "pid"
    installer = subprocess.Popen([sys.executable, "-c", f"import sys; sys.path[:0] = [{str(ROOT)!r}, {str(ROOT / 'src')!r}]\n"
                                  "import os\nfrom installer.context import Context\n"
                                  f"Context(dict(os.environ, PATH={str(tmp_path / 'bin')!r}, "
                                  f"STAND_IN_SLEEP='30000', STAND_IN_PID={str(pid)!r})).run(['slow'], 60)"])
    for _ in range(300):
        if pid.exists() and pid.read_text():
            break
        time.sleep(.05)
    command = int(pid.read_text())
    started = system.process_started(command)
    assert started
    installer.kill()
    installer.wait()
    for _ in range(100):
        if system.process_started(command) != started:
            break
        time.sleep(.05)
    assert system.process_started(command) != started, "the command outlived the installer"


# ----- output -----------------------------------------------------------------------------------------------------

TEXT = "\u2713 \u2717 Zo\u00eb \u65e5\u672c \u2192"
PRINT = f"""
    from installer import __main__
    import os
    from installer.context import windows_streams
    windows_streams()
    print({TEXT!r}, flush=True)
    """


@windows
@pytest.mark.parametrize("code_page", [437, 1252, 65001])
def test_output_reaches_a_pipe_and_a_file_as_utf8(tmp_path, code_page):
    done = child(PRINT, capture_output=True, env={"PYTHONIOENCODING": ""})
    assert (done.returncode, done.stdout) == (0, (TEXT + "\r\n").encode("utf-8"))
    with open(tmp_path / "out", "wb") as out:
        assert child(PRINT, stdout=out).returncode == 0
    assert (tmp_path / "out").read_bytes() == (TEXT + "\r\n").encode("utf-8")


@windows
def test_the_installer_itself_prints_to_a_pipe_as_utf8(tmp_path):
    """`python -m installer --plan` as install.sh runs it, with nothing on the PATH: its check lines, then it stops."""
    done = subprocess.run([sys.executable, "-m", "installer", "--plan"], cwd=ROOT, capture_output=True, timeout=60,
                          stdin=subprocess.DEVNULL, env={**os.environ, "PYTHONIOENCODING": "",
                                                         "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "src")])})
    text = done.stdout.decode("utf-8")
    assert done.returncode == 1 and done.stderr == b"" and "  ✗ rustc" in text and "Nothing was changed." in text


@windows
@pytest.mark.parametrize("code_page", [437, 1252, 65001])
def test_output_reaches_a_console_whatever_its_code_page(tmp_path, code_page):
    """In a console of its own, set to a code page, the child prints and reads back what the console shows."""
    report = tmp_path / "shown"
    child(f"""
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.SetConsoleOutputCP({code_page}); k.SetConsoleCP({code_page})
        {PRINT.strip().replace(chr(10) + '    ', chr(10) + '        ')}
        out = k.GetStdHandle(-11)
        buffer = ctypes.create_unicode_buffer(80); read = wintypes.DWORD()
        k.ReadConsoleOutputCharacterW(out, buffer, 80, 0, ctypes.byref(read))
        open({str(report)!r}, "w", encoding="utf-8").write(buffer.value[:read.value].rstrip())
        """, flags=hidden_console(), startupinfo=hidden())
    assert report.read_text(encoding="utf-8") == TEXT


# ----- questions --------------------------------------------------------------------------------------------------

ANSWER = "yes Zo\u00eb \u65e5\u672c"


@windows
def test_a_question_is_read_from_the_console(tmp_path):
    """The child types an answer into its own console's input, as a person would, and asks."""
    report = tmp_path / "answer.json"
    child(f"""
        import ctypes, json
        from ctypes import wintypes
        from installer.context import Terminal

        class KEY(ctypes.Structure):
            _fields_ = [("down", wintypes.BOOL), ("repeat", wintypes.WORD), ("vk", wintypes.WORD), ("scan", wintypes.WORD),
                        ("char", wintypes.WCHAR), ("state", wintypes.DWORD)]

        class RECORD(ctypes.Structure):
            _fields_ = [("type", wintypes.WORD), ("key", KEY)]
        k = ctypes.windll.kernel32
        conin = k.CreateFileW("CONIN$", 0xC0000000, 3, None, 3, 0, None)
        keys = [RECORD(1, KEY(down, 1, 0x0D if c == chr(13) else 0, 0, c, 0)) for c in {ANSWER!r} + chr(13) for down in (1, 0)]
        written = wintypes.DWORD()
        k.WriteConsoleInputW(conin, (RECORD * len(keys))(*keys), len(keys), ctypes.byref(written))
        terminal = Terminal()
        answer = terminal.ask("Proceed? ")
        open({str(report)!r}, "w", encoding="utf-8").write(json.dumps([answer, terminal.interactive]))
        """, flags=hidden_console(), startupinfo=hidden())
    assert json.loads(report.read_text(encoding="utf-8")) == [ANSWER, True]


@windows
def test_without_a_console_nothing_is_asked(tmp_path):
    report = tmp_path / "answer.json"
    asking = textwrap.dedent(f"""
        import json
        from installer.context import Terminal
        terminal = Terminal()
        try:
            terminal.ask("Proceed? ")
            asked = "answered"
        except EOFError:
            asked = "EOFError"
        open({str(report)!r}, "w").write(json.dumps([terminal.tty is None, terminal.interactive, asked]))
        """)
    # Started by Python itself, not a venv's python.exe: one started without a console starts the real Python with a
    # new console of its own.
    done = child(f"""
        import os, subprocess, sys
        subprocess.run([sys._base_executable, "-c", {asking!r}], creationflags=subprocess.DETACHED_PROCESS,
                       stdin=subprocess.DEVNULL, timeout=30, env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
        """, timeout=40)
    assert done.returncode == 0
    assert json.loads(report.read_text()) == [True, False, "EOFError"]


# ----- home ---------------------------------------------------------------------------------------------------------

def test_windows_takes_its_home_from_userprofile(tmp_path):
    environ = {"HOME": "/c/Users/someone", "USERPROFILE": str(tmp_path / "Profile"), "UV_TOOL_BIN_DIR": "/elsewhere",
               "XDG_BIN_HOME": "/other"}
    ctx = Context(environ=environ, windows=True)
    assert ctx.home == tmp_path / "Profile"
    assert ctx.kaiusap_home == tmp_path / "Profile" / ".kaiusap"
    assert ctx.bin_dir == tmp_path / "Profile" / ".local" / "bin"
    assert ctx.kaiusap_bin == tmp_path / "Profile" / ".local" / "bin" / "kaiusap.exe"
    if system.WINDOWS:  # case doesn't matter in a Windows path
        assert short(str(tmp_path / "Profile").upper() + "\\x", ctx.home, ctx.windows) == "~\\x"
    assert Context(environ={**environ, "KAIUSAP_HOME": str(tmp_path / "k")}, windows=True).kaiusap_home == tmp_path / "k"


def test_macos_and_linux_keep_home_and_their_bin_folder(tmp_path):
    environ = {"HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "Profile")}
    ctx = Context(environ=environ, windows=False)
    assert (ctx.home, ctx.bin_dir, ctx.kaiusap_bin) == (tmp_path / "home", tmp_path / "home" / ".local" / "bin",
                                                         tmp_path / "home" / ".local" / "bin" / "kaiusap")
    assert Context(environ={**environ, "UV_TOOL_BIN_DIR": str(tmp_path / "u")}, windows=False).bin_dir == tmp_path / "u"
    assert short(str(tmp_path / "HOME" / "x"), ctx.home, ctx.windows) == str(tmp_path / "HOME" / "x") or system.WINDOWS
    assert Context(environ={}).windows is system.WINDOWS
