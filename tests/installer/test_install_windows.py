"""The install on Windows, on a fake machine: a version folder, the plugins folder, the launcher and `current`, then
the marketplaces registered at the plugins folder, never the checkout. A stop after any change leaves the kaiusap
that worked before working, or none, and the next ./install.sh finishes. Runs on every system."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from kaiusap import system

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from installer import flow, plan, plugin_folder, plugins, versions  # noqa: E402
from installer_fakes import COMMIT, Machine, install_fake_edits  # noqa: E402

OPENCODE = f"{'OpenCode':<22} not supported on Windows yet, skipped"
ELSEWHERE_LAUNCHER = "C:\\Users\\someone\\.local\\bin\\kaiusap.exe"
OTHER = "f" * 40
THIRD = "a" * 40
# What a removal says of what a running kaiusap keeps, naming the command that removes it once it has stopped
REMIND = "Start Codex and choose Review hooks or Trust all"  # the closing's reminder to approve Codex hooks
KEPT_FOR_INSTALL = "a running kaiusap still uses it; run ./install.sh again once it has stopped to remove it"
KEPT_FOR_UNINSTALL = ("a running kaiusap still uses it; run ./install.sh --uninstall again once it has stopped to "
                      "remove it")
START = subprocess.Popen  # found before the tests guard it, to run a real program from a set-aside launcher's path


@pytest.fixture
def tmp_path():
    """A short folder: pytest's own sits so deep that a version folder's files pass Windows' 260 characters."""
    import tempfile
    folder = Path(tempfile.mkdtemp(prefix="w", dir=tempfile.gettempdir()))
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture(autouse=True)
def fake_edits(monkeypatch):
    install_fake_edits(monkeypatch)


@pytest.fixture(autouse=True)
def drive_path_elsewhere(monkeypatch):
    """On macOS and Linux a home has no drive, and the generator rightly takes only a Windows path: there it writes
    the files for a Windows launcher path, after checking the build names the home's launcher."""
    if system.WINDOWS:
        return
    generate = plugins.generate

    def as_on_windows(repo, program, folder):
        assert program.endswith(os.path.join(".local", "bin", "kaiusap.exe")), program
        return generate(repo, ELSEWHERE_LAUNCHER, folder)
    monkeypatch.setattr(plugins, "generate", as_on_windows)


class WindowsMachine(Machine):
    """The fake machine as Windows: programs are .exe files, the home comes from USERPROFILE, and uv, rustc and the
    built kaiusap make the files a real build would."""

    def __init__(self, tmp_path, **options):
        super().__init__(tmp_path, **options)
        for name in ("plugins/claude", "plugins/codex", ".claude-plugin", ".agents"):
            shutil.rmtree(self.repo / name, ignore_errors=True)
            shutil.copytree(ROOT / name, self.repo / name)
        (self.repo / "native").mkdir(exist_ok=True)
        (self.repo / "native" / "launcher.rs").write_text("fn main() {}\n")
        self.built = {}  # version folder -> its build

    def tool(self, name):
        super().tool(name)  # the plain name too: kaiusap's own checks use shutil.which, which on macOS and Linux won't add .exe
        path = self.bin / f"{name}.exe"
        path.write_bytes(b"MZ")
        return path

    @property
    def environ(self):
        return {**super().environ, "USERPROFILE": str(self.home), "KAIUSAP_INSTALL_PYTHON": "C:\\Python312\\python.exe"}

    def context(self, interactive=True, answers=None):
        ctx = super().context(interactive, answers)
        ctx.windows, ctx.install_python = True, "C:\\Python312\\python.exe"
        ctx._command_lines = lambda: list(self.processes)
        return ctx

    @property
    def kaiusap_bin(self):
        return self.home / ".local" / "bin" / "kaiusap.exe"

    @property
    def plugins_root(self):
        return self.home / ".local" / "share" / "kaiusap" / "plugins"

    @property
    def versions_root(self):
        return self.home / ".local" / "share" / "kaiusap" / "versions"

    def run(self, argv, limit=None, env=None, cwd=None):
        argv = [str(a) for a in argv]
        if Path(argv[0]).name == "kaiusap.exe":
            self.calls.append(argv)
            return self.cmd_built(Path(argv[0]), argv[1:])
        name = Path(argv[0]).name.removesuffix(".exe")
        return super().run([name, *argv[1:]], limit, env, cwd)

    def cmd_uv(self, args):
        if args[:2] == ["venv", "--quiet"]:
            (Path(args[-1]) / "Scripts").mkdir(parents=True)
            (Path(args[-1]) / "Scripts" / "python.exe").write_bytes(b"MZ")
            (Path(args[-1]) / "pyvenv.cfg").write_text("home = C:\\Python312\n")
            return 0, ""
        if args[:3] == ["pip", "install", "--quiet"]:
            folder = Path(args[4]).parent.parent
            (folder / "Scripts" / "kaiusap.exe").write_bytes(b"MZ kaiusap")
            self.built[str(folder)] = {"version": self.versions[self.commit], "commit": self.commit, "dirty": False}
            return 0, ""
        return super().cmd_uv(args)

    def cmd_rustc(self, args):
        if "-o" in args:
            Path(args[args.index("-o") + 1]).write_bytes(f"MZ launcher {self.commit}".encode())
            return 0, ""
        return super().cmd_rustc(args)

    def cmd_built(self, program, args):
        """The version's own kaiusap.exe, or the launcher, which starts the version `current` names."""
        if program == self.kaiusap_bin:
            folder = versions.current(self.ctx)
            if folder is None:
                return 1, "kaiusap can't start: current is missing. Run ./install.sh.\n"
        else:
            folder = program.parent.parent
        if args == ["version", "--json"]:
            return 0, json.dumps(self.built[str(folder)])
        return self.cmd_kaiusap(args)

    def working(self):
        """A kaiusap the plugins can start: the launcher, and a finished version `current` names."""
        return self.kaiusap_bin.exists() and versions.current(self.ctx) is not None


def install(machine, *args, answers=("y",)):
    ctx = machine.context(answers=list(answers))
    return flow.main(list(args), ctx)


@pytest.fixture
def machine(tmp_path):
    return WindowsMachine(tmp_path)


def test_a_fresh_install_builds_places_and_registers_at_the_plugins_folder(machine):
    assert install(machine) == 0
    text = machine.text()
    folder = versions.current(machine.ctx)
    assert folder is not None and folder.parent == machine.versions_root and machine.working()
    assert plugin_folder.files(machine.plugins_root) == plugin_folder.files(folder / "plugins")
    assert machine.kaiusap_bin.read_bytes() == f"MZ launcher {COMMIT}".encode()
    root = str(machine.plugins_root)
    changing = [c for c in machine.commands() if c[0] in {"claude", "codex"}]
    assert changing == [["claude", "plugin", "marketplace", "add", root], ["claude", "plugin", "install", "kaiusap@kaiusap"],
                        ["codex", "plugin", "marketplace", "add", root], ["codex", "plugin", "add", "kaiusap@kaiusap"],
                        ["codex", "app-server", "daemon", "restart"]]
    assert str(machine.repo) not in json.dumps([c for c in machine.commands() if c[0] in {"claude", "codex"}])
    steps = [change["step"] for change in machine.record()["changes"]]
    assert steps == ["version", "plugins", "current", "launcher", "claude-marketplace", "claude-plugin",
                     "codex-marketplace", "codex-plugin", "codex-title", "codex-daemon"]
    record = {c["step"]: c["record"] for c in machine.record()["changes"]}
    assert record["version"] == {"folder": str(folder)} and record["current"] == {"name": folder.name, "previous": None}
    assert record["launcher"] == {"path": str(machine.kaiusap_bin), "from": folder.name, "aside": None}
    assert record["plugins"]["made"] and record["plugins"]["target"] == root
    for line in ("Build kaiusap 0.1.0", "Put kaiusap's plugins in ~", "Put the kaiusap launcher at ~",
                 "Make kaiusap 0.1.0", OPENCODE,
                 "Check any time with: kaiusap setup", "Undo with: ./install.sh --uninstall"):
        assert line in text, line
    assert "uv tool" not in text


