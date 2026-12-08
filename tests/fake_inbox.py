"""A fake Claude inbox: a Unix socket, or on Windows a named pipe, that keeps what each connection wrote."""
import json
import os
import socket
import sys
import tempfile
import threading
import time

from kaiusap import system


class FakeInbox:
    """`path` is the inbox; `received` holds each finished connection's bytes, in order, and `frames` the same
    without the auth line a post to a Windows inbox starts with."""

    def __init__(self):
        self.received, self.errors = [], []
        self.token, self.children = os.urandom(8).hex(), []
        self.closing = False
        if system.WINDOWS:
            self.path = "\\\\.\\pipe\\LOCAL\\kaiusap-test-" + os.urandom(8).hex()
            self.handle = self.pipe()
            target = self.serve_pipe
        else:
            self.directory = tempfile.TemporaryDirectory(prefix="kai")
            self.path = os.path.join(self.directory.name, "inbox.sock")
            self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.server.bind(self.path)
            self.server.listen()
            target = self.serve_socket
        self.thread = threading.Thread(target=target, daemon=True)
        self.thread.start()

    def admit(self, store, *session_ids):
        """On Windows, keep the token each of `session_ids` posts here with (kaiusap.adapters.claude_tokens), as a
        Claude session's start keeps it, each for a process of its own that runs until `close`. Elsewhere nothing: a
        Unix socket takes no token."""
        if not system.WINDOWS:
            return
        import subprocess
        from kaiusap.adapters import claude_tokens
        for session_id in session_ids:
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
            self.children.append(child)
            claude_tokens.keep(store, session_id, child.pid, system.process_started(child.pid), self.path, self.token)

    @property
    def frames(self):
        """What each connection wrote, without the auth line a post to a Windows inbox starts with; that line must
        carry the token `admit` kept."""
        if not system.WINDOWS:
            return list(self.received)
        out = []
        for data in self.received:
            auth, _, frame = data.partition(b"\n")
            assert json.loads(auth) == {"type": "auth", "token": self.token}, auth
            out.append(frame)
        return out

    def pipe(self):
        import _winapi
        return _winapi.CreateNamedPipe(self.path, 3, 0, 255, 65536, 65536, 0, 0)  # both directions, bytes

    def serve_pipe(self):
        import _winapi
        try:
            while True:
                handle = self.handle
                try:
                    _winapi.ConnectNamedPipe(handle, False)
                except OSError as exc:
                    if exc.winerror not in (232, 535):  # the client connected, or also closed, before this call
                        raise
                data = b""
                while True:
                    try:
                        chunk, _ = _winapi.ReadFile(handle, 65536)
                    except OSError as exc:
                        if exc.winerror not in (109, 232):  # the client closed its end
                            raise
                        break
                    data += chunk
                if self.closing and not data:  # close's wake, which writes nothing
                    _winapi.CloseHandle(handle)
                    return
                self.received.append(data)
                self.handle = self.pipe()
                _winapi.CloseHandle(handle)
        except Exception as exc:
            self.errors.append(exc)

    def serve_socket(self):
        try:
            while True:
                connection, _ = self.server.accept()
                data = b""
                with connection:
                    while chunk := connection.recv(65536):
                        data += chunk
                if self.closing and not data:  # close's wake, which writes nothing
                    return
                self.received.append(data)
        except Exception as exc:
            self.errors.append(exc)

    def close(self):
        """Stop the server: an empty connection wakes it, and isn't kept. A connection that wrote something is kept
        even when it ends after close began; the wake is tried again while the server is still reading one."""
        self.closing = True
        deadline = time.monotonic() + 4
        while self.thread.is_alive() and time.monotonic() < deadline:
            try:
                if system.WINDOWS:
                    import _winapi
                    _winapi.CloseHandle(_winapi.CreateFile(self.path, 0x40000000, 0, 0, 3, 0, 0))  # write, existing
                else:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as last:
                        last.connect(self.path)
            except OSError:  # the pipe is busy with a connection still being read
                pass
            self.thread.join(.05)
        for child in self.children:
            child.kill()
            child.wait()
        if not system.WINDOWS:
            self.server.close()
            self.directory.cleanup()
        assert not self.thread.is_alive() and not self.errors, self.errors
