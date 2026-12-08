"""The Windows plugins generated from the repository's: everything but the commands is the repository's, anything
unknown stops the generation, and the commands run through the real shells."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from kaiusap import system

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from installer import plugins  # noqa: E402
from installer.context import Stop  # noqa: E402
from skips import no_links  # noqa: E402

PROGRAM = "C:\\Users\\A b\\Zo\u00eb o'x\\.local\\bin\\kaiusap.exe"
BASH_PATH = "'C:/Users/A b/Zo\u00eb o'\\''x/.local/bin/kaiusap.exe'"
PWSH_PATH = "'C:\\Users\\A b\\Zo\u00eb o''x\\.local\\bin\\kaiusap.exe'"
FILES = [".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json",
         "plugins/claude/.claude-plugin/plugin.json", "plugins/claude/.mcp.json", "plugins/claude/hooks/hooks.json",
         "plugins/codex/.codex-plugin/plugin.json", "plugins/codex/.mcp.json", "plugins/codex/hooks/hooks.json"]
windows = pytest.mark.skipif(not system.WINDOWS, reason="the commands run on Windows")


@pytest.fixture
def place(tmp_path):
    """A folder of the test's own; the shared fixtures put theirs in `tmp_path`."""
    (tmp_path / "place").mkdir()
    return tmp_path / "place"


@pytest.fixture
def repo(place):
    """A copy of what the plugins are generated from."""
    copied = place / "repo"
    for name in [*FILES, "plugins/claude/bin/kaiusap", "plugins/codex/bin/kaiusap"]:
        (copied / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, copied / name)
    return copied


def load(root, name):
    return json.loads((root / name).read_bytes().decode("utf-8"))


def save(root, name, value):
    (root / name).write_bytes(json.dumps(value).encode())


def written(folder):
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if not path.is_dir())


def put_back(value, provider):
    """A generated file's value with its commands as the repository has them, each first compared whole."""
    for event, groups in value.get("hooks", {}).items() if isinstance(value.get("hooks"), dict) else ():
        for group in groups:
            for hook in group["hooks"]:
                assert hook["command"] == {"claude": f"{BASH_PATH} hook claude {event}",
                                           "codex": f"& {PWSH_PATH} hook codex {event}; exit $LASTEXITCODE"}[provider]
                hook["command"] = f'"${{CLAUDE_PLUGIN_ROOT}}"/bin/kaiusap hook {provider} {event}'
    servers = value.get("mcpServers")
    if isinstance(servers, dict):
        for server in servers.values():
            assert server["command"] == PROGRAM
            server["command"] = {"claude": "${CLAUDE_PLUGIN_ROOT}/bin/kaiusap", "codex": "./bin/kaiusap"}[provider]
    return value


@pytest.mark.parametrize("name", FILES)
def test_each_file_is_the_repositorys_once_the_commands_are_put_back(place, name):
    plugins.generate(ROOT, PROGRAM, place / "out")
    value = put_back(load(place / "out", name), "codex" if "codex" in name or "agents" in name else "claude")
    assert json.dumps(value) == json.dumps(load(ROOT, name))  # the order of fields too


def test_nothing_else_is_written_and_every_file_is_plain_utf8(place):
    plugins.generate(ROOT, PROGRAM, place / "out")
    assert written(place / "out") == sorted(FILES)
    assert [path.name for path in place.iterdir()] == ["out"]
    for name in FILES:
        data = (place / "out" / name).read_bytes()
        assert b"\r" not in data and not data.startswith(b"\xef\xbb\xbf") and data.endswith(b"}\n")
        assert "\\u" not in data.decode("utf-8")
        assert b"CLAUDE_PLUGIN_ROOT" not in data and b"bin/kaiusap\"" not in data and b"./bin" not in data
    assert "Zo\u00eb".encode() in (place / "out/plugins/claude/.mcp.json").read_bytes()


