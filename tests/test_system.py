"""The platform layer under the store: opens that let a file be replaced while it's read, replaces that
retry another program's open file, the store's lock, and UTF-8 text."""
import os
import threading
import time

import pytest

from kaiusap import system


def test_a_file_held_open_by_kaiusap_can_be_replaced_and_removed(tmp_path):
    target, new = tmp_path / "t.json", tmp_path / "n.json"
    target.write_bytes(b"old\n")
    new.write_bytes(b"new\n")
    with system.stream(target, "rb") as held:
        logged = []
        system.replace(new, target, log=logged.append)
        assert held.read() == b"old\n" and logged == []
        assert system.read_bytes(target) == b"new\n"
        fd = system.open(target, os.O_RDONLY | system.BINARY)
        try:
            target.unlink()
        finally:
            os.close(fd)
    assert not target.exists()


def test_text_is_utf8_with_bare_newlines(tmp_path):
    path = tmp_path / "t.txt"
    with system.stream(path, "w") as stream:
        stream.write("café ☕\n")
    with system.stream(path, "a") as stream:
        stream.write("x\n")
    assert path.read_bytes() == "café ☕\nx\n".encode()
    assert system.read_text(path) == "café ☕\nx\n"
    with pytest.raises(FileExistsError):
        system.stream(path, "x")
    with pytest.raises(FileNotFoundError):
        system.read_text(tmp_path / "missing")


def test_pread_leaves_the_position(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"0123456789")
    fd = system.open(path, os.O_RDONLY | system.BINARY)
    try:
        os.lseek(fd, 2, os.SEEK_SET)
        assert system.pread(fd, 3, 5) == b"567"
        assert os.lseek(fd, 0, os.SEEK_CUR) == 2
    finally:
        os.close(fd)


def test_the_lock_refuses_a_second_holder_until_closed(tmp_path):
    path = tmp_path / "lock"
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | system.BINARY
    first = system.open(path, flags, 0o600)
    second = system.open(path, flags, 0o600)
    try:
        system.lock(first)
        with pytest.raises(BlockingIOError):
            system.lock(second, wait=False)
        system.close(first)
        first = None
        system.lock(second, wait=False)
    finally:
        if first is not None:
            system.close(first)
        system.close(second)


@pytest.mark.skipif(not system.WINDOWS, reason="only Windows refuses a replace over an open file")
def test_a_replace_refused_by_another_program_is_retried_and_logged(tmp_path):
    target, new = tmp_path / "t.json", tmp_path / "n.json"
    target.write_bytes(b"old\n")
    new.write_bytes(b"new\n")
    logged = []
    with open(target, "rb"):  # an editor's open: no delete sharing
        began = time.monotonic()
        with pytest.raises(PermissionError):
            system.replace(new, target, time.monotonic() + .1, logged.append)
        assert time.monotonic() - began >= .1
    assert len(logged) == 2 and "retrying" in logged[0] and "given up" in logged[1]
    assert target.read_bytes() == b"old\n"

    logged.clear()
    other = open(target, "rb")
    threading.Timer(.05, other.close).start()
    system.replace(new, target, time.monotonic() + 2, logged.append)
    assert target.read_bytes() == b"new\n"
    assert "retrying" in logged[0] and "succeeded after" in logged[-1]


def test_a_replace_in_a_folder_named_with_characters_outside_the_bmp_keeps_the_whole_name(tmp_path):
    """Each of these characters takes two UTF-16 units on Windows: a name sized by its characters would be cut."""
    folder = tmp_path / "of-its-own" / "kaiusap \U0001F4C1 \U0001F600"
    folder.mkdir(parents=True)
    new, target = folder / "new.tmp", folder / "store.json"
    new.write_bytes(b"whole\n")
    system.replace(new, target)
    assert [p.name for p in folder.iterdir()] == ["store.json"] and target.read_bytes() == b"whole\n"
    assert [p.name for p in folder.parent.iterdir()] == [folder.name]


