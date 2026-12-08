"""The fixed plugins folder: made whole the first time, then changed file by file, new files first and dropped ones
last; never a folder the installer didn't make; a reader gets each file whole."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time

import pytest

from kaiusap import system

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from installer import plugin_folder, plugins  # noqa: E402
from installer.context import Context, Stop, StepFailed  # noqa: E402

FIRST = "C:\\Users\\a\\.local\\bin\\kaiusap.exe"
SECOND = "C:\\Users\\b\\.local\\bin\\kaiusap.exe"  # another launcher path: the files with commands differ
windows = pytest.mark.skipif(not system.WINDOWS, reason="Windows only")


@pytest.fixture
def place(tmp_path):
    """A short folder of the test's own; its versions' generated plugins, and where the fixed folder goes."""
    folder = Path(tempfile.mkdtemp(prefix="p", dir=tempfile.gettempdir()))
    for name, program in (("v1", FIRST), ("v2", SECOND)):
        plugins.generate(ROOT, program, folder / name)
    yield folder
    shutil.rmtree(folder, ignore_errors=True)
    shutil.rmtree(str(folder) + "-home", ignore_errors=True)


def files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(Path(folder).rglob("*")) if p.is_file()}


def ctx_for(place):
    """A context whose home is beside the test's folder, so it never shows among its files: place() takes the build
    lock there."""
    home = str(place) + "-home"
    return Context(environ={"USERPROFILE": home, "HOME": home, "PATH": ""}, windows=True)


def test_the_first_time_the_folder_is_made_whole(place, monkeypatch):
    renamed = []
    put = plugin_folder.put_in_place
    monkeypatch.setattr(plugin_folder, "put_in_place", lambda made, folder: renamed.append(files(made)) or put(made, folder))
    done = plugin_folder.place(ctx_for(place), place / "v1", place / "plugins")
    assert done["made"] and sorted(done["added"]) == sorted(files(place / "v1"))
    assert renamed[0] == {**files(place / "v1"), plugin_folder.MADE: renamed[0][plugin_folder.MADE]}  # whole before it got its name
    assert plugin_folder.files(place / "plugins") == files(place / "v1")
    assert sorted(p.name for p in place.iterdir()) == ["plugins", "v1", "v2"]  # nothing left beside it


@pytest.mark.parametrize("what", ["a folder", "an empty folder", "a file"])
def test_a_folder_the_installer_didnt_make_is_left_as_it_is(place, what):
    target = place / "plugins"
    if what == "a file":
        target.write_bytes(b"x")
    else:
        target.mkdir()
        if what == "a folder":
            (target / "mine.json").write_bytes(b"{}")
    before = files(target) if target.is_dir() else target.read_bytes()
    with pytest.raises(Stop, match="the installer didn't make it"):
        plugin_folder.place(ctx_for(place), place / "v1", target)
    assert (files(target) if target.is_dir() else target.read_bytes()) == before


def test_an_upgrade_replaces_only_the_files_that_differ(place, monkeypatch):
    target = place / "plugins"
    plugin_folder.place(ctx_for(place), place / "v1", target)
    kept = {name: (target / name).stat().st_mtime_ns for name in plugin_folder.files(target)}
    replaced = []
    real = plugin_folder.system.replace
    monkeypatch.setattr(plugin_folder.system, "replace", lambda a, b, *rest: replaced.append(Path(b)) or real(a, b, *rest))
    time.sleep(.02)
    done = plugin_folder.place(ctx_for(place), place / "v2", target)
    differ = sorted(name for name, data in files(place / "v2").items() if files(place / "v1")[name] != data)
    assert sorted(done["replaced"]) == differ and done["added"] == done["removed"] == [] and not done["made"]
    assert sorted(p.relative_to(target).as_posix() for p in replaced) == differ  # each by the POSIX-style rename
    assert plugin_folder.files(target) == files(place / "v2")
    for name in set(kept) - set(differ):
        assert (target / name).stat().st_mtime_ns == kept[name], name  # left alone
    assert plugin_folder.place(ctx_for(place), place / "v2", target) == {"made": False, "added": [], "replaced": [], "removed": []}


def test_new_files_come_first_and_dropped_files_last(place, monkeypatch):
    target = place / "plugins"
    plugin_folder.place(ctx_for(place), place / "v1", target)
    newer = place / "v3"
    shutil.copytree(place / "v2", newer)
    (newer / "plugins" / "codex" / "skills").mkdir()
    (newer / "plugins" / "codex" / "skills" / "new.md").write_bytes(b"new")
    (target / "plugins" / "claude" / "old").mkdir()
    (target / "plugins" / "claude" / "old" / "dropped.md").write_bytes(b"old")
    order = []
    real_write, real_delete = plugin_folder.system.write_file, plugin_folder.system.delete
    monkeypatch.setattr(plugin_folder.system, "write_file",
                        lambda path, data, *a, **k: order.append(("write", Path(path).name))
                        or real_write(path, data, *a, **k))
    monkeypatch.setattr(plugin_folder.system, "delete",
                        lambda path, *a, **k: order.append(("remove", Path(path).name)) or real_delete(path, *a, **k))
    done = plugin_folder.place(ctx_for(place), newer, target)
    assert done["added"] == ["plugins/codex/skills/new.md"] and done["removed"] == ["plugins/claude/old/dropped.md"]
    kinds = [kind for kind, name in order if not name.startswith(".")]
    assert order[0] == ("write", "new.md") and kinds[-1] == "remove" and kinds.count("remove") == 1
    assert plugin_folder.files(target) == files(newer)
    assert not (target / "plugins" / "claude" / "old").exists()  # an emptied folder goes too


def test_a_stop_partway_leaves_every_file_whole_and_the_next_run_finishes(place, monkeypatch):
    target = place / "plugins"
    plugin_folder.place(ctx_for(place), place / "v1", target)
    real, count = plugin_folder.system.replace, []

    def second_stops(a, b, *rest):
        count.append(1)
        if len(count) == 2:
            raise KeyboardInterrupt
        real(a, b, *rest)
    monkeypatch.setattr(plugin_folder.system, "replace", second_stops)
    with pytest.raises(KeyboardInterrupt):
        plugin_folder.place(ctx_for(place), place / "v2", target)
    old, new = files(place / "v1"), files(place / "v2")
    now = plugin_folder.files(target)
    assert set(now) == set(old) and all(now[name] in (old[name], new[name]) for name in now)
    assert any(now[name] == new[name] != old[name] for name in now) and any(now[name] == old[name] != new[name] for name in now)
    assert not [p for p in target.rglob(".tmp-*")]  # no temporary file left
    monkeypatch.setattr(plugin_folder.system, "replace", real)
    plugin_folder.place(ctx_for(place), place / "v2", target)
    assert plugin_folder.files(target) == new


def test_rollback_puts_back_the_kept_files_without_generating(place, monkeypatch):
    target = place / "plugins"
    plugin_folder.place(ctx_for(place), place / "v1", target)
    plugin_folder.place(ctx_for(place), place / "v2", target)
    monkeypatch.setattr(plugins, "generate", None)  # rollback generates nothing
    done = plugin_folder.place(ctx_for(place), place / "v1", target)
    assert plugin_folder.files(target) == files(place / "v1") and done["replaced"]


def test_a_version_without_plugin_files_changes_nothing(place):
    target = place / "plugins"
    plugin_folder.place(ctx_for(place), place / "v1", target)
    (place / "empty").mkdir()
    with pytest.raises(StepFailed, match="holds no plugin files"):
        plugin_folder.place(ctx_for(place), place / "empty", target)
    assert plugin_folder.files(target) == files(place / "v1")


def open_as_node_and_rust_do(path):
    """A handle that shares reading, writing and deleting, as Node and Rust open files."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                     wintypes.DWORD, wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateFileW(str(path), 0x80000000, 7, None, 3, 0, None)
    assert handle not in (None, wintypes.HANDLE(-1).value)
    return lambda: kernel32.CloseHandle(handle)


