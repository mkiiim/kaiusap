"""Version folders: each build gets a new folder that counts only once its finished mark is written last; a failure
removes what it made, a stop by force leaves a folder that never counts, and two builds never run at once."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from kaiusap import system

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from installer import versions  # noqa: E402
from installer.context import Context, Stop, StepFailed  # noqa: E402

# Taken here, before a test's PATH holds no program and starting one is guarded.
REAL_PATH, START = os.environ.get("PATH", ""), subprocess.Popen
BUILD = {"version": "0.4.1", "commit": "c7a1d7b35c20d5930219ac486f653ef840caece5", "commit_date": "2026-12-02T10:00:00Z",
         "dirty": False}
NOW = datetime(2026, 12, 2, 18, 30, 5, tzinfo=timezone.utc)


@pytest.fixture
def tmp_path():
    """A short folder: pytest's own sits so deep that a version folder's files pass Windows' 260 characters."""
    import tempfile
    folder = Path(tempfile.mkdtemp(prefix="v", dir=tempfile.gettempdir()))
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


class Machine:
    """A runner standing in for uv and the built kaiusap: it makes the files they would, and records each command."""

    def __init__(self, reports=None):
        self.commands = []
        self.reports = json.dumps(BUILD) if reports is None else reports
        self.fail = None  # the command, by its first two words, that exits 1
        self.during = None  # called with each command before it runs

    def run(self, argv, limit, env, cwd):
        self.commands.append(argv)
        if self.during:
            self.during(argv)
        words = " ".join(Path(argv[0]).name if i == 0 else a for i, a in enumerate(argv[:3]))
        if self.fail and words.startswith(self.fail):
            return 1, "failed on purpose"
        if argv[:2] == ["uv", "venv"]:
            (Path(argv[-1]) / "Scripts").mkdir(parents=True)
            (Path(argv[-1]) / "Scripts" / "python.exe").write_bytes(b"")
        elif argv[:3] == ["uv", "pip", "install"]:
            (Path(argv[5]).parent / "kaiusap.exe").write_bytes(b"MZ")
        elif argv[0] == "rustc":
            Path(argv[argv.index("-o") + 1]).write_bytes(b"MZ launcher")
            Path(argv[argv.index("-o") + 1]).with_suffix(".pdb").write_bytes(b"debug")
        elif argv[1:] == ["version", "--json"]:
            return 0, self.reports
        return 0, ""


@pytest.fixture
def machine():
    return Machine()


def launcher(tmp_path):
    """The program the plugin files name: the launcher in the home's ~/.local/bin."""
    return str(tmp_path / "home" / ".local" / "bin" / "kaiusap.exe")


ELSEWHERE_LAUNCHER = "C:\\Users\\someone\\.local\\bin\\kaiusap.exe"


@pytest.fixture(autouse=True)
def drive_path_elsewhere(tmp_path, monkeypatch):
    """On macOS and Linux a home has no drive, and the generator rightly takes only a Windows path. There the build's
    program is checked to be the home's launcher, then the real generator writes the files for that launcher as a
    Windows path would name it."""
    if system.WINDOWS:
        return
    generate = versions.plugins.generate

    def as_on_windows(repo, program, folder):
        assert program == launcher(tmp_path), program
        return generate(repo, ELSEWHERE_LAUNCHER, folder)
    monkeypatch.setattr(versions.plugins, "generate", as_on_windows)


def context(tmp_path, machine):
    return Context(environ={"USERPROFILE": str(tmp_path / "home"), "HOME": str(tmp_path / "home"), "PATH": ""},
                   run=machine.run, windows=True, now=lambda: NOW)


def build(tmp_path, machine, python="C:/Python/python.exe"):
    return versions.build(context(tmp_path, machine), ROOT, python, BUILD)