@pytest.mark.skipif(not system.WINDOWS, reason="Windows reads process facts with its own calls")
def test_windows_process_facts_of_a_running_child():
    import subprocess
    import sys
    from datetime import datetime, timezone
    from kaiusap.adapters.daemon import windows_args
    before = datetime.now(timezone.utc).replace(microsecond=0)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "marker"])
    try:
        table = system.processes()
        assert table[child.pid][0] == os.getpid()
        assert table[child.pid][1].lower() == "python.exe"
        started = datetime.fromisoformat(system.process_started(child.pid))
        assert before <= started <= datetime.now(timezone.utc)
        assert system.process_command(child.pid).endswith(" marker")
        assert windows_args(child.pid, table).startswith("python -c ")
    finally:
        child.kill()
        child.wait()
    assert system.process_started(child.pid) is None and system.process_command(child.pid) is None


@pytest.mark.skipif(not system.WINDOWS, reason="Windows reads process facts with its own calls")
def test_windows_places_a_claude_session_by_its_process(tmp_path):
    import subprocess
    import sys
    from kaiusap.adapters.claude import ClaudeAdapter
    from kaiusap.store import Store
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        environ = {"CLAUDE_PID": str(child.pid), "CLAUDE_CODE_SESSION_ID": "s1", "PWD": "C:/fixture"}
        identity = ClaudeAdapter(Store(tmp_path / "store"), environ=environ).identity(environ, None)
        assert (identity.classification, identity.pid) == ("root", child.pid)
        assert identity.process_started_at == system.process_started(child.pid)
    finally:
        child.kill()
        child.wait()
    identity = ClaudeAdapter(Store(tmp_path / "store"), environ=environ).identity(environ, None)
    assert identity.classification == "sandboxed"  # the session's process is gone


# ----- replace, delete, move aside and delete a tree while another program holds a file open -------------------------

windows_only = pytest.mark.skipif(not system.WINDOWS, reason="only Windows refuses these while a file is held open")


@windows_only
def test_a_replace_still_refused_at_its_limit_raises_in_use_naming_the_file(tmp_path):
    target, new = tmp_path / "t.json", tmp_path / "n.json"
    target.write_bytes(b"old\n")
    new.write_bytes(b"new\n")
    with open(target, "rb"):  # an editor's open: no delete sharing
        with pytest.raises(system.InUse) as refused:
            system.replace(new, target, time.monotonic() + .05)
    assert refused.value.path == str(target) and isinstance(refused.value, PermissionError)


@windows_only
@pytest.mark.parametrize("routine", ["delete", "move_aside"])
def test_a_delete_or_a_move_is_retried_then_raises_in_use_and_succeeds_once_the_file_is_free(tmp_path, routine):
    path, logged = tmp_path / "held.txt", []
    path.write_bytes(b"x")
    change = {"delete": lambda until: system.delete(path, until, logged.append),
              "move_aside": lambda until: system.move_aside(path, tmp_path / "aside.txt", until,
                                                            logged.append)}[routine]
    with open(path, "rb"):
        began = time.monotonic()
        with pytest.raises(system.InUse) as refused:
            change(time.monotonic() + .1)
        assert time.monotonic() - began >= .1
    assert refused.value.path == str(path) and path.read_bytes() == b"x"
    assert "retrying" in logged[0] and "given up" in logged[1]
    logged.clear()
    other = open(path, "rb")
    threading.Timer(.05, other.close).start()
    change(time.monotonic() + 2)
    assert not path.exists() and "succeeded after" in logged[-1]
    assert (tmp_path / "aside.txt").exists() == (routine == "move_aside")


@windows_only
def test_a_tree_with_a_held_file_is_kept_whole(tmp_path):
    tmp_path = tmp_path / "own"  # beside the fixture's own folders
    tree = tmp_path / "tree"
    (tree / "inner").mkdir(parents=True)
    (tree / "inner" / "held.txt").write_bytes(b"x")
    (tree / "other.txt").write_bytes(b"y")
    with open(tree / "inner" / "held.txt", "rb"):
        with pytest.raises(system.InUse) as refused:
            system.delete_tree(tree, time.monotonic() + .05)
    assert refused.value.path == str(tree) and (tree / "other.txt").exists() and (tree / "inner" / "held.txt").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["tree"]
    assert system.delete_tree(tree) is None and not list(tmp_path.iterdir())