def test_the_plan_shows_the_windows_steps_and_changes_nothing(machine):
    assert install(machine, "--plan", answers=()) == 0
    text = machine.text()
    assert all(step in text for step in ("Build kaiusap 0.1.0", "into a new folder in ~", "Put kaiusap's plugins in ~",
                                         "Put the kaiusap launcher at ~", "Make kaiusap 0.1.0 (e26fa5c) the version that starts",
                                         "Add the kaiusap marketplace to Claude Code", "Add the kaiusap marketplace to Codex"))
    assert "Nothing was changed (--plan)." in text and not machine.versions_root.exists() and not machine.kaiusap_bin.exists()
    assert [c for c in machine.commands() if c[0] in {"uv", "claude", "codex"}] == []


def test_a_second_run_finds_everything_in_place(machine):
    install(machine)
    machine.output.clear()
    machine.calls.clear()
    assert install(machine) == 0
    assert "Everything is in place. Nothing to change." in machine.text()
    assert [c for c in machine.commands() if c[0] in {"uv", "rustc", "claude", "codex"}] == []


def test_a_second_run_takes_codexs_long_path_form_of_the_plugins_folder_as_the_same(machine):
    r"""Codex stores the marketplace it was given as \\?\C:\...; that is the plugins folder, so nothing is planned."""
    install(machine)
    machine.codex_toml(lambda data: data["marketplaces"]["kaiusap"].update(
        source=plan.LONG_PATH + data["marketplaces"]["kaiusap"]["source"]))
    machine.output.clear()
    machine.calls.clear()
    assert install(machine) == 0
    assert "Everything is in place. Nothing to change." in machine.text()
    assert [c for c in machine.commands() if c[0] in {"claude", "codex"}] == []


@pytest.mark.parametrize("source,folder,same", [
    (r"\\?\C:\Users\x\plugins", r"C:\Users\x\plugins", True),
    (r"\\?\UNC\server\share\plugins", r"\\server\share\plugins", True),
    (r"\\?\unc\server\share\plugins", r"\\server\share\plugins", True),
    (r"C:\Users\X\Plugins", r"c:\users\x\plugins", True),
    (r"\\?\c:\users\x\plugins", r"C:\Users\X\Plugins", True),
    (r"\\?\C:\Users\x\plugins", r"C:\Users\x\other", False),
    (r"\\?\UNC\server\share\plugins", r"\\server\other\plugins", False),
], ids=["long path", "long UNC", "long unc, lower case", "case", "both", "another folder", "another share"])
def test_windows_paths_compare_without_the_long_path_prefix_or_case(monkeypatch, source, folder, same):
    monkeypatch.setattr(plan.os.path, "realpath", lambda path: path)  # strings only: no share or drive is looked up
    assert plan.same_folder(source, folder, windows=True) is same


@pytest.mark.skipif(system.WINDOWS, reason="macOS and Linux")
def test_elsewhere_folders_compare_as_before(tmp_path):
    (tmp_path / "Plugins").mkdir()
    assert plan.same_folder(tmp_path / "Plugins", tmp_path / "Plugins")
    assert not plan.same_folder(plan.LONG_PATH + str(tmp_path / "Plugins"), tmp_path / "Plugins")
    assert not plan.same_folder(str(tmp_path / "Plugins"), str(tmp_path / "Plugins").swapcase())


def test_an_upgrade_names_rollback_but_no_uninstall(machine):
    """Windows has --rollback, but no --uninstall yet."""
    install(machine)
    machine.commit, machine.versions[OTHER] = OTHER, "0.2.0"
    (machine.repo / "pyproject.toml").write_text('[project]\nname = "kaiusap"\nversion = "0.2.0"\n')
    machine.output.clear()
    assert install(machine) == 0
    text = machine.text()
    assert "Upgraded to 0.2.0." in text and "--uninstall" not in text
    assert text.rstrip().endswith("If something's wrong: ./install.sh --rollback")


@pytest.mark.parametrize("how", ["a failure", "Ctrl-C"])
def test_a_stopped_install_names_the_uninstall_to_undo_it(machine, how):
    if how == "a failure":
        machine.fail[("codex", "plugin", "marketplace")] = 1
        code, finish = 1, "Fix the cause, then run ./install.sh to finish, or ./install.sh --uninstall to undo"
    else:
        def interrupt(argv):
            if argv[:3] == ["claude", "plugin", "install"]:
                machine.ctx.stop_requested = True  # what the SIGINT handler does while the command runs
        machine.on_call = interrupt
        code, finish = 130, "Run ./install.sh again to finish, or ./install.sh --uninstall to undo these"
    assert install(machine) == code
    text = machine.text()
    assert finish in text and "--rollback" not in text


def test_an_upgrade_builds_a_new_version_and_leaves_the_marketplaces(machine):
    install(machine)
    first = versions.current(machine.ctx)
    machine.commit, machine.versions[OTHER] = OTHER, "0.2.0"
    (machine.repo / "pyproject.toml").write_text('[project]\nname = "kaiusap"\nversion = "0.2.0"\n')
    machine.calls.clear()
    machine.output.clear()
    assert install(machine) == 0
    second = versions.current(machine.ctx)
    assert second != first and versions.mark(first) and machine.working()  # the old one is kept, for rollback
    assert [c for c in machine.commands() if c[0] in {"claude", "codex"}] == [["codex", "app-server", "daemon", "restart"]]
    record = {c["step"]: c["record"] for c in machine.record()["changes"] if c["run"] == machine.record()["run"]}
    assert record["current"] == {"name": second.name, "previous": first.name}
    assert machine.record()["previous"]["folder"] == first.name  # the folder a rollback makes current again
    assert Path(record["launcher"]["aside"]).read_bytes() == f"MZ launcher {COMMIT}".encode()
    assert "This upgrades it to 0.2.0" in machine.text()


STOPS = ["plugins", "current", "launcher", "claude-marketplace", "claude-plugin", "codex-marketplace", "codex-plugin"]


@pytest.mark.parametrize("failing", STOPS)
def test_a_stop_after_any_change_leaves_a_working_kaiusap_or_none_and_the_next_run_finishes(machine, monkeypatch, failing):
    """The change `failing` fails; everything before it was made. A plugin registered means the launcher and a current
    version are in place; the next ./install.sh makes the rest."""
    commands = {"claude-marketplace": ("claude", "plugin", "marketplace"), "claude-plugin": ("claude", "plugin", "install"),
                "codex-marketplace": ("codex", "plugin", "marketplace"), "codex-plugin": ("codex", "plugin", "add")}
    if failing in commands:
        machine.fail[commands[failing]] = 1
    else:
        broken = {"plugins": (plugin_folder, "place"), "launcher": (versions, "place_launcher"),
                  "current": (versions, "set_current")}[failing]

        def fails(*args, **kwargs):
            raise OSError("on purpose")
        monkeypatch.setattr(*broken, fails)
    assert install(machine) == 1
    made = [c["step"] for c in machine.record()["changes"]]
    assert made == ["version", *STOPS[:STOPS.index(failing)]] and f"Stopped at change {len(made) + 1}" in machine.text()
    # a kaiusap that starts, or none: never a launcher without a version, or a plugin without a launcher
    registered = any(step in made for step in ("claude-marketplace", "codex-marketplace"))
    assert machine.working() or (not machine.kaiusap_bin.exists() and not registered)
    monkeypatch.undo()
    install_fake_edits(monkeypatch)
    machine.fail.clear()
    machine.output.clear()
    assert install(machine) == 0 and machine.working()
    assert "Picking up from there" in machine.text()
    steps = [c["step"] for c in machine.record()["changes"]]
    assert set(steps) >= {"version", "plugins", "launcher", "current", "claude-plugin", "codex-plugin"}


def test_a_stop_after_the_build_leaves_nothing_pointing_at_it(machine, monkeypatch):
    def fails(*args):
        raise OSError("on purpose")
    monkeypatch.setattr(plugin_folder, "place", fails)
    install(machine)
    assert versions.finished(machine.ctx) and not machine.working() and not machine.plugins_root.exists()