def names(tmp_path):
    folder = tmp_path / "home" / ".local" / "share" / "kaiusap" / "versions"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_a_folder_is_named_by_version_commit_time_and_six_hex(monkeypatch):
    assert versions.folder_name(BUILD, NOW, "3fa92c") == "0.4.1+c7a1d7b-20261202T183005Z-3fa92c"
    from datetime import timedelta
    toronto = NOW.astimezone(timezone(timedelta(hours=-5)))  # the same moment, in local time: the name is in UTC
    assert versions.folder_name(BUILD, toronto, "3fa92c") == "0.4.1+c7a1d7b-20261202T183005Z-3fa92c"
    assert versions.folder_name({**BUILD, "commit": None}, NOW, "000000").startswith("0.4.1+nocommit-")
    for bad in ["0.4 1", "../x", "0.4/1", "", ".4", "a" * 90, "caf\u00e9", "0.4\\1", "0.4:1"]:
        with pytest.raises(Stop, match="can't name a folder"):
            versions.folder_name({**BUILD, "version": bad}, NOW, "000000")


def test_a_build_fills_a_new_folder_and_writes_its_mark_last(tmp_path, machine, monkeypatch):
    seen = []
    machine.during = lambda argv: seen.append(sorted(p.name for p in folder_of(tmp_path).iterdir()))
    replaced = []
    replace = versions.system.replace
    monkeypatch.setattr(versions.system, "replace",
                        lambda a, b, *rest: replaced.append((Path(a), Path(b))) or replace(a, b, *rest))
    folder = build(tmp_path, machine)
    # The mark is written whole beside its name, then given it: a stop mid-write never leaves a mark that counts.
    (written, mark_path), = replaced
    assert mark_path == folder / versions.MARK and written.parent == folder and written.name != versions.MARK
    assert folder.parent == tmp_path / "home" / ".local" / "share" / "kaiusap" / "versions"
    assert folder.name == versions.folder_name(BUILD, NOW, folder.name[-6:])
    assert [c[:3] for c in machine.commands] == [["uv", "venv", "--quiet"], ["uv", "pip", "install"],
                                                [str(folder / "Scripts" / "kaiusap.exe"), "version", "--json"],
                                                ["rustc", "--edition=2021", "-C"]]
    assert machine.commands[3][-3:] == ["-o", str(folder / "launcher.exe"), str(ROOT / "native" / "launcher.rs")]
    assert machine.commands[0][-3:] == ["--python", "C:/Python/python.exe", str(folder)]
    assert machine.commands[1][-1] == str(ROOT)
    assert all(versions.MARK not in names_ for names_ in seen)  # never there while it was built
    mark = json.loads((folder / versions.MARK).read_text(encoding="utf-8"))
    assert mark == {"name": folder.name, "version": "0.4.1", "commit": BUILD["commit"], "commit_date": BUILD["commit_date"],
                    "dirty": False, "python": "C:/Python/python.exe", "built_at": mark["built_at"]}
    assert versions.mark(folder) == mark and versions.finished(context(tmp_path, machine)) == [folder]
    assert {p.name for p in folder.iterdir()} == {versions.MARK, "Scripts", "plugins", "launcher.exe"}  # nothing else
    hooks = json.loads((folder / "plugins" / "plugins" / "codex" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    named = launcher(tmp_path) if system.WINDOWS else ELSEWHERE_LAUNCHER
    assert named in hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"]


def folder_of(tmp_path):
    folders = [p for p in (tmp_path / "home" / ".local" / "share" / "kaiusap" / "versions").iterdir() if p.is_dir()]
    return folders[0]


@pytest.mark.parametrize("step,reports", [
    ("uv venv", None), ("uv pip", None), ("kaiusap.exe version", None),
    (None, json.dumps({**BUILD, "commit": "0000000"})), (None, "not json"), (None, json.dumps({**BUILD, "version": "0.4.2"})),
    (None, json.dumps({**BUILD, "dirty": True}))], ids=["venv", "install", "version exits", "other commit", "not json",
                                                       "other version", "dirty"])
def test_a_failed_build_removes_its_folder_and_keeps_every_other(tmp_path, step, reports):
    earlier = build(tmp_path, Machine())
    machine = Machine(reports)
    machine.fail = step
    with pytest.raises(StepFailed):
        build(tmp_path, machine)
    assert names(tmp_path) == sorted([versions.LOCK, earlier.name]) and versions.mark(earlier)


def test_a_failure_while_the_plugins_are_generated_removes_the_folder(tmp_path, machine, monkeypatch):
    def refuse(repo, program, folder):
        raise Stop("The Windows plugins can't be generated: on purpose")
    monkeypatch.setattr(versions.plugins, "generate", refuse)
    with pytest.raises(Stop):
        build(tmp_path, machine)
    assert names(tmp_path) == [versions.LOCK]


def test_ctrl_c_during_a_build_removes_its_folder(tmp_path, machine):
    def interrupt(argv):
        if argv[:3] == ["uv", "pip", "install"]:
            raise KeyboardInterrupt
    machine.during = interrupt
    with pytest.raises(KeyboardInterrupt):
        build(tmp_path, machine)
    assert names(tmp_path) == [versions.LOCK]


def test_a_name_in_use_is_never_reused(tmp_path, machine, monkeypatch):
    tokens = iter(["aaaaaa", "aaaaaa", "bbbbbb"])
    monkeypatch.setattr(versions, "token", lambda: next(tokens))
    first = build(tmp_path, machine)
    (first / "kept").write_bytes(b"x")
    second = build(tmp_path, Machine())
    assert (first.name[-6:], second.name[-6:]) == ("aaaaaa", "bbbbbb") and (first / "kept").read_bytes() == b"x"


def test_a_folder_counts_only_with_its_own_mark_and_program(tmp_path, machine):
    folder = build(tmp_path, machine)
    ctx = context(tmp_path, machine)
    other = folder.with_name(folder.name.replace(folder.name[-6:], "ffffff"))
    shutil.copytree(folder, other)
    assert versions.mark(other) is None and versions.finished(ctx) == [folder]  # its mark names the folder it was made in
    (other / versions.MARK).unlink()
    assert versions.mark(other) is None
    (other / versions.MARK).write_text("{", encoding="utf-8")
    assert versions.mark(other) is None
    shutil.copyfile(folder / versions.MARK, other / versions.MARK)
    mark = json.loads((other / versions.MARK).read_text(encoding="utf-8"))
    (other / versions.MARK).write_text(json.dumps({**mark, "name": other.name}), encoding="utf-8")
    assert versions.mark(other)  # whole, with its own mark: it counts
    shutil.rmtree(other / "plugins")
    assert versions.mark(other) is None  # without the plugin files rollback needs, it doesn't
    (folder / "Scripts" / "kaiusap.exe").unlink()
    assert versions.mark(folder) is None and versions.finished(ctx) == []


def test_two_builds_at_once_one_waits_for_nothing_and_stops(tmp_path):
    """While one build runs, another stops before making anything; the first finishes as if alone."""
    first_started, release = threading.Event(), threading.Event()
    first = Machine()

    def hold(argv):
        if argv[:3] == ["uv", "pip", "install"]:
            first_started.set()
            release.wait(30)
    first.during = hold
    result = {}
    thread = threading.Thread(target=lambda: result.setdefault("folder", build(tmp_path, first)))
    thread.start()
    assert first_started.wait(30)
    second = Machine()
    with pytest.raises(StepFailed, match="another install is building a version now"):
        build(tmp_path, second)
    assert second.commands == [] and len([n for n in names(tmp_path) if n != versions.LOCK]) == 1
    release.set()
    thread.join(30)
    assert versions.finished(context(tmp_path, first)) == [result["folder"]]
    assert versions.mark(build(tmp_path, Machine()))  # and the next build goes ahead


CHILD = """
import json, os, sys, time
from datetime import datetime, timezone
sys.path[:0] = [{root!r}, {src!r}]
from installer import versions
from installer.context import Context
step = sys.argv[1]
def run(argv, limit, env, cwd):
    if step in " ".join(map(str, argv[:3])):
        print("holding", flush=True); time.sleep(60)
    if argv[:2] == ["uv", "venv"]:
        os.makedirs(os.path.join(argv[-1], "Scripts")); open(os.path.join(argv[-1], "Scripts", "python.exe"), "wb").close()
    elif argv[:3] == ["uv", "pip", "install"]:
        open(os.path.join(os.path.dirname(argv[5]), "kaiusap.exe"), "wb").close()
    elif argv[0] == "rustc":
        open(argv[argv.index("-o") + 1], "wb").close()
    elif argv[1:] == ["version", "--json"]:
        return 0, json.dumps({build!r})
    return 0, ""
home = sys.argv[2]
ctx = Context(environ={{"USERPROFILE": home, "HOME": home, "PATH": ""}}, run=run, windows=True)
print(versions.build(ctx, {root!r}, "python", {build!r}), flush=True)
"""


def start(tmp_path, step):
    code = CHILD.format(root=str(ROOT), src=str(ROOT / "src"), build=BUILD)
    child = subprocess.Popen([sys.executable, "-c", code, step, str(tmp_path / "home")], stdout=subprocess.PIPE, text=True)
    assert child.stdout.readline().strip() == "holding"
    return child


@pytest.mark.parametrize("step", ["uv venv", "uv pip install", "version --json"])
def test_a_build_stopped_by_force_leaves_a_folder_that_never_counts(tmp_path, step):
    child = start(tmp_path, step)
    child.kill()
    child.wait()
    child.stdout.close()
    left = [n for n in names(tmp_path) if n != versions.LOCK]
    ctx = Context(environ={"USERPROFILE": str(tmp_path / "home"), "HOME": str(tmp_path / "home")}, windows=True)
    assert len(left) == 1 and versions.finished(ctx) == []
    # and the lock went with the process: the next build goes ahead, and leaves the stopped one as it was
    folder = build(tmp_path, Machine())
    assert versions.finished(ctx) == [folder] and left[0] in names(tmp_path)


def test_two_installs_at_once_in_two_processes(tmp_path):
    child = start(tmp_path, "uv pip install")
    try:
        with pytest.raises(StepFailed, match="another install"):
            build(tmp_path, Machine())
    finally:
        child.kill()
        child.wait()
        child.stdout.close()


@pytest.mark.skipif(not system.WINDOWS or os.environ.get("KAIUSAP_REAL_BUILD") != "1",
                    reason="a real build with uv, on Windows, when KAIUSAP_REAL_BUILD=1")
def test_a_real_build(tmp_path, monkeypatch):
    """uv and rustc, as the installer runs them; the folder runs `kaiusap version`."""
    uv = shutil.which("uv", path=REAL_PATH)

    def start(argv, *args, **options):  # uv and the built program, and no other
        assert Path(argv[0]).name.lower() in {"uv.exe", "kaiusap.exe"}, argv[0]
        return START(argv, *args, **options)
    monkeypatch.setattr(subprocess, "Popen", start)
    from installer.checks import checkout_build
    environ = {**os.environ, "USERPROFILE": str(tmp_path / "home"), "PATH": REAL_PATH}
    ctx = Context(environ=environ, windows=True)
    found = checkout_build(ctx, ROOT)
    began = time.monotonic()
    folder = versions.build(ctx, ROOT, sys._base_executable, found)
    took = time.monotonic() - began
    files = [f for f in folder.rglob("*") if f.is_file()]
    deepest = max(len(str(f.relative_to(folder))) for f in files)
    print(f"real build: {took:.1f} s, {sum(f.stat().st_size for f in files) / 2 ** 20:.0f} MB, {len(files)} files, "
          f"name {len(folder.name)} and deepest path {deepest} characters inside the folder, {uv}")
    assert versions.finished(ctx) == [folder]
    assert json.loads(subprocess.run([str(versions.program(folder)), "version", "--json"], capture_output=True,
                                     timeout=60).stdout)["version"] == found["version"]



# ----- the current version and the launcher ---------------------------------------------------------------------

def test_a_folder_counts_only_with_its_launcher(tmp_path, machine):
    folder = build(tmp_path, machine)
    (folder / "launcher.exe").unlink()
    assert versions.mark(folder) is None


def test_current_names_a_finished_version_in_one_rename(tmp_path, machine, monkeypatch):
    ctx = context(tmp_path, machine)
    first = build(tmp_path, machine)
    assert versions.current(ctx) is None
    replaced = []
    replace = versions.system.replace
    monkeypatch.setattr(versions.system, "replace",
                        lambda a, b, *rest: replaced.append((Path(a), Path(b))) or replace(a, b, *rest))
    versions.set_current(ctx, first)
    (written, target), = replaced
    assert target == versions.root(ctx) / "current" and written.parent == target.parent and written.name != "current"
    assert target.read_bytes() == first.name.encode() + b"\n" and versions.current(ctx) == first
    second = build(tmp_path, Machine())
    versions.set_current(ctx, second)
    assert versions.current(ctx) == second
    assert sorted(p.name for p in versions.root(ctx).iterdir()) == sorted([".building", "current", first.name, second.name])


def test_only_a_finished_version_here_can_be_made_current(tmp_path, machine):
    ctx = context(tmp_path, machine)
    folder = build(tmp_path, machine)
    versions.set_current(ctx, folder)
    unfinished = versions.root(ctx) / (folder.name[:-6] + "ffffff")
    unfinished.mkdir()
    elsewhere = tmp_path / "elsewhere" / folder.name
    shutil.copytree(folder, elsewhere)
    for wrong in (unfinished, elsewhere, versions.root(ctx) / "nothing"):
        with pytest.raises(StepFailed, match="isn't a finished version"):
            versions.set_current(ctx, wrong)
    assert versions.current(ctx) == folder  # unchanged


@pytest.mark.parametrize("content", [b"", b"\n", b"../x\n", b"x\n", b"\xff\n"], ids=ascii)
def test_a_current_file_that_names_no_finished_version_is_none(tmp_path, machine, content):
    ctx = context(tmp_path, machine)
    build(tmp_path, machine)
    (versions.root(ctx) / "current").write_bytes(content)
    assert versions.current(ctx) is None


def test_the_launcher_is_put_in_place_and_an_old_one_set_aside(tmp_path, machine):
    ctx = context(tmp_path, machine)
    first = build(tmp_path, machine)
    target = ctx.kaiusap_bin
    assert versions.place_launcher(ctx, first) is None and target.read_bytes() == b"MZ launcher"
    assert versions.place_launcher(ctx, first) is None  # the same bytes: left alone
    second = build(tmp_path, Machine())
    (second / "launcher.exe").write_bytes(b"MZ newer launcher")
    aside = versions.place_launcher(ctx, second)
    assert target.read_bytes() == b"MZ newer launcher" and aside.read_bytes() == b"MZ launcher"
    assert aside.parent == target.parent and aside.name.startswith("kaiusap.exe.old-")
    assert sorted(p.name for p in target.parent.iterdir()) == sorted(["kaiusap.exe", aside.name])  # no temporary file


def test_a_failed_launcher_rename_puts_the_old_one_back(tmp_path, machine, monkeypatch):
    ctx = context(tmp_path, machine)
    versions.place_launcher(ctx, build(tmp_path, machine))
    newer = build(tmp_path, Machine())
    (newer / "launcher.exe").write_bytes(b"MZ newer")
    rename, calls = os.rename, []

    def second_fails(a, b):
        calls.append(Path(b).name)
        if len(calls) == 2:
            raise PermissionError("held")
        rename(a, b)
    monkeypatch.setattr(versions.os, "rename", second_fails)
    with pytest.raises(PermissionError):
        versions.place_launcher(ctx, newer)
    assert ctx.kaiusap_bin.read_bytes() == b"MZ launcher" and sorted(p.name for p in ctx.kaiusap_bin.parent.iterdir()) == [
        "kaiusap.exe"]


def test_only_a_finished_versions_launcher_is_put_in_place(tmp_path, machine):
    ctx = context(tmp_path, machine)
    folder = build(tmp_path, machine)
    (folder / versions.MARK).unlink()
    with pytest.raises(StepFailed, match="isn't a finished version"):
        versions.place_launcher(ctx, folder)
    assert not ctx.kaiusap_bin.exists()


REAL_RUSTC = shutil.which("rustc")


@pytest.mark.skipif(not system.WINDOWS or REAL_RUSTC is None,
                    reason="Windows won't replace a running program; rustc builds one")
def test_a_running_launcher_is_set_aside_and_keeps_running(tmp_path, machine):
    """The launcher in place is a real program, running, while a new one is put in place."""
    ctx = context(tmp_path, machine)
    first = build(tmp_path, machine)
    (tmp_path / "sleep.rs").write_text("fn main() { std::thread::sleep(std::time::Duration::from_secs(30)) }")
    # Built in a folder of its own: the fake build left a launcher.pdb that isn't a real debug file, which the
    # MSVC linker would try to update.
    (tmp_path / "real").mkdir()
    built = START([REAL_RUSTC, "-o", str(tmp_path / "real" / "launcher.exe"), str(tmp_path / "sleep.rs")],
                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    errors = built.communicate(timeout=120)[1]
    assert built.returncode == 0, errors
    shutil.copyfile(tmp_path / "real" / "launcher.exe", first / "launcher.exe")
    versions.place_launcher(ctx, first)
    running = START([str(ctx.kaiusap_bin)])
    try:
        time.sleep(.5)
        with pytest.raises(PermissionError):
            ctx.kaiusap_bin.unlink()  # what a plain replace would need
        newer = build(tmp_path, Machine())
        (newer / "launcher.exe").write_bytes(b"MZ newer")
        aside = versions.place_launcher(ctx, newer)
        assert ctx.kaiusap_bin.read_bytes() == b"MZ newer" and running.poll() is None and aside.exists()
    finally:
        running.kill()
        running.wait()


@pytest.mark.skipif(not system.WINDOWS, reason="Windows refuses a plain rename over a file that is open")
def test_current_is_replaced_while_a_launcher_reads_it(tmp_path, machine):
    """Held open as a starting launcher holds it, sharing reading, writing and deleting: the plain rename is refused
    then, and the one kaiusap's store uses isn't."""
    import ctypes
    from ctypes import wintypes
    ctx = context(tmp_path, machine)
    first, second = build(tmp_path, machine), build(tmp_path, Machine())
    versions.set_current(ctx, first)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                     wintypes.DWORD, wintypes.HANDLE]
    handle = kernel32.CreateFileW(str(versions.root(ctx) / "current"), 0x80000000, 7, None, 3, 0, None)
    assert handle not in (None, wintypes.HANDLE(-1).value)
    try:
        versions.set_current(ctx, second)
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(handle))
    assert versions.current(ctx) == second


def test_the_newest_folder_built_from_a_checkout_is_the_one_matched(tmp_path):
    from datetime import timedelta
    older = versions.build(context(tmp_path, Machine()), ROOT, "python", BUILD)
    later = Context(environ={"USERPROFILE": str(tmp_path / "home"), "HOME": str(tmp_path / "home"), "PATH": ""},
                    run=Machine().run, windows=True, now=lambda: NOW + timedelta(hours=1))
    newer = versions.build(later, ROOT, "python", BUILD)
    assert versions.matching(later, BUILD) == newer != older
    assert versions.matching(later, {**BUILD, "commit": "0" * 40}) is None