def test_what_a_tree_delete_leaves_is_returned_and_a_later_one_deletes_it_where_it_is(tmp_path, monkeypatch):
    import shutil
    tmp_path = tmp_path / "own"  # beside the fixture's own folders
    tree = tmp_path / "tree"
    (tree / "inner").mkdir(parents=True)
    (tree / "inner" / "kept.txt").write_bytes(b"x")
    real = shutil.rmtree
    monkeypatch.setattr(shutil, "rmtree", lambda path, ignore_errors=False: None)  # a held file keeps it all
    left = system.delete_tree(tree, aside=True)
    assert left is not None and left.parent == tmp_path and left.name.startswith(".removing-tree-")
    assert not tree.exists()
    assert (left / "inner" / "kept.txt").exists()
    monkeypatch.setattr(shutil, "rmtree", real)
    assert system.delete_tree(left, aside=True) is None and not list(tmp_path.iterdir())  # not moved again


@pytest.mark.skipif(system.WINDOWS, reason="macOS and Linux: the plain calls")
def test_elsewhere_each_routine_is_the_plain_call_without_retrying(tmp_path, monkeypatch):
    import shutil
    calls = []

    def refused(name):
        def call(*args, **kwargs):
            calls.append(name)
            raise PermissionError(13, "refused")
        return call
    for module, name in ((os, "unlink"), (os, "rename"), (os, "replace"), (shutil, "rmtree")):
        monkeypatch.setattr(module, name, refused(name))
    for change in (lambda: system.delete(tmp_path / "a"), lambda: system.move_aside(tmp_path / "a", tmp_path / "b"),
                   lambda: system.replace(tmp_path / "a", tmp_path / "b"), lambda: system.delete_tree(tmp_path / "t")):
        with pytest.raises(PermissionError) as refused_now:
            change()
        assert not isinstance(refused_now.value, system.InUse)
    assert calls == ["unlink", "rename", "replace", "rmtree"]  # each tried once, as the plain call is


def test_discard_takes_a_temporary_file_and_never_fails(tmp_path):
    temp = tmp_path / "own" / ".x.tmp"
    temp.parent.mkdir()
    temp.write_bytes(b"x")
    system.discard(temp)
    assert not temp.exists()
    system.discard(temp)  # not there: nothing to do
    if system.WINDOWS:
        temp.write_bytes(b"x")
        with open(temp, "rb"):  # held: left, without an error
            system.discard(temp)
        assert temp.exists()


# ----- write_file: the one way a file is put in place ----------------------------------------------------------

@pytest.fixture
def here(tmp_path):
    """A folder of its own: tmp_path holds the isolated home and programs too."""
    (tmp_path / "here").mkdir()
    return tmp_path / "here"


def test_write_file_puts_the_whole_file_in_place_and_leaves_no_temporary_file(here):
    target = here / "f.json"
    target.write_bytes(b"old")
    system.write_file(target, b"new")
    assert target.read_bytes() == b"new" and [p.name for p in here.iterdir()] == ["f.json"]


def test_write_file_only_new_never_replaces_a_file_there(here):
    target = here / "store.json"
    system.write_file(target, b"first", only_new=True)
    with pytest.raises(FileExistsError):
        system.write_file(target, b"second", only_new=True)
    assert target.read_bytes() == b"first" and [p.name for p in here.iterdir()] == ["store.json"]


@pytest.mark.skipif(system.WINDOWS, reason="POSIX permissions")
def test_write_file_gives_the_mode_asked_for_or_a_new_files(here, monkeypatch):
    """The temporary file is created with the final permissions, so a store file is never readable by others."""
    created, real = [], system.open
    monkeypatch.setattr(system, "open", lambda path, flags, mode=0o666: created.append(mode) or real(path, flags, mode))
    old = os.umask(0o022)
    try:
        system.write_file(here / "a", b"x", mode=0o640)
        system.write_file(here / "b", b"x", private=True)
        system.write_file(here / "c", b"x")
        system.write_file(here / "d", b"x", mode=0o600)
    finally:
        os.umask(old)
    assert [(here / name).stat().st_mode & 0o777 for name in "abcd"] == [0o640, 0o600, 0o644, 0o600]
    assert created == [0o640, 0o600, 0o666, 0o600]