@windows
def test_the_folder_cant_be_swapped_whole_while_a_file_in_it_is_open_but_its_files_can(place):
    target = place / "plugins"
    plugin_folder.place(ctx_for(place), place / "v1", target)
    close = open_as_node_and_rust_do(target / "plugins" / "claude" / "hooks" / "hooks.json")
    try:
        with pytest.raises(PermissionError):
            os.rename(target, place / "aside")  # what swapping the folder whole would need
        plugin_folder.place(ctx_for(place), place / "v2", target)
    finally:
        close()
    assert plugin_folder.files(target) == files(place / "v2")


@windows
def test_a_file_held_without_sharing_its_deletion_is_left_whole(place, monkeypatch):
    target = place / "plugins"
    plugin_folder.place(ctx_for(place), place / "v1", target)
    monkeypatch.setattr(plugin_folder, "REPLACE_LIMIT", .3)
    held = target / "plugins" / "claude" / "hooks" / "hooks.json"
    with open(held, "rb"):  # Python's own open shares reading and writing, not deleting
        with pytest.raises(PermissionError):
            plugin_folder.place(ctx_for(place), place / "v2", target)
    assert held.read_bytes() == files(place / "v1")["plugins/claude/hooks/hooks.json"]
    assert not [p for p in target.rglob(".tmp-*")]
    plugin_folder.place(ctx_for(place), place / "v2", target)  # once it is closed
    assert plugin_folder.files(target) == files(place / "v2")