def test_a_kaiusap_exe_no_record_lists_is_left_alone(machine):
    machine.kaiusap_bin.parent.mkdir(parents=True)
    machine.kaiusap_bin.write_bytes(b"someone else's")
    assert install(machine) == 1
    assert "no install record lists it, so I left it" in machine.text() and machine.kaiusap_bin.read_bytes() == b"someone else's"
    assert not machine.versions_root.exists()


def test_opencode_is_skipped_and_its_options_refused(tmp_path):
    machine = WindowsMachine(tmp_path, opencode="2.2.7")
    assert install(machine, "--plan", answers=()) == 0
    assert OPENCODE in machine.text()
    machine.output.clear()
    assert install(machine, "--opencode", "2", answers=()) == 1
    assert "isn't supported on Windows yet" in machine.text()


def test_codex_terminals_are_counted_from_windows_own_process_list(machine):
    machine.processes = ["codex resume abc"]  # as Windows' own list gives it: the name without .exe, then the arguments
    install(machine, "--plan", answers=())
    assert "Open now:" in machine.text() and "Codex terminal" in machine.text()
    assert not any(c[0] == "ps" for c in machine.calls)


def test_the_checkout_can_go_once_installed(machine):
    """Nothing installed names the checkout: the marketplaces, the plugins, the launcher and the version folder."""
    install(machine)
    repo = str(machine.repo)
    shutil.rmtree(machine.repo)
    assert machine.working()
    for folder in (machine.plugins_root, machine.versions_root):
        for path in folder.rglob("*"):
            if path.is_file():
                assert repo.encode() not in path.read_bytes(), path
    for path in (machine.claude_dir / "plugins" / "known_marketplaces.json", machine.codex_config):
        assert repo not in path.read_text()


def test_the_version_is_built_with_the_interpreter_install_sh_found(machine):
    install(machine)
    venv = next(c for c in machine.calls if c[:2] == ["uv", "venv"])
    assert venv[venv.index("--python") + 1] == r"C:\Python312\python.exe"


def test_the_interpreter_comes_from_install_sh_and_stays_out_of_what_the_installer_runs():
    from installer.context import Context
    ctx = Context(environ={"KAIUSAP_INSTALL_PYTHON": r"C:\Python312\python.exe", "PATH": ""}, windows=True)
    assert ctx.install_python == r"C:\Python312\python.exe" and "KAIUSAP_INSTALL_PYTHON" not in ctx.environ
    assert Context(environ={"PATH": ""}, windows=True).install_python  # without it, this Python's own


# ----- old versions ----------------------------------------------------------------------------------------------

def upgrade(machine, commit, version):
    machine.commit, machine.versions[commit] = commit, version
    (machine.repo / "pyproject.toml").write_text(f'[project]\nname = "kaiusap"\nversion = "{version}"\n')
    machine.output.clear()
    return install(machine)


def two_versions(machine):
    install(machine)
    first = versions.current(machine.ctx)
    assert upgrade(machine, OTHER, "0.2.0") == 0 and "old version" not in machine.text()  # both are kept
    return first, versions.current(machine.ctx)


def removal(machine):
    return [c["record"] for c in machine.record()["changes"] if c["step"] == "removal"][-1]


def in_place(machine):
    machine.output.clear()
    assert install(machine) == 0 and "Everything is in place. Nothing to change." in machine.text()


@contextmanager
def in_use(folder, monkeypatch):
    """`folder` as a running kaiusap holds it: on Windows a module in it really loaded, in this process (a copy of a
    DLL Python ships, under a name of its own); elsewhere, where processes have no Windows modules, a check that
    says so."""
    if system.WINDOWS:
        import ctypes
        dll = folder / "Lib" / "kaiusap-held.dll"
        dll.parent.mkdir(exist_ok=True)
        shutil.copyfile(next(Path(sys.base_prefix, "DLLs").glob("sqlite3.dll")), dll)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LoadLibraryW.restype = ctypes.c_void_p
        kernel32.FreeLibrary.argtypes = [ctypes.c_void_p]
        handle = kernel32.LoadLibraryW(str(dll))
        assert handle, ctypes.get_last_error()
        try:
            yield
        finally:
            kernel32.FreeLibrary(handle)
        return
    with monkeypatch.context() as patch:
        patch.setattr(versions.system, "processes_using",
                      lambda folders: {f: [(1, "kaiusap.exe")] if Path(f) == folder else [] for f in folders})
        yield


def folders(items):
    """Of a removal's removed or kept items, the version folders: named alone, where a file is a full path."""
    return [item for item in items if "\\" not in item and "/" not in item]


def files(folder):
    return sorted(p.relative_to(folder) for p in folder.rglob("*"))


@pytest.mark.flaky(reason="it deletes or moves a version folder on Windows, where another program, such as an "
                          "antivirus scan or the search indexer, can briefly hold a file in it")
def test_a_third_version_removes_the_oldest_and_keeps_current_and_previous(machine):
    first, second = two_versions(machine)
    assert upgrade(machine, THIRD, "0.3.0") == 0
    third, text = versions.current(machine.ctx), machine.text()
    # the first version, and the launchers the two upgrades set aside (one planned, one set aside in this run)
    assert "Remove 1 old version and 1 leftover of earlier installs (" in text
    where = sorted([versions.root(machine.ctx), machine.kaiusap_bin.parent])
    shown = [system.short(path, machine.ctx.home, machine.ctx.windows) for path in where]
    assert f"from {shown[0]} and {shown[1]}; one still in use is kept" in text
    assert "1 old version and 2 leftovers removed" in text
    assert set(versions.finished(machine.ctx)) == {second, third} and not first.exists()
    assert folders(removal(machine)["removed"]) == [first.name] and len(removal(machine)["removed"]) == 3
    assert removal(machine)["in_use"] == [] and removal(machine)["left"] == [] and removal(machine)["busy"] is False
    assert not list(machine.kaiusap_bin.parent.glob("kaiusap.exe.old-*"))
    assert not list(versions.root(machine.ctx).glob(versions.REMOVING + "*"))
    in_place(machine)


def test_a_folder_in_use_is_kept_with_its_line_and_removed_by_a_later_install(machine, monkeypatch):
    first, second = two_versions(machine)
    with in_use(first, monkeypatch):
        before = files(first)
        assert upgrade(machine, THIRD, "0.3.0") == 0
        assert f"kept {first.name}: {KEPT_FOR_INSTALL}" in machine.text()
        assert "old versions and leftovers: 2 removed, 1 kept" in machine.text()  # the launchers set aside went
        assert removal(machine)["in_use"] == [first.name]
        assert files(first) == before and versions.mark(first)  # whole: not renamed, nothing in it deleted
    machine.output.clear()
    assert install(machine) == 0 and "Remove 1 old version (" in machine.text() and not first.exists()
    assert "1 old version removed" in machine.text()
    in_place(machine)


@pytest.mark.parametrize("how", ["the processes' modules can't be read", "the rename is refused"])
def test_a_folder_that_cant_be_shown_unused_is_kept_whole(machine, monkeypatch, how):
    first, second = two_versions(machine)
    before = files(first)
    with monkeypatch.context() as patch:
        if how == "the rename is refused":
            real = os.rename

            def refuse(source, target, *args, **kwargs):
                if Path(source) == first:
                    raise PermissionError(13, "refused", str(source))
                return real(source, target, *args, **kwargs)
            patch.setattr(versions.os, "rename", refuse)
        else:
            def fails(folders):
                raise OSError(31, "the modules of process 4242 (kaiusap.exe) can't be read")
            patch.setattr(versions.system, "processes_using", fails)
        assert upgrade(machine, THIRD, "0.3.0") == 0
    assert f"kept {first.name}: a running kaiusap still uses it" in machine.text()
    assert folders(removal(machine)["in_use"]) == [first.name] and files(first) == before