@pytest.mark.skipif(not system.WINDOWS, reason="an access list of Windows' own")
def test_a_private_file_names_this_user_alone(here):
    """Its access list is protected (nothing inherited) and holds one entry."""
    import ctypes
    from ctypes import wintypes
    system.write_file(here / "tokens", b"x", private=True)
    advapi32, kernel32 = ctypes.WinDLL("advapi32"), ctypes.WinDLL("kernel32")
    advapi32.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD] + [ctypes.c_void_p] * 5
    advapi32.GetSecurityDescriptorControl.argtypes = [ctypes.c_void_p] * 3
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    acl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    control, revision = wintypes.WORD(), wintypes.DWORD()
    assert advapi32.GetNamedSecurityInfoW(str(here / "tokens"), 1, 4, None, None, ctypes.byref(acl), None,
                                          ctypes.byref(descriptor)) == 0
    try:
        assert advapi32.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision))
        aces = ctypes.cast(acl, ctypes.POINTER(wintypes.WORD * 4)).contents[2]  # ACL: revision, size, AceCount
    finally:
        kernel32.LocalFree(descriptor)
    assert control.value & 0x1000 and aces == 1  # SE_DACL_PROTECTED; one entry, this user's


def test_write_file_raises_a_failed_sync_or_hands_it_to_warn(here, monkeypatch):
    def fails(fd):
        raise OSError(5, "flush failed")
    monkeypatch.setattr(os, "fsync", fails)
    with pytest.raises(OSError):
        system.write_file(here / "a", b"x")
    warned = []
    system.write_file(here / "b", b"x", warn=warned.append, sync_folder=True)
    assert (here / "b").read_bytes() == b"x" and warned and all(isinstance(e, OSError) for e in warned)
    assert [p.name for p in here.iterdir()] == ["b"]


def test_a_failed_write_leaves_the_file_as_it_was_and_no_temporary_file(here, monkeypatch):
    target = here / "f"
    target.write_bytes(b"old")

    def fails(fd, data):
        raise OSError(28, "no space")
    monkeypatch.setattr(system, "write_all", fails)
    with pytest.raises(OSError):
        system.write_file(target, b"new")
    assert target.read_bytes() == b"old" and [p.name for p in here.iterdir()] == ["f"]


def test_a_temporary_file_carries_its_process_id_for_the_installers_sweep(here, monkeypatch):
    import re
    names, real = [], system.replace
    monkeypatch.setattr(system, "replace", lambda a, b, *rest: names.append(os.path.basename(a)) or real(a, b, *rest))
    system.write_file(here / "current", b"x")
    assert re.fullmatch(re.escape(system.TEMP) + rf"{os.getpid()}-[0-9a-f]+-current", names[0])


def test_write_file_syncs_the_folder_when_asked_and_the_store_asks(here, monkeypatch):
    from kaiusap.store import Store
    synced = []
    monkeypatch.setattr(system, "sync_dir", lambda path, warn=None: synced.append(os.path.basename(path)))
    system.write_file(here / "a", b"x")
    system.write_file(here / "b", b"x", sync_folder=True)
    assert synced == ["here"]
    store = Store(here / "store")
    store.root.mkdir()
    synced.clear()
    store.write_json(store.root / "derived.json", {})
    assert "store" in synced


def test_short_shows_home_as_tilde_and_anything_else_whole(tmp_path):
    home, sep = str(tmp_path / "Home"), os.sep
    assert system.short(home, home) == "~"
    assert system.short(home + sep + "x" + sep + "y", home) == f"~{sep}x{sep}y"
    assert system.short(home + sep + "x", home + sep) == f"~{sep}x"  # a home given with a trailing separator
    assert system.short(home + "2" + sep + "x", home) == home + "2" + sep + "x"  # beside home, not in it
    assert system.short(str(tmp_path / "Other"), home) == str(tmp_path / "Other")
    assert system.short(home.upper() + sep + "x", home, windows=True) == f"~{sep}x"  # Windows: case doesn't matter
    assert system.short(home.upper() + sep + "x", home, windows=False) == home.upper() + sep + "x"