@windows
def test_a_reader_during_upgrades_gets_each_file_whole(place):
    """Four readers open hooks.json as Node and Rust do while the folder goes back and forth between two versions for
    3 s. Each read is the old file or the new one. In the moment of a replace a read may find no file: counted, not a
    failure, since Windows does that for a POSIX-style rename too."""
    import ctypes
    from ctypes import wintypes
    target = place / "plugins"
    plugin_folder.place(ctx_for(place), place / "v1", target)
    name = "plugins/claude/hooks/hooks.json"
    old, new = files(place / "v1")[name], files(place / "v2")[name]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                     wintypes.DWORD, wintypes.HANDLE]
    kernel32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    seen = {"old": 0, "new": 0, "missing": 0, "other": []}
    stop = threading.Event()

    def reader():
        buffer = ctypes.create_string_buffer(1 << 16)
        while not stop.is_set():
            handle = kernel32.CreateFileW(str(target / name), 0x80000000, 7, None, 3, 0, None)
            if handle in (None, wintypes.HANDLE(-1).value):
                code = ctypes.get_last_error()
                if code in (2, 3):
                    seen["missing"] += 1
                else:
                    seen["other"].append(f"error {code}")
                continue
            got, count = b"", wintypes.DWORD()
            while kernel32.ReadFile(handle, buffer, 1 << 16, ctypes.byref(count), None) and count.value:
                got += buffer.raw[:count.value]
            kernel32.CloseHandle(handle)
            if got == old:
                seen["old"] += 1
            elif got == new:
                seen["new"] += 1
            else:
                seen["other"].append(f"{len(got)} bytes")
    readers = [threading.Thread(target=reader) for _ in range(4)]
    for thread in readers:
        thread.start()
    try:
        end = time.monotonic() + 3
        while time.monotonic() < end:
            plugin_folder.place(ctx_for(place), place / "v2", target)
            plugin_folder.place(ctx_for(place), place / "v1", target)
    finally:
        stop.set()  # every reader stops, whatever happened to the loop
        for thread in readers:
            thread.join()
    print(f"reads: {seen['old']} old, {seen['new']} new, {seen['missing']} found no file, other {seen['other'][:5]}")
    assert seen["other"] == [] and seen["old"] and seen["new"]


def test_a_failure_while_the_folder_is_first_made_leaves_nothing(place, monkeypatch):
    def stops(made, folder):
        raise KeyboardInterrupt
    monkeypatch.setattr(plugin_folder, "put_in_place", stops)
    with pytest.raises(KeyboardInterrupt):
        plugin_folder.place(ctx_for(place), place / "v1", place / "plugins")
    assert sorted(p.name for p in place.iterdir()) == ["v1", "v2"]


@windows
def test_a_file_held_for_a_moment_is_replaced_once_free(place, monkeypatch):
    target = place / "plugins"
    plugin_folder.place(ctx_for(place), place / "v1", target)
    monkeypatch.setattr(plugin_folder, "REPLACE_LIMIT", 2)
    held = open(target / "plugins" / "claude" / "hooks" / "hooks.json", "rb")  # shares no deletion
    threading.Timer(.2, held.close).start()
    plugin_folder.place(ctx_for(place), place / "v2", target)
    assert plugin_folder.files(target) == files(place / "v2")


def test_a_held_build_lock_stops_place_with_nothing_changed(place):
    from installer import versions
    target = place / "plugins"
    plugin_folder.place(ctx_for(place), place / "v1", target)
    before = files(target)
    with versions.held_lock(ctx_for(place)) as held:
        assert held
        with pytest.raises(StepFailed, match="another install is building a version now"):
            plugin_folder.place(ctx_for(place), place / "v2", target)
    assert files(target) == before  # nothing written, not even a temporary file
