"""Claude's inbox tokens on Windows: kept encrypted, for the user alone, and only while their session's
process runs."""
import subprocess
import sys

import pytest

from kaiusap import system
from kaiusap.adapters import claude_tokens
from kaiusap.store import Store

pytestmark = pytest.mark.skipif(not system.WINDOWS, reason="the token is Windows' inbox auth")


@pytest.fixture
def processes():
    children = []

    def start():
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        children.append(child)
        return child.pid, system.process_started(child.pid)
    yield start
    for child in children:
        child.kill()
        child.wait()


def test_a_kept_token_is_encrypted_and_only_for_its_socket(tmp_path, processes):
    store = Store(tmp_path / "store")
    pid, started = processes()
    claude_tokens.keep(store, "s1", pid, started, "\\\\.\\pipe\\LOCAL\\cc-msg-a", "secret-token-1")
    assert claude_tokens.token(store, "s1", "\\\\.\\pipe\\LOCAL\\cc-msg-a") == "secret-token-1"
    assert claude_tokens.token(store, "s1", "\\\\.\\pipe\\LOCAL\\cc-msg-b") is None
    assert claude_tokens.token(store, "s2", "\\\\.\\pipe\\LOCAL\\cc-msg-a") is None
    assert b"secret-token-1" not in claude_tokens.path(store).read_bytes()


def test_tokens_go_with_their_process_and_a_replaced_session(tmp_path, processes):
    store = Store(tmp_path / "store")
    (pid, started), (other, other_started) = processes(), processes()
    claude_tokens.keep(store, "s1", pid, started, "p1", "t1")
    claude_tokens.keep(store, "s2", other, other_started, "p2", "t2")
    claude_tokens.keep(store, "s3", pid, started, "p3", "t3")  # the same process, a new session
    assert claude_tokens.token(store, "s1", "p1") is None
    assert claude_tokens.token(store, "s3", "p3") == "t3"
    # A process that has ended: its token is refused, and the lookup removes it from the file.
    claude_tokens.keep(store, "s4", 999999, "2026-01-01T00:00:00Z", "p4", "t4")
    assert set(claude_tokens._read(store)) == {"s2", "s3", "s4"}
    assert claude_tokens.token(store, "s4", "p4") is None
    assert set(claude_tokens._read(store)) == {"s2", "s3"}


def test_the_token_file_is_for_the_user_alone(tmp_path, processes):
    store = Store(tmp_path / "store")
    import ctypes
    from ctypes import wintypes
    claude_tokens.keep(store, "s1", *processes(), "p1", "t1")
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD] + [wintypes.LPVOID] * 4 + [
        ctypes.POINTER(wintypes.LPVOID)]
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR), wintypes.LPVOID]
    descriptor, text = wintypes.LPVOID(), wintypes.LPWSTR()
    # The owner and the access list (OWNER_ and DACL_SECURITY_INFORMATION) of a file (SE_FILE_OBJECT).
    assert advapi32.GetNamedSecurityInfoW(str(claude_tokens.path(store)), 1, 5, None, None, None, None,
                                          ctypes.byref(descriptor)) == 0
    assert advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 5, ctypes.byref(text), None)
    # Windows writes a well-known account by its alias (LA for the built-in Administrator), so the expected
    # descriptor is turned into text the same way before comparing.
    sid = system._user_sid()
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), wintypes.LPVOID]
    expected, expected_text = wintypes.LPVOID(), wintypes.LPWSTR()
    assert advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(f"O:{sid}D:P(A;;FA;;;{sid})", 1,
                                                                        ctypes.byref(expected), None)
    assert advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(expected, 1, 5, ctypes.byref(expected_text), None)
    assert text.value == expected_text.value


def test_an_unreadable_token_file_is_started_again_and_logged(tmp_path, processes):
    store = Store(tmp_path / "store")
    claude_tokens.path(store).parent.mkdir(parents=True)
    claude_tokens.path(store).write_bytes(b"not encrypted")
    assert claude_tokens.token(store, "s1", "p1") is None
    claude_tokens.keep(store, "s1", *processes(), "p1", "t1")
    assert claude_tokens.token(store, "s1", "p1") == "t1"
    assert "inbox tokens unreadable" in (store.root / "hook-errors.log").read_text(encoding="utf-8")


def test_a_post_sends_the_auth_line_then_the_frame(tmp_path, processes):
    import json
    from fake_inbox import FakeInbox
    from kaiusap.adapters.claude import ClaudeAdapter
    store = Store(tmp_path / "store")
    inbox = FakeInbox()
    try:
        claude_tokens.keep(store, "s1", *processes(), inbox.path, "t1")
        adapter = ClaudeAdapter(store)
        assert system.pipe_exists(inbox.path) and not system.pipe_exists(inbox.path + "-gone")
        sent = [0]
        adapter.post_line(inbox.path, {"type": "user", "message": "café", "session_id": "s1"}, sent)
    finally:
        inbox.close()
    lines = inbox.received[0].decode().splitlines()
    assert json.loads(lines[0]) == {"type": "auth", "token": "t1"}
    assert json.loads(lines[1])["message"] == "café" and sent[0] == len(inbox.received[0]) - len(lines[0]) - 1
    with pytest.raises(ConnectionRefusedError):
        adapter.post_line(inbox.path, {"type": "user", "message": "x", "session_id": "s2"}, [0])  # no token kept
