import json
import os
import sys
import time

import pytest

from kaiusap import system
from kaiusap.adapters.daemon import Daemon, DaemonError, Deadline


class Connection:
    def __init__(self):
        self.sent = []
        self.closed = False

    def send(self, data):
        self.sent.append(json.loads(data))

    def recv(self, timeout):
        raise TimeoutError()

    def close(self):
        self.closed = True


def test_expired_request_transmits_nothing():
    daemon = Daemon("fake", "test", Deadline(at=time.monotonic() - 1), "test")
    daemon.connection = Connection()
    with pytest.raises(DaemonError) as caught:
        daemon.request("turn/start", {}, 10)
    assert caught.value.code == "timeout"
    assert daemon.connection.sent == []
    assert not caught.value.sent


@pytest.mark.parametrize("method", ["initialize", "thread/loaded/list", "thread/read", "turn/start"])
def test_request_timeout_keeps_classification_and_handover(method):
    daemon = Daemon("fake", "test", Deadline(1), "test")
    daemon.connection = Connection()
    with pytest.raises(DaemonError) as caught:
        daemon.request(method, {}, 5, protocol=True)
    assert caught.value.code == "timeout" and caught.value.sent


@pytest.mark.skipif(system.WINDOWS, reason="on Windows the connection goes through codex's proxy, not a socket")
def test_socket_permission_is_sandboxed(monkeypatch):
    import websockets.sync.client
    def denied(*args, **kwargs):
        raise PermissionError("injected")
    monkeypatch.setattr(websockets.sync.client, "unix_connect", denied)
    daemon = Daemon("fake", "test", Deadline(1), "test")
    with pytest.raises(DaemonError) as caught:
        daemon.connect()
    assert caught.value.code == "sandboxed"


def test_blocked_frame_write_is_bounded():
    import threading
    class BlockedConnection(Connection):
        def __init__(self):
            super().__init__()
            self.interrupted = threading.Event()
            self.socket = self
        def shutdown(self, how):
            self.interrupted.set()
        def send(self, data):
            assert self.interrupted.wait(1), "frame transmission exceeded its deadline"
            raise OSError("interrupted write")
    daemon = Daemon("fake", "test", Deadline(2), "test")
    daemon.connection = BlockedConnection()
    began = time.monotonic()
    with pytest.raises(DaemonError) as caught:
        daemon.request("turn/start", {}, .03)
    assert caught.value.code == "timeout" and caught.value.sent
    assert time.monotonic() - began < .3


@pytest.mark.skipif(not hasattr(os, "sysconf"), reason="Linux's /proc clock ticks; Windows has its own process facts")
def test_proc_start_time_reads_stat_and_btime(tmp_path):
    """Field 22 of /proc/<pid>/stat in clock ticks after boot, plus btime, cut to the second."""
    import os
    from kaiusap.adapters.daemon import proc_start_time
    hz = os.sysconf("SC_CLK_TCK")
    (tmp_path / "42").mkdir()
    fields = ["S"] + ["0"] * 18 + [str(473304 * hz + hz // 3)] + ["0"] * 10
    (tmp_path / "42" / "stat").write_text("42 (claude (odd) name) " + " ".join(fields) + "\n")
    (tmp_path / "stat").write_text("cpu  1 2 3\nbtime 1793857262\nprocesses 9\n")
    assert proc_start_time(42, root=tmp_path) == "2026-11-10T17:09:26Z"
    assert proc_start_time(43, root=tmp_path) is None
    (tmp_path / "stat").write_text("cpu  1 2 3\n")
    assert proc_start_time(42, root=tmp_path) is None


def test_linux_start_time_only_with_the_real_runner(monkeypatch):
    import sys
    from kaiusap.adapters import daemon
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(daemon, "proc_start_time", lambda pid: "2026-11-10T17:09:26Z")
    assert daemon.linux_start_time(42, system.run_command) == "2026-11-10T17:09:26Z"
    assert daemon.linux_start_time(42, lambda *a: (0, "")) is None
    monkeypatch.setattr(sys, "platform", "darwin")
    assert daemon.linux_start_time(42, system.run_command) is None


@pytest.mark.skipif(not system.WINDOWS, reason="only Windows goes through codex's proxy")
def test_on_windows_the_connection_goes_through_codex_proxy_and_ends_with_it(tmp_path, monkeypatch):
    from fake_codex import FakeDaemon, fake_codex
    socket_path = str(tmp_path / "d.sock")
    server = FakeDaemon(socket_path, loaded=["t1"])
    env_file = tmp_path / "env.txt"
    fake_codex(tmp_path / "bin", socket_path, env_file=env_file)
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("CODEX_HOME", "/should/not/leak")
    try:
        daemon = Daemon(socket_path, "test", Deadline(10), "test")
        daemon.connect()
        daemon.initialize()
        assert daemon.loaded_threads() == ["t1"]
        proxy = daemon.proxy
        started = time.monotonic()
        daemon.close()
        assert proxy.returncode is not None and time.monotonic() - started < .5  # ended, not waited out
        assert "CODEX_HOME=" not in env_file.read_text(encoding="utf-8")
    finally:
        server.stop()