def test_a_held_build_lock_means_nothing_is_removed(machine):
    install(machine)
    stopped = versions.root(machine.ctx) / "0.1.0+e26fa5c-20261113T000000Z-abcdef"  # a build stopped before its mark
    (stopped / "Scripts").mkdir(parents=True)
    machine.output.clear()
    with versions.held_lock(machine.ctx) as held:
        assert held and install(machine) == 0
    text = machine.text()
    assert "Remove 1 leftover of earlier installs (" in text and "another install is building a version now" in text
    assert "old versions and leftovers: left in place" in text
    assert stopped.exists() and removal(machine)["busy"] is True
    machine.output.clear()
    assert install(machine) == 0 and not stopped.exists() and "1 old version removed" in machine.text()
    in_place(machine)


@pytest.mark.flaky(reason="it deletes or moves a version folder on Windows, where another program, such as an "
                          "antivirus scan or the search indexer, can briefly hold a file in it")
def test_a_stopped_removal_leaves_a_remainder_the_next_run_takes(machine, monkeypatch):
    first, second = two_versions(machine)
    with monkeypatch.context() as patch:
        patch.setattr(versions.shutil, "rmtree", lambda path, ignore_errors=False: None)  # a delete that stops
        assert upgrade(machine, THIRD, "0.3.0") == 0
    assert removal(machine)["left"] == [first.name] and not first.exists()
    # gone as a version (its remainder is a leftover), with the two launchers set aside
    assert "1 old version and 2 leftovers removed" in machine.text()
    remainder, = versions.root(machine.ctx).glob(versions.REMOVING + "*")
    assert remainder.name.startswith(versions.REMOVING + first.name) and remainder not in versions.finished(machine.ctx)
    machine.output.clear()
    assert install(machine) == 0 and "Remove 1 leftover of earlier installs (" in machine.text()
    assert not remainder.exists()
    in_place(machine)


@pytest.mark.flaky(reason="it deletes or moves a version folder on Windows, where another program, such as an "
                          "antivirus scan or the search indexer, can briefly hold a file in it")
def test_the_folder_an_upgrade_replaced_before_it_was_recorded_is_kept(machine):
    """Records from before previous.folder name it only in their switch of current; that keeps it too."""
    first, second = two_versions(machine)
    path = machine.kaiusap_home / "install.json"
    record = json.loads(path.read_text())
    del record["previous"]["folder"]
    path.write_text(json.dumps(record))
    machine.output.clear()
    assert install(machine) == 0  # it removes only the launcher the upgrade set aside
    assert set(versions.finished(machine.ctx)) == {first, second} and folders(removal(machine)["removed"]) == []
    in_place(machine)


def test_a_removal_never_takes_the_folder_current_names(machine):
    first, second = two_versions(machine)
    done = versions.remove(machine.ctx, keep=set(), listed={first.name, second.name})
    assert folders(done["removed"]) == [first.name] and versions.current(machine.ctx) == second
    assert versions.mark(second)


@pytest.mark.skipif(not system.WINDOWS, reason="Windows' module snapshots")
@pytest.mark.parametrize("refusal,program,named", [
    ("access denied", "inside", True),  # a kaiusap the same user started as administrator
    ("access denied", "elsewhere", False),
    ("access denied", None, False),  # another user's: not even its program can be read
    ("no access", "inside", True),
    ("no access", "elsewhere", False),  # LsaIso.exe, to an elevated caller
    ("gone", None, False),
    ("a module list that keeps changing", None, "error"),
    ("another refusal", None, "error"),
], ids=lambda value: value if isinstance(value, str) else None)
def test_a_process_whose_modules_cant_be_read(tmp_path, monkeypatch, refusal, program, named):
    import ctypes
    folder = tmp_path / "0.1.0+e26fa5c-20261113T000000Z-abcdef"
    folder.mkdir()
    codes = {"access denied": 5, "no access": 998, "gone": 87, "a module list that keeps changing": 24,
             "another refusal": 31}
    tries = []

    def snapshot(flags, pid):
        tries.append(pid)
        return system._INVALID_HANDLE
    monkeypatch.setattr(system, "processes", lambda: {4242: (1, "kaiusap.exe")})
    monkeypatch.setattr(system._kernel32, "CreateToolhelp32Snapshot", snapshot)
    monkeypatch.setattr(system.ctypes, "get_last_error", lambda: codes[refusal])
    paths = {"inside": str(folder / "Scripts" / "kaiusap.exe"), "elsewhere": r"C:\Windows\System32\cmd.exe", None: None}
    monkeypatch.setattr(system, "program_path", lambda pid: paths[program])
    if named == "error":
        with pytest.raises(OSError):
            system.processes_using([folder])
        assert len(tries) == (system._SNAPSHOT_TRIES if refusal.startswith("a module list") else 1)
    else:
        assert system.processes_using([folder]) == {folder: [(4242, "kaiusap.exe")] if named else []}


@pytest.mark.skipif(not system.WINDOWS, reason="Windows' module snapshots")
@pytest.mark.parametrize("program", ["elsewhere", "inside"])
def test_a_process_that_refuses_with_no_access_is_known_by_its_program(machine, monkeypatch, program):
    """ERROR_NOACCESS, as LsaIso.exe gives an elevated caller: the old folder goes unless its program is inside."""
    first, second = two_versions(machine)
    before = files(first)
    pending, real_error = [], system.ctypes.get_last_error

    def refused(flags, pid):  # the only process listed below, refusing as LsaIso.exe does
        pending.append(998)
        return system._INVALID_HANDLE
    with monkeypatch.context() as patch:
        patch.setattr(system, "processes", lambda: {4242: (1, "held.exe")})
        patch.setattr(system._kernel32, "CreateToolhelp32Snapshot", refused)
        patch.setattr(system.ctypes, "get_last_error", lambda: pending.pop() if pending else real_error())
        path = first / "Scripts" / "kaiusap.exe" if program == "inside" else Path(r"C:\Windows\System32\LsaIso.exe")
        patch.setattr(system, "program_path", lambda pid: str(path))
        assert upgrade(machine, THIRD, "0.3.0") == 0
    if program == "inside":
        assert folders(removal(machine)["in_use"]) == [first.name] and files(first) == before
    else:
        assert folders(removal(machine)["removed"]) == [first.name] and not first.exists()


def test_the_removal_says_what_it_did():
    from installer import plan

    def said(removed=(), in_use=(), left=(), busy=False):
        return plan.removal_done({"removed": list(removed), "in_use": list(in_use), "left": list(left), "busy": busy})
    launcher = r"C:\Users\x\.local\bin\kaiusap.exe.old-261203084524-464214"
    assert said(removed=["a", "b"], left=["c"]) == "3 old versions removed"  # a stopped delete counts as removed
    assert said(removed=["a"]) == "1 old version removed"
    assert said(removed=["a", launcher]) == "1 old version and 1 leftover removed"  # anything but a version folder
    assert said(removed=[launcher]) == "1 leftover removed"
    assert said(removed=["a", "b", launcher, launcher + "x"]) == "2 old versions and 2 leftovers removed"
    assert said(removed=["a"], in_use=["b", "c"]) == "old versions and leftovers: 1 removed, 2 kept"
    assert said(busy=True) == "old versions and leftovers: left in place"


# ----- launchers set aside, and the temporary files of a stopped install ------------------------------------------

def asides(machine):
    return sorted(machine.kaiusap_bin.parent.glob(machine.kaiusap_bin.name + ".old-*"))


def test_set_aside_launchers_go_whether_recorded_or_found_by_name_and_nothing_else_does(machine):
    first, second = two_versions(machine)
    recorded, = asides(machine)
    unrecorded = machine.kaiusap_bin.with_name(machine.kaiusap_bin.name + ".old-from-a-run-without-a-record")
    unrecorded.write_bytes(b"MZ old")
    others = [machine.kaiusap_bin.with_name(name) for name in ("kaiusap.exe.bak", "other.exe", "kaiusap.exe.old")]
    for other in others:
        other.write_bytes(b"not the installer's")
    working = machine.kaiusap_bin.read_bytes()
    machine.output.clear()
    assert install(machine) == 0
    text = machine.text()
    assert "Remove 2 leftovers of earlier installs (under 1 MB)" in text
    assert "2 leftovers removed" in text
    beside = system.short(machine.kaiusap_bin.parent, machine.ctx.home, machine.ctx.windows)
    assert f"from {beside}; one still in use is kept" in text  # only there
    assert asides(machine) == [] and all(other.exists() for other in others)
    assert sorted(removal(machine)["removed"]) == sorted([str(recorded), str(unrecorded)])
    assert machine.kaiusap_bin.read_bytes() == working and set(versions.finished(machine.ctx)) == {first, second}