def leaves(value, at=()):
    """(path, leaf or key) of every field: ("key", path) for a name, ("value", path) for a value."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield "key", (*at, key)
            yield from leaves(item, (*at, key))
    elif isinstance(value, list):
        for n, item in enumerate(value):
            yield from leaves(item, (*at, n))
    else:
        yield "value", at


# A field with a marker that stops the generation, since what it would run or name isn't known; every other shows up.

def stops(name, kind, at):
    field = at[-1]
    if name.endswith(".mcp.json"):
        return True
    if name.endswith("hooks.json"):
        return kind == "key" or field in {"type", "command"}
    if name.endswith("marketplace.json"):
        return kind == "key" and at in {("name",), ("plugins",), ("plugins", 0, "name"), ("plugins", 0, "source")} or (
            kind == "value" and at in {("name",), ("plugins", 0, "name"), ("plugins", 0, "source")})
    if kind == "key":
        return field == "name" and len(at) == 1
    return at in {("name",), ("hooks",), ("mcpServers",)}


def cases():
    for name in FILES:
        for kind, at in leaves(load(ROOT, name)):
            yield pytest.param(name, kind, at, id=f"{name}-{kind}-{'.'.join(map(str, at))}")


@pytest.mark.parametrize("name,kind,at", list(cases()))
def test_a_marker_in_each_source_field_shows_up_or_stops_the_generation(place, repo, name, kind, at):
    value = load(repo, name)
    inside = value
    for step in at[:-1]:
        inside = inside[step]
    if kind == "key":
        items = [(key + "MARKER" if key == at[-1] else key, item) for key, item in inside.items()]
        inside.clear()
        inside.update(items)
    else:
        inside[at[-1]] = inside[at[-1]] + "MARKER" if isinstance(inside[at[-1]], str) else 98765
    save(repo, name, value)
    if stops(name, kind, at):
        with pytest.raises(Stop, match="can't be generated"):
            plugins.generate(repo, PROGRAM, place / "out")
        assert not (place / "out").exists()
        return
    plugins.generate(repo, PROGRAM, place / "out")
    provider = "codex" if "codex" in name or "agents" in name else "claude"
    assert json.dumps(put_back(load(place / "out", name), provider)) == json.dumps(value)


def first_hook(value):
    return value["hooks"]["SessionStart"][0]["hooks"][0]


def both(change):
    return [(f"plugins/{provider}/hooks/hooks.json", change) for provider in ("claude", "codex")]


UNKNOWN = [
    *both(lambda v: first_hook(v).update(command="echo hi")),
    *both(lambda v: first_hook(v).update(command=first_hook(v)["command"] + " --more")),
    *both(lambda v: first_hook(v).update(command=first_hook(v)["command"].replace("SessionStart", "Stop"))),
    *both(lambda v: first_hook(v).update(command=first_hook(v)["command"].replace("bin/kaiusap", "bin/other"))),
    *both(lambda v: first_hook(v).update(type="prompt")), *both(lambda v: first_hook(v).update(shell="powershell")),
    *both(lambda v: first_hook(v).update(args=["x"])), *both(lambda v: first_hook(v).update(commandWindows="x")),
    *both(lambda v: first_hook(v).update(**{"async": True})), *both(lambda v: first_hook(v).pop("command")),
    *both(lambda v: v["hooks"]["SessionStart"].append({"hooks": [{"type": "command", "command": "new"}]})),
    *both(lambda v: v["hooks"]["SessionStart"][0].update(command="x")), *both(lambda v: v.update(more={})),
    *both(lambda v: v["hooks"].update({"New Event": []})), *both(lambda v: v["hooks"].update(Event={})),
    *both(lambda v: v.update(description="${X}")), *both(lambda v: v["hooks"]["SessionStart"][0].update(matcher="${X}")),
    *both(lambda v: v["hooks"]["SessionStart"][0].update(hooks={})), *both(lambda v: v.update(hooks=[])),
    *both(lambda v: first_hook(v).update(timeout="${X}")),
    *[(f"plugins/{p}/.mcp.json", c) for p in ("claude", "codex") for c in (
        lambda v: v["mcpServers"]["kaiusap"].update(env={"A": "b"}), lambda v: v["mcpServers"].update(other={"command": "x"}),
        lambda v: v["mcpServers"]["kaiusap"].update(command="x"), lambda v: v["mcpServers"]["kaiusap"].update(cwd="x"),
        lambda v: v.update(more=1))],
    *[(n, c) for n in ("plugins/claude/.claude-plugin/plugin.json", "plugins/codex/.codex-plugin/plugin.json") for c in (
        lambda v: v.update(hooks={"Stop": []}), lambda v: v.update(mcpServers={"a": {}}), lambda v: v.update(hooks="./x.json"),
        lambda v: v.update(statusLine={"command": "x"}), lambda v: v.update(more="${CLAUDE_PLUGIN_ROOT}/x"))],
    *[(n, c) for n in FILES[:2] for c in (
        lambda v: v["plugins"].append({"name": "b", "source": "./b"}), lambda v: v["plugins"][0].update(hooks={}),
        lambda v: v["plugins"][0].update(mcpServers={"a": {}}), lambda v: v.update(more=[{"command": "x"}]))],
]


@pytest.mark.parametrize("name,change", UNKNOWN, ids=[f"{n}-{name}" for n, (name, _) in enumerate(UNKNOWN)])
def test_anything_unknown_stops_the_generation(place, repo, name, change):
    value = load(repo, name)
    before = copy.deepcopy(value)
    change(value)
    assert value != before
    save(repo, name, value)
    with pytest.raises(Stop, match="can't be generated"):
        plugins.generate(repo, PROGRAM, place / "out")
    assert [path.name for path in place.iterdir()] == ["repo"]


@pytest.mark.parametrize("data", [b"", b"{", b"[]", b"\xef\xbb\xbf{}", b'{"a": "\xff"}', b'"x"', b"null"], ids=ascii)
@pytest.mark.parametrize("name", FILES)
def test_a_file_that_is_not_the_expected_json_stops_the_generation(place, repo, name, data):
    (repo / name).write_bytes(data)
    with pytest.raises(Stop, match="can't be generated"):
        plugins.generate(repo, PROGRAM, place / "out")


@pytest.mark.parametrize("name", FILES)
def test_a_field_named_twice_stops_the_generation(place, repo, name):
    data = (repo / name).read_bytes()
    (repo / name).write_bytes(b'{"x": 1, "x": 2, ' + data[1:])
    with pytest.raises(Stop, match="names a field twice"):
        plugins.generate(repo, PROGRAM, place / "out")


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_file_more_or_less_in_a_plugin_stops_the_generation(place, repo, provider):
    (repo / f"plugins/{provider}/.DS_Store").write_bytes(b"")  # what a file browser leaves is no part of it
    plugins.generate(repo, PROGRAM, place / "fine")
    (repo / f"plugins/{provider}/commands").mkdir()
    (repo / f"plugins/{provider}/commands/new.md").write_bytes(b"")
    with pytest.raises(Stop, match="commands/new.md isn't a file"):
        plugins.generate(repo, PROGRAM, place / "out")
    (repo / f"plugins/{provider}/commands/new.md").unlink()
    (repo / f"plugins/{provider}/.mcp.json").unlink()
    with pytest.raises(Stop, match=r"\.mcp\.json is missing"):
        plugins.generate(repo, PROGRAM, place / "out")


@pytest.mark.parametrize("kind", ["empty folder", "folder", "file", pytest.param("link to nothing", marks=no_links)])
def test_what_exists_is_refused_and_kept(place, kind, monkeypatch):
    out = place / "out"
    if "folder" in kind:
        out.mkdir()
        if kind == "folder":
            (out / "kept").write_bytes(b"x")
    elif kind == "file":
        out.write_bytes(b"x")
    else:
        out.symlink_to(place / "nothing")
    before = (out.is_dir(), written(out) if out.is_dir() else None, out.is_symlink())
    monkeypatch.setattr(plugins.Path, "mkdir", None)  # refused before anything is made
    with pytest.raises(Stop, match="exists already"):
        plugins.generate(ROOT, PROGRAM, out)
    assert (out.is_dir(), written(out) if out.is_dir() else None, out.is_symlink()) == before
    assert [path.name for path in place.iterdir()] == ["out"]


def test_a_folder_made_meanwhile_is_refused_and_kept(place, monkeypatch):
    put = plugins.put_in_place

    def late(made, folder):
        folder.mkdir()
        put(made, folder)
    monkeypatch.setattr(plugins, "put_in_place", late)
    with pytest.raises(Stop, match="exists already"):
        plugins.generate(ROOT, PROGRAM, place / "out")
    assert [path.name for path in place.iterdir()] == ["out"] and not written(place / "out")


@pytest.mark.parametrize("after", range(len(FILES) + 1))
@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_a_failure_partway_leaves_nothing_and_never_the_folder(place, monkeypatch, after, error):
    count = [0]

    def step(real):
        def call(*args):
            assert not (place / "out").exists()  # nothing has its name while it is being written
            if count[0] == after:
                raise error("stop")
            count[0] += 1
            return real(*args)
        return call
    monkeypatch.setattr(plugins.os, "fsync", step(os.fsync))
    monkeypatch.setattr(plugins.os, "rename", step(os.rename))
    (place / "kept").write_bytes(b"x")
    with pytest.raises(error):
        plugins.generate(ROOT, PROGRAM, place / "out")
    assert [path.name for path in place.iterdir()] == ["kept"]


def test_while_it_is_written_it_has_another_name(place, monkeypatch):
    seen = []
    rename = os.rename

    def look(made, folder):
        seen.append((Path(made).parent, Path(made).name.startswith(".incomplete-"), sorted(written(Path(made)))))
        rename(made, folder)
    monkeypatch.setattr(plugins.os, "rename", look)
    plugins.generate(ROOT, PROGRAM, place / "out")
    assert seen == [(place, True, sorted(FILES))]


def test_the_folder_is_as_readable_as_any_other(place):
    plugins.generate(ROOT, PROGRAM, place / "out")
    (place / "other").mkdir()
    assert (place / "out").stat().st_mode == (place / "other").stat().st_mode
    if system.WINDOWS:  # every entry of its access list is inherited, as a plain folder's are
        import ctypes
        from ctypes import wintypes
        advapi32, kernel32 = ctypes.WinDLL("advapi32"), ctypes.WinDLL("kernel32")
        advapi32.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD] + [ctypes.c_void_p] * 5
        advapi32.GetSecurityDescriptorControl.argtypes = [ctypes.c_void_p] * 3
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        control, revision, descriptor = wintypes.WORD(), wintypes.DWORD(), ctypes.c_void_p()
        assert advapi32.GetNamedSecurityInfoW(str(place / "out"), 1, 4, None, None, None, None, ctypes.byref(descriptor)) == 0
        assert advapi32.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision))
        kernel32.LocalFree(descriptor)
        assert not control.value & 0x1000  # SE_DACL_PROTECTED


@pytest.mark.skipif(not system.WINDOWS, reason="only Windows refuses a rename while a file is held open")
def test_a_rename_windows_refuses_for_a_moment_is_tried_again(place, monkeypatch):
    rename, tries = os.rename, []

    def busy(made, folder):
        tries.append(1)
        if len(tries) < 3:
            raise OSError(13, "held", str(made), 32)  # ERROR_SHARING_VIOLATION, as a virus scanner causes
        rename(made, folder)
    monkeypatch.setattr(plugins.os, "rename", busy)
    monkeypatch.setattr(plugins.time, "sleep", lambda seconds: None)
    plugins.generate(ROOT, PROGRAM, place / "out")
    assert written(place / "out") == sorted(FILES) and len(tries) == 3


@pytest.mark.parametrize("program", [
    "kaiusap.exe", "\\Users\\x\\kaiusap.exe", "C:kaiusap.exe", "\\\\server\\share\\kaiusap.exe", "//server/share/kaiusap.exe",
    "/home/x/kaiusap.exe", "C:\\x\\kaiusap", "C:\\x\\kaiusap.cmd", "C:\\x\\other.exe", "C:\\x\\..\\kaiusap.exe", "C:\\.\\kaiusap.exe",
    "C:\\a${HOME}b\\kaiusap.exe", "C:\\a${b\\kaiusap.exe", 'C:\\a"b\\kaiusap.exe', "C:\\a\nb\\kaiusap.exe", "C:\\a\x00\\kaiusap.exe",
    "C:\\a\x7f\\kaiusap.exe", "C:\\a|b\\kaiusap.exe", "C:\\a*\\kaiusap.exe", "C:\\a?\\kaiusap.exe", "C:\\a<b>\\kaiusap.exe",
    "C:\\a:b\\kaiusap.exe", "C:\\a\ud800\\kaiusap.exe", ""], ids=ascii)
def test_a_path_that_cannot_be_written_safely_is_refused(place, program):
    with pytest.raises(Stop, match="can't name"):
        plugins.generate(ROOT, program, place / "out")
    assert not list(place.iterdir())


def test_a_path_with_forward_slashes_gives_the_same_files(place):
    plugins.generate(ROOT, PROGRAM, place / "a")
    plugins.generate(ROOT, PROGRAM.replace("\\", "/"), place / "b")
    assert all((place / "a" / name).read_bytes() == (place / "b" / name).read_bytes() for name in FILES)


# ----- on Windows, through the real shells ---------------------------------------------------------------------

STAND_IN = r'''use std::io::{Read, Write};
fn main() {
    let mut given = Vec::new();
    std::io::stdin().read_to_end(&mut given).unwrap();
    let hex = |b: &[u8]| b.iter().map(|x| format!("{x:02x}")).collect::<String>();
    let args: Vec<String> = std::env::args().skip(1).collect();
    write!(std::io::stdout(), "{} {} Zo\u{eb}\n", hex(args.join("\n").as_bytes()), hex(&given)).unwrap();
    std::process::exit(std::env::var("STAND_IN_EXIT").map_or(0, |code| code.parse().unwrap()));
}
'''
GIVEN = b'{"prompt":"Zo\xc3\xab \xe6\x97\xa5"}\r\nx\n\xff\x00end'
FOLDERS = ["plain", "a b", "o'brien", "a$b", "$(x)", "a`b", "a&b", "(a)", "100%", "%PATH%", "a!b", "[a]", "a;b", "Zo\u00eb",
           "\u65e5\u672c", "o\u2019brien", "\u2018x\u201a", "a\u201bb", "{a,b}", "~a", "-a", "#a", "@a", "a^b", "\U0001f600",
           "a'$HOME `x` & (y) %z% !q [w] ;\u65e5\u672cZo\u00eb"]


@pytest.fixture(scope="module")
def stand_in(tmp_path_factory):
    folder = tmp_path_factory.mktemp("stand-in")
    (folder / "main.rs").write_text(STAND_IN, encoding="utf-8")
    if RUSTC is None:
        pytest.skip("rustc isn't installed")
    subprocess.run([RUSTC, "--edition=2021", "-o", str(folder / "kaiusap.exe"), str(folder / "main.rs")], check=True,
                   capture_output=True, timeout=120)
    return folder / "kaiusap.exe"


def git_bash():
    git = shutil.which("git")
    for folder in Path(git).parents if git else ():
        if (folder / "bin" / "bash.exe").exists() and (folder / "usr" / "bin" / "bash.exe").exists():
            return str(folder / "bin" / "bash.exe")
    return None


# Found here, before a test's PATH holds no program.
GIT_BASH, PWSH, RUSTC = git_bash(), shutil.which("pwsh"), shutil.which("rustc")
POWERSHELL = shutil.which("powershell")  # Windows PowerShell 5.1, which Codex uses when there is no PowerShell 7
START = subprocess.Popen


def ran(argv, code):
    environ = {key: value for key, value in os.environ.items() if key not in {"LANG", "LC_ALL", "LC_CTYPE"}}
    done = subprocess.run(argv, input=GIVEN, capture_output=True, timeout=60, env={**environ, "STAND_IN_EXIT": str(code)})
    args, given, text = done.stdout.split(b" ", 2)
    assert (done.stderr, text) == (b"", "Zo\u00eb\n".encode())
    return bytes.fromhex(args.decode()).decode().split("\n"), bytes.fromhex(given.decode()), done.returncode


@windows
@pytest.mark.parametrize("name", FOLDERS, ids=ascii)
def test_the_generated_commands_run_from_any_user_folder(place, stand_in, name, monkeypatch):
    shells = [(provider, shell) for provider, shell in [
        ("claude", [GIT_BASH, "-c"]), ("codex", [PWSH, "-NoProfile", "-Command"]),
        ("codex", [POWERSHELL, "-NoProfile", "-Command"])] if shell[0]]  # each shell this machine has
    if not shells:
        pytest.skip("neither Git Bash nor PowerShell is installed")
    program = place / name / "bin" / "kaiusap.exe"
    program.parent.mkdir(parents=True)
    shutil.copyfile(stand_in, program)
    plugins.generate(ROOT, str(program), place / "out")

    def start(argv, *args, **options):  # the two shells and the stand-in, and no other program
        assert argv[0] in {GIT_BASH, PWSH, POWERSHELL, str(program)}
        return START(argv, *args, **options)
    monkeypatch.setattr(subprocess, "Popen", start)
    for provider, shell in shells:
        hooks = load(place / "out", f"plugins/{provider}/hooks/hooks.json")["hooks"]
        for code, event in zip((0, 1, 2), hooks):
            command = hooks[event][0]["hooks"][0]["command"]
            assert ran([*shell, command], code) == (["hook", provider, event], GIVEN, code)
        server = load(place / "out", f"plugins/{provider}/.mcp.json")["mcpServers"]["kaiusap"]
        assert ran([server["command"], *server["args"]], 0) == (["mcp", provider], GIVEN, 0)