@contextmanager
def running_from(path, monkeypatch):
    """A program running from `path`: on Windows a copy of ping.exe really run from there; elsewhere, where no
    snapshot names programs, a check that says so."""
    if system.WINDOWS:
        shutil.copyfile(Path(os.environ["SystemRoot"], "System32", "ping.exe"), path)
        process = START([str(path), "-n", "60", "127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            yield
        finally:
            process.kill()
            process.wait()
        return
    path.write_bytes(b"MZ running")
    with monkeypatch.context() as patch:
        patch.setattr(versions.system, "processes_using",
                      lambda items: {item: [(1, "kaiusap.exe")] if Path(item) == path else [] for item in items})
        yield


def test_a_running_set_aside_launcher_is_kept_and_a_later_install_removes_it(machine, monkeypatch):
    two_versions(machine)
    running = machine.kaiusap_bin.with_name(machine.kaiusap_bin.name + ".old-261203084524-464214")
    with running_from(running, monkeypatch):
        machine.output.clear()
        assert install(machine) == 0
        kept = system.short(running, machine.ctx.home, machine.ctx.windows)
        assert f"kept {kept}: {KEPT_FOR_INSTALL}" in machine.text()
        assert str(running) in removal(machine)["in_use"] and running.exists()
        assert "old versions and leftovers: 1 removed, 1 kept" in machine.text()
    machine.output.clear()
    assert install(machine) == 0 and not running.exists()
    in_place(machine)


@pytest.mark.parametrize("how", ["the check can't tell", "the delete is refused"])
def test_a_set_aside_launcher_that_cant_be_shown_unused_is_kept(machine, monkeypatch, how):
    two_versions(machine)
    aside, = asides(machine)
    with monkeypatch.context() as patch:
        if how == "the check can't tell":
            def fails(items):
                raise OSError(31, "the modules of process 4242 (kaiusap.exe) can't be read")
            patch.setattr(versions.system, "processes_using", fails)
        else:
            real = os.unlink

            def refuse(path, *args, **kwargs):
                if Path(path) == aside:
                    raise PermissionError(5, "refused", str(path))
                return real(path, *args, **kwargs)
            patch.setattr(os, "unlink", refuse)
        machine.output.clear()
        assert install(machine) == 0
    assert removal(machine)["in_use"] == [str(aside)] and aside.exists()


def test_temporary_files_go_once_their_install_has_ended(machine):
    from installer import plugin_folder
    install(machine)
    dead = 999999
    assert not versions.running(dead) and versions.running(os.getpid())
    places = [(machine.kaiusap_bin.parent, ".kaiusap.exe.new-{pid}"),
              (machine.kaiusap_bin.parent, ".tmp-{pid}-a1b2c3-.kaiusap.exe.new-{pid}"),  # system.write_file's
              (versions.root(machine.ctx), ".tmp-{pid}-d4e5f6-current"),
              (versions.root(machine.ctx), ".current.{pid}-a1b2c3")]  # as an earlier version named it
    gone = [folder / name.format(pid=dead) for folder, name in places]
    live = [folder / name.format(pid=os.getpid()) for folder, name in places]  # this process: an install running now
    for path in gone + live:
        path.write_bytes(b"half written")
    beside = plugin_folder.root(machine.ctx).parent  # the plugins folder, made whole there the first time
    gone_folder, live_folder = beside / f".incomplete-{dead}-1764763200000", beside / f".incomplete-{os.getpid()}-1"
    for folder in gone_folder, live_folder:
        (folder / "plugins").mkdir(parents=True)
        (folder / "plugins" / "plugin.json").write_bytes(b"{}")
    machine.output.clear()
    assert install(machine) == 0
    text = machine.text()
    assert "Remove 5 leftovers of earlier installs (under 1 MB)" in text
    folders = sorted([machine.kaiusap_bin.parent, versions.root(machine.ctx), beside])
    where = " and ".join(system.short(p, machine.ctx.home, machine.ctx.windows) for p in folders)
    assert f"from {where}; one still in use is kept" in text
    assert not any(path.exists() for path in gone + [gone_folder]) and all(path.exists() for path in live + [live_folder])
    for path in live:
        path.unlink()
    shutil.rmtree(live_folder)
    in_place(machine)


def test_a_held_build_lock_stops_the_launcher_with_nothing_changed(machine):
    from installer.context import StepFailed
    first, second = two_versions(machine)
    before = sorted(machine.kaiusap_bin.parent.iterdir())
    working = machine.kaiusap_bin.read_bytes()
    with versions.held_lock(machine.ctx) as held:
        assert held
        with pytest.raises(StepFailed, match="another install is building a version now"):
            versions.place_launcher(machine.ctx, first)
    assert sorted(machine.kaiusap_bin.parent.iterdir()) == before and machine.kaiusap_bin.read_bytes() == working


@pytest.mark.skipif(not system.WINDOWS, reason="Windows' module snapshots")
def test_a_program_running_from_a_file_is_named_for_that_file(tmp_path, monkeypatch):
    program, other = tmp_path / "kaiusap.exe.old-running", tmp_path / "kaiusap.exe.old-other"
    other.write_bytes(b"MZ")
    with running_from(program, monkeypatch):
        found = system.processes_using([program, other, tmp_path])
    assert [name for _, name in found[program]] == [program.name] and found[other] == []
    assert found[tmp_path] == found[program]  # the folder it is in names it too, as before


def test_a_held_build_lock_stops_set_current_with_nothing_changed(machine):
    from installer.context import StepFailed
    first, second = two_versions(machine)
    with versions.held_lock(machine.ctx) as held:
        assert held
        with pytest.raises(StepFailed, match="another install is building a version now"):
            versions.set_current(machine.ctx, first)
    assert versions.current(machine.ctx) == second
    assert not list(versions.root(machine.ctx).glob(".current.*"))


def test_a_locking_change_inside_another_fails_rather_than_waiting_or_passing(machine):
    """The lock isn't re-entrant: a change that takes it, run while it is held in this same process (as a rollback
    calling place() and set_current() inside one held lock would), fails with the busy text."""
    from installer import plugin_folder
    from installer.context import StepFailed
    first, second = two_versions(machine)
    started = time.monotonic()
    with versions.held_lock(machine.ctx) as held:
        assert held
        for change in (lambda: versions.set_current(machine.ctx, first),
                       lambda: plugin_folder.place(machine.ctx, first / "plugins", plugin_folder.root(machine.ctx)),
                       lambda: versions.place_launcher(machine.ctx, first)):
            with pytest.raises(StepFailed, match="another install is building a version now"):
                change()
    assert time.monotonic() - started < 10 and versions.current(machine.ctx) == second


@pytest.mark.parametrize("change", ["plugins", "current"])
def test_a_held_lock_stops_the_install_at_that_change_and_the_next_run_finishes(machine, change):
    from installer import plugin_folder
    first, second = two_versions(machine)
    machine.output.clear()
    assert install(machine) == 0  # the launcher the upgrade set aside goes first, so only `change` is left below
    if change == "plugins":
        name = sorted(plugin_folder.files(plugin_folder.root(machine.ctx)))[0]
        (plugin_folder.root(machine.ctx) / name).write_bytes(b"changed")
        before = plugin_folder.files(plugin_folder.root(machine.ctx))
    else:
        versions.set_current(machine.ctx, first)
    machine.output.clear()
    with versions.held_lock(machine.ctx) as held:
        assert held and install(machine) == 1
    text = machine.text()
    assert "Stopped at change 1 of" in text and "another install is building a version now" in text
    if change == "plugins":
        assert plugin_folder.files(plugin_folder.root(machine.ctx)) == before
    else:
        assert versions.current(machine.ctx) == first
    machine.output.clear()
    assert install(machine) == 0 and versions.current(machine.ctx) == second
    in_place(machine)


def test_a_folder_without_its_mark_isnt_made_current(machine):
    from installer.context import StepFailed
    first, second = two_versions(machine)
    (first / versions.MARK).unlink()  # as a removal leaves a folder it has started on
    with pytest.raises(StepFailed, match="isn't a finished version"):
        versions.set_current(machine.ctx, first)
    assert versions.current(machine.ctx) == second


def test_a_folder_removed_while_set_current_waits_for_the_lock_isnt_made_current(machine, monkeypatch):
    """Another install's removal takes the folder just before set_current gets the lock: the folder is checked once
    the lock is held, so `current` never names a folder that is gone."""
    from contextlib import contextmanager
    from installer.context import StepFailed
    first, second = two_versions(machine)
    lock = versions.held_lock

    @contextmanager
    def removed_first(ctx):
        shutil.rmtree(first)
        with lock(ctx) as held:
            yield held
    monkeypatch.setattr(versions, "held_lock", removed_first)
    with pytest.raises(StepFailed, match="isn't a finished version"):
        versions.set_current(machine.ctx, first)
    assert versions.current(machine.ctx) == second


def test_a_removal_never_takes_the_folder_another_install_just_made_current(machine):
    first, second = two_versions(machine)
    versions.set_current(machine.ctx, first)  # as another install's rollback would, after this one listed it
    done = versions.remove(machine.ctx, keep=set(), listed={first.name, second.name})
    assert first.name not in done["removed"] + done["left"] and versions.mark(first)
    assert folders(done["removed"]) == [second.name] and versions.current(machine.ctx) == first


def test_the_next_install_puts_back_a_launcher_a_stop_left_set_aside(machine):
    """An install ended between the launcher's two renames leaves kaiusap.exe set aside, its replacement still under
    its temporary name, and no kaiusap.exe at all."""
    install(machine)
    data = machine.kaiusap_bin.read_bytes()
    aside = machine.kaiusap_bin.with_name("kaiusap.exe.old-261203140151-f3823e")
    new = machine.kaiusap_bin.with_name(".kaiusap.exe.new-999999")
    os.rename(machine.kaiusap_bin, aside)
    new.write_bytes(data)
    assert not versions.running(999999)
    machine.output.clear()
    assert install(machine, "--plan", answers=()) == 0
    text = machine.text()
    assert "Put the kaiusap launcher at ~" in text and "Remove 2 leftovers of earlier installs" in text
    assert not machine.kaiusap_bin.exists() and aside.exists() and new.exists()  # --plan changes nothing
    machine.output.clear()
    assert install(machine) == 0
    assert machine.kaiusap_bin.read_bytes() == data and not aside.exists() and not new.exists()
    assert not list(machine.kaiusap_bin.parent.glob("*kaiusap.exe.*"))
    in_place(machine)


@pytest.mark.flaky(reason="it deletes or moves a version folder on Windows, where another program, such as an "
                          "antivirus scan or the search indexer, can briefly hold a file in it")
def test_a_removal_keeps_a_folder_another_install_makes_current_while_it_waits_for_the_lock(machine, monkeypatch):
    """Another install makes the older version current just before this removal gets the build lock: the removal reads
    `current` only once the lock is held, so it keeps that folder."""
    from contextlib import contextmanager
    first, second = two_versions(machine)
    lock, other = versions.held_lock, []

    @contextmanager
    def another_install_first(ctx):
        if not other:
            other.append(True)
            monkeypatch.setattr(versions, "held_lock", lock)  # the other install's own set_current takes the real lock
            versions.set_current(ctx, first)
        with lock(ctx) as held:
            yield held
    monkeypatch.setattr(versions, "held_lock", another_install_first)
    done = versions.remove(machine.ctx, keep=set(), listed={first.name, second.name})
    assert other and first.name not in done["removed"] + done["left"] and versions.mark(first)
    assert folders(done["removed"]) == [second.name] and versions.current(machine.ctx) == first


@pytest.mark.skipif(not system.WINDOWS, reason="only Windows refuses to move a folder holding an open file")
def test_a_store_restore_refused_by_an_open_file_changes_nothing_and_keeps_todays_tokens_once_free(machine):
    from installer import flow
    from installer.context import StepFailed
    install(machine)
    home = machine.kaiusap_home
    (home / "messages").mkdir(exist_ok=True)
    (home / "messages" / "a.json").write_text("{}")
    token = home / "sessions" / "claude" / "inbox-tokens"
    token.parent.mkdir(parents=True, exist_ok=True)
    system.write_file(token, b"today", private=True)
    backup = machine.home / ".kaiusap.backup-1"
    (backup / "messages").mkdir(parents=True)
    step = flow.restore_step(machine.ctx, backup)
    with open(home / "messages" / "a.json", "rb"):
        with pytest.raises(system.InUse) as refused:  # the change stops with the held text (run_steps)
            step.action(machine.ctx)
    assert refused.value.path == str(home)
    assert (home / "messages" / "a.json").exists() and token.read_bytes() == b"today"
    assert not list(machine.home.glob(".kaiusap.rolled-back-*"))
    step.action(machine.ctx)  # once nothing holds it
    assert token.read_bytes() == b"today" and not (home / "messages" / "a.json").exists()
    assert not list(machine.home.glob(".kaiusap.rolled-back-*/sessions/claude/inbox-tokens*"))


# ----- rollback -------------------------------------------------------------------------------------------------------

def back_on_the_first_commit(machine):
    machine.commit = COMMIT
    (machine.repo / "pyproject.toml").write_text('[project]\nname = "kaiusap"\nversion = "0.1.0"\n')


def test_after_a_rollback_the_next_upgrade_names_the_installed_build_with_its_own_commit_time(machine):
    """Upgrade, roll back, upgrade again: the last names the build the rollback put back with that build's commit
    time, not the time of the build it rolled back from."""
    from kaiusap.build import committed
    first_date, other_date = "2026-12-06T23:32:00-05:00", "2026-12-07T14:48:00-05:00"
    machine.commit_dates.update({COMMIT: first_date, OTHER: other_date})
    two_versions(machine)
    machine.output.clear()
    assert install(machine, "--rollback") == 0
    assert machine.record()["commit_date"] == first_date
    assert upgrade(machine, OTHER, "0.2.0") == 0
    assert (f"kaiusap 0.1.0 ({COMMIT[:7]}, committed {committed(first_date)}) is installed. This upgrades it to"
            in machine.text())


def test_a_rollback_makes_the_replaced_version_current_again_and_the_next_install_removes_the_other(machine):
    first, second = two_versions(machine)
    root = machine.plugins_root
    name = sorted(plugin_folder.files(root))[0]
    (root / name).write_bytes(b"changed since")  # so the plugins folder differs from the version rolled back to
    machine.output.clear()
    machine.calls.clear()
    assert install(machine, "--rollback") == 0
    text = machine.text()
    assert "Rolling back to 0.1.0 (e26fa5c)" in text and "Rolled back to 0.1.0" in text
    parts = ("Put kaiusap's plugins in ~", "Make kaiusap 0.1.0 (e26fa5c) the version that starts",
             "Put the kaiusap launcher at ~")  # the install's own steps, as it puts a built version in place
    assert all(part in text for part in parts) and "Reinstall" not in text
    order = [text.index(part) for part in parts]
    assert order == sorted(order)  # as an install puts them in place: current only once its plugins are there
    assert [c for c in machine.commands() if c[0] in {"uv", "git"}] == []  # nothing built, no worktree
    assert versions.current(machine.ctx) == first
    assert machine.kaiusap_bin.read_bytes() == f"MZ launcher {COMMIT}".encode()
    assert plugin_folder.files(root) == plugin_folder.files(first / "plugins")
    rec = machine.record()
    assert rec["version"] == "0.1.0" and rec["previous"] is None and "rollback" not in rec
    rolled = [c for c in rec["changes"] if c["step"] == "version" and Path(c["record"]["folder"]).name == second.name]
    assert len(rolled) == 1 and rolled[0]["undone_at"]
    machine.output.clear()
    assert install(machine, "--rollback") == 1 and "There's nothing to roll back to" in machine.text()
    back_on_the_first_commit(machine)
    machine.output.clear()
    assert install(machine) == 0
    assert "Remove 1 old version" in machine.text() and not second.exists() and versions.current(machine.ctx) == first
    in_place(machine)


def test_a_rollback_whose_version_folder_is_gone_changes_nothing(machine):
    first, second = two_versions(machine)
    (first / versions.MARK).unlink()  # as a stopped removal leaves it
    machine.output.clear()
    assert install(machine, "--rollback") == 1
    gone = f"The version folder it replaced is gone ({system.short(first, machine.ctx.home, machine.ctx.windows)}); "
    gone += "nothing was changed."
    assert gone in machine.text() and versions.current(machine.ctx) == second
    assert machine.kaiusap_bin.read_bytes() == f"MZ launcher {OTHER}".encode()
    assert machine.record()["previous"]["folder"] == first.name


def test_a_held_build_lock_stops_a_rollback_with_nothing_changed_and_the_next_run_finishes(machine):
    first, second = two_versions(machine)
    machine.output.clear()
    with versions.held_lock(machine.ctx) as held:
        assert held and install(machine, "--rollback") == 1
    # the text names the command this run was started with
    assert "another install is building a version now; run ./install.sh --rollback again once it has finished" in \
        machine.text()
    assert versions.current(machine.ctx) == second and machine.record()["version"] == "0.2.0"
    machine.output.clear()
    assert install(machine, "--rollback") == 0 and versions.current(machine.ctx) == first


def test_a_codex_marketplace_move_that_changes_codexs_copy_notes_it_and_reminds(machine, tmp_path):
    """Codex's marketplace named another folder and its copy of the plugin differed: the move carries the plan's
    note, and the closing reminds, though setup finds an approval recorded."""
    install(machine)
    other = tmp_path / "other-plugins"
    other.mkdir()
    machine.codex_toml(lambda data: data["marketplaces"]["kaiusap"].update(source=str(other)))
    for copy in (machine.home / ".codex" / "plugins" / "cache" / "kaiusap" / "kaiusap").iterdir():
        (copy / "added.txt").write_text("a file Codex hashes\n")
    machine.setup_items = [{"item": "Codex plugin", "done": True}, {"item": "Codex hook approval", "done": True}]
    machine.output.clear()
    assert install(machine) == 0
    assert "Point Codex's kaiusap marketplace at kaiusap's plugins folder" in machine.text()
    assert "Codex will ask you to approve kaiusap's hooks again" in machine.text() and REMIND in machine.text()


@pytest.mark.skipif(not system.WINDOWS, reason="the long-path prefix is Windows' own")
def test_a_codex_marketplace_in_the_long_path_form_is_shown_from_the_home_folder(machine):
    install(machine)
    other = machine.home / "Projects" / "kaiusap"
    other.mkdir(parents=True)
    machine.codex_toml(lambda data: data["marketplaces"]["kaiusap"].update(source=plan.LONG_PATH + str(other)))
    machine.output.clear()
    assert install(machine, "--plan") == 0
    assert "it reads kaiusap's plugin from ~\\Projects\\kaiusap now" in machine.text()


def test_a_rollback_refreshes_codexs_copy_only_when_it_differs(machine):
    first, second = two_versions(machine)
    cache = machine.home / ".codex" / "plugins" / "cache" / "kaiusap" / "kaiusap"
    assert [plugin_folder.files(v) for v in cache.iterdir()] == [plugin_folder.files(first / "plugins/plugins/codex")]
    machine.output.clear()
    machine.calls.clear()
    assert install(machine, "--rollback") == 0
    assert ["codex", "plugin", "add", "kaiusap@kaiusap"] not in machine.commands()  # the same files: no refresh
    assert REMIND not in machine.text()  # nothing refreshed: nothing to approve again
    first, second = two_versions_again(machine)
    for copy in cache.iterdir():  # Codex's copy differs from the version rolled back to
        (copy / "hooks.json").write_text("{}")
    machine.output.clear()
    machine.calls.clear()
    assert install(machine, "--rollback") == 0
    assert "Refresh the Codex plugin to 0.1.0" in machine.text() and "approve kaiusap's hooks again" in machine.text()
    assert REMIND in machine.text()  # refreshed: the closing reminds
    assert machine.commands()[-2:] == [["codex", "plugin", "add", "kaiusap@kaiusap"],
                                       ["codex", "app-server", "daemon", "restart"]]


def two_versions_again(machine):
    """After a rollback to the first commit: the upgrade to the second again."""
    first = versions.current(machine.ctx)
    assert upgrade(machine, OTHER, "0.2.0") == 0
    return first, versions.current(machine.ctx)


# ----- a file another program holds open ------------------------------------------------------------------------------

@pytest.mark.skipif(not system.WINDOWS, reason="only Windows refuses a replace while a file is held open")
def test_a_record_refused_by_a_held_file_stops_the_change_and_the_next_run_finishes(machine):
    install(machine)
    record = machine.kaiusap_home / "install.json"
    with open(record, "rb"):
        assert upgrade(machine, OTHER, "0.2.0") == 1
        held = (f"another program holds {system.short(record, machine.ctx.home, machine.ctx.windows)} open: close the "
                "program that holds it, then run "
                "./install.sh again")
        assert held in machine.text() and "Stopped at change 1 of" in machine.text()
    machine.output.clear()
    assert install(machine) == 0 and machine.record()["version"] == "0.2.0"
    install(machine)  # takes the launcher the upgrade set aside, as after any upgrade
    in_place(machine)


# ----- uninstall ------------------------------------------------------------------------------------------------------

def uninstall(machine, *answers):
    machine.output.clear()
    machine.calls.clear()
    return install(machine, "--uninstall", answers=answers or ("y", "n"))


def test_an_uninstall_removes_kaiusaps_files_and_its_plugins_and_keeps_the_bin_folder(machine):
    first, second = two_versions(machine)
    unlisted = versions.root(machine.ctx) / "0.0.9+bbbbbbb-20261101T000000Z-abcdef"  # finished, in no record
    shutil.copytree(second, unlisted)
    share = versions.root(machine.ctx).parent
    assert uninstall(machine) == 0
    text = machine.text()
    assert "Remove kaiusap's version folders, plugins folder, launcher and leftovers (" in text
    assert text.index("Restart the Codex daemon") < text.index("Remove kaiusap's version folders")
    assert "stops kaiusap's server; open Codex terminals reconnect within a couple of minutes" in text  # its effects
    assert "kaiusap's version folders, plugins folder, launcher and leftovers removed" in text
    assert "Uninstalled" in text
    assert [c[:3] for c in machine.commands() if c[0] in {"claude", "codex"}] == [
        ["claude", "plugin", "uninstall"], ["claude", "plugin", "marketplace"], ["codex", "plugin", "remove"],
        ["codex", "plugin", "marketplace"], ["codex", "app-server", "daemon"]]
    assert not machine.kaiusap_bin.exists() and machine.kaiusap_bin.parent.is_dir()
    assert not share.exists() and not unlisted.exists()  # every version folder went, and with them versions/
    assert "Delete it? [y/N]" in text and machine.kaiusap_home.is_dir()
    assert not (machine.kaiusap_home / "install.json").exists()
    assert list(machine.kaiusap_home.glob("install.uninstalled-*.json"))
    assert install(machine, "--plan", answers=()) == 0  # a fresh install now


def test_what_a_running_kaiusap_keeps_is_named_and_the_next_uninstall_removes_it_then_asks(machine, monkeypatch):
    first, second = two_versions(machine)
    with in_use(second, monkeypatch):
        assert uninstall(machine) == 0
        text = machine.text()
        assert f"kept {second.name}: {KEPT_FOR_UNINSTALL}" in text
        assert "kaiusap removed, all but 1 item still in use" in text
        home = system.short(machine.kaiusap_home, machine.ctx.home, machine.ctx.windows)
        assert (f"Kept {home}/ for now: once nothing uses what was kept above, run ./install.sh --uninstall again; "
                f"it removes that, then asks about {home}/") in text
        assert "Delete it? [y/N]" not in text and (machine.kaiusap_home / "install.json").exists()
        assert second.exists() and not first.exists() and not machine.kaiusap_bin.exists()
    assert uninstall(machine) == 0
    text = machine.text()
    assert "Remove kaiusap's version folder (" in text and not second.exists()
    assert "Delete it? [y/N]" in text and not versions.root(machine.ctx).parent.exists()
    assert list(machine.kaiusap_home.glob("install.uninstalled-*.json"))


def test_an_uninstall_removes_a_codex_plugin_its_record_doesnt_list(machine, tmp_path):
    """Codex had kaiusap's plugin from another folder, so the install moved the marketplace and recorded only that:
    the uninstall removes the plugin all the same, before the marketplace, and --plan shows it."""
    other = tmp_path / "other-plugins"
    other.mkdir()
    machine.install_codex_plugin(marketplace=other)
    assert install(machine) == 0
    assert "codex-plugin" not in {change["step"] for change in machine.record()["changes"]}
    machine.output.clear()
    assert install(machine, "--uninstall", "--plan", answers=()) == 0
    assert "Remove the Codex plugin and its marketplace" in machine.text()
    assert uninstall(machine) == 0
    assert [argv for argv in machine.commands() if argv[:2] == ["codex", "plugin"]] == [
        ["codex", "plugin", "remove", "kaiusap@kaiusap"], ["codex", "plugin", "marketplace", "remove", "kaiusap"]]
    assert not machine.codex_has_plugin()


def test_the_uninstall_run_again_for_what_was_kept_removes_codexs_plugin_too(machine, monkeypatch):
    """Codex has kaiusap's plugin again when the uninstall runs again for what a running kaiusap kept: it goes too."""
    first, second = two_versions(machine)
    with in_use(second, monkeypatch):
        assert uninstall(machine) == 0
    machine.install_codex_plugin(marketplace=machine.plugins_root)
    assert uninstall(machine) == 0
    assert "Remove the Codex plugin" in machine.text() and not second.exists()
    assert ["codex", "plugin", "remove", "kaiusap@kaiusap"] in machine.commands()
    assert not machine.codex_has_plugin()


def test_an_uninstall_stops_when_a_codex_session_keeps_its_plugin_in_use(machine):
    """Windows won't delete the plugin's copy while kaiusap's server, started for an open Codex session or by Codex's
    daemon, runs in it: the uninstall stops at that change, keeps the marketplace and says to close Codex and restart
    its daemon; the run again removes both."""
    assert install(machine) == 0 and machine.codex_has_plugin()
    machine.fail[("codex", "plugin", "remove", "kaiusap@kaiusap")] = 1
    assert uninstall(machine) == 1
    assert ("A Codex session that is still open, or Codex's background server, keeps it in use: close Codex (every "
            "window and session), run codex app-server daemon restart, then run" in machine.text())
    assert ["codex", "plugin", "marketplace", "remove", "kaiusap"] not in machine.commands()
    assert machine.codex_has_plugin()
    machine.fail.clear()
    assert uninstall(machine) == 0
    assert ["codex", "plugin", "marketplace", "remove", "kaiusap"] in machine.commands()
    assert not machine.codex_has_plugin()


def test_a_running_launcher_is_kept_and_named(machine, monkeypatch):
    install(machine)
    with running_from(machine.kaiusap_bin, monkeypatch):
        assert uninstall(machine) == 0
        kept = system.short(machine.kaiusap_bin, machine.ctx.home, machine.ctx.windows)
        assert f"kept {kept}: {KEPT_FOR_UNINSTALL}" in machine.text()
        assert machine.kaiusap_bin.exists() and (machine.kaiusap_home / "install.json").exists()
    assert uninstall(machine) == 0 and not machine.kaiusap_bin.exists()
    assert "Remove kaiusap's launcher (under 1 MB)" in machine.text()  # all that was left: the title names it alone
    assert "kaiusap's launcher removed" in machine.text()


def test_a_held_build_lock_leaves_kaiusaps_files_and_names_the_uninstall_to_run_again(machine):
    install(machine)
    with versions.held_lock(machine.ctx) as held:
        assert held and uninstall(machine) == 0
    text = machine.text()
    assert "another install is building a version now; run ./install.sh --uninstall again once it has finished" in text
    assert "kaiusap's version folder, plugins folder and launcher: left in place" in text
    assert "Delete it? [y/N]" not in text
    assert machine.kaiusap_bin.exists() and versions.current(machine.ctx) is not None


def test_a_plugins_folder_the_installer_didnt_make_is_left(machine):
    install(machine)
    (machine.plugins_root / plugin_folder.MADE).unlink()
    assert uninstall(machine) == 0
    text = machine.text()
    shown = system.short(machine.plugins_root, machine.ctx.home, machine.ctx.windows)
    assert f"{shown} isn't the installer's, so it is left" in text
    assert machine.plugins_root.is_dir() and not machine.kaiusap_bin.exists()


def test_the_lock_file_goes_last_while_the_lock_is_still_held(machine, monkeypatch):
    install(machine)
    order, held_lock, delete = [], versions.held_lock, versions.system.delete

    @contextmanager
    def watched(ctx):
        with held_lock(ctx) as held:
            yield held
        order.append("released")

    def deleting(path, *args, **kwargs):
        order.append(Path(path).name)
        return delete(path, *args, **kwargs)
    monkeypatch.setattr(versions, "held_lock", watched)
    monkeypatch.setattr(versions.system, "delete", deleting)
    versions.remove(machine.ctx, set(), set(), everything=True)
    assert order[-2:] == [versions.LOCK, "released"] and order[0] == machine.kaiusap_bin.name
    assert not versions.root(machine.ctx).parent.exists()


@pytest.mark.skipif(not system.WINDOWS, reason="only Windows refuses a delete while a file is held open")
def test_an_inbox_token_a_session_holds_is_named_and_the_next_uninstall_deletes_it(machine):
    install(machine)
    token = machine.kaiusap_home / "sessions" / "claude" / "inbox-tokens"
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_bytes(b"today")
    with open(token, "rb"):  # held without delete sharing
        assert uninstall(machine) == 0
        home = system.short(machine.kaiusap_home, machine.ctx.home, machine.ctx.windows)
        assert (f"Kept {home}/; its inbox tokens aren't deleted yet: another program holds "
                f"{system.short(token, machine.ctx.home, machine.ctx.windows)} open") in machine.text()
    assert uninstall(machine, "y", "n") == 0 and not token.exists()


def test_with_no_record_the_by_hand_lines_name_windows_files(machine):
    install(machine)
    (machine.kaiusap_home / "install.json").unlink()
    assert uninstall(machine) == 1
    text = machine.text()
    assert "claude plugin uninstall kaiusap@kaiusap" in text and "codex app-server daemon restart" in text
    assert "Then delete ~\\.local\\bin\\kaiusap.exe and the folder ~\\.local\\share\\kaiusap\\," in text
    assert "uv tool uninstall" not in text and "opencode" not in text


def test_a_folder_in_versions_that_isnt_a_version_goes_too(machine):
    """versions/ is the installer's own folder, so whatever is in it is kaiusap's: taken like a version folder, and
    named a leftover."""
    install(machine)
    stray = versions.root(machine.ctx) / "_x"
    (stray / "inner").mkdir(parents=True)
    (stray / "inner" / "f.txt").write_bytes(b"x")
    assert uninstall(machine) == 0
    text = machine.text()
    assert "Remove kaiusap's version folder, plugins folder, launcher and leftovers (" in text
    assert not stray.exists() and not versions.root(machine.ctx).parent.exists()


def test_the_title_counts_what_is_there_and_sizes_it_once(machine):
    install(machine)
    aside = machine.kaiusap_bin.with_name("kaiusap.exe.old-261101000000-a1b2c3")
    aside.write_bytes(b"\0" * (3 * 2**20))  # a 3 MB launcher set aside by an earlier install
    machine.output.clear()
    assert install(machine, "--uninstall", "--plan", answers=()) == 0
    assert "Remove kaiusap's version folder, plugins folder, launcher and leftovers (3 MB)" in machine.text()
