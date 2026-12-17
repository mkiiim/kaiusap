"""What differs between Windows and macOS/Linux under the store and the hooks: opening and replacing
store files, the store's file lock, positional reads, directory flushes, the hook's hard-deadline timer and
the programs kaiusap starts."""
from contextlib import contextmanager
import os
import signal
import time

WINDOWS = os.name == "nt"

# os.open on Windows opens in text mode, which turns "\n" into "\r\n"; every store open adds this.
BINARY = getattr(os, "O_BINARY", 0)

# The signal the hard-deadline timer raises in the main thread, which a hook test may ignore to stand in
# for an interpreter that doesn't stop.
TIMER_SIGNAL = signal.SIGINT if WINDOWS else signal.SIGALRM

if WINDOWS:
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class _Overlapped(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                    ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.DWORD, ctypes.POINTER(_Overlapped)]
    _kernel32.LockFileEx.restype = wintypes.BOOL
    _kernel32.UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                       ctypes.POINTER(_Overlapped)]
    _kernel32.UnlockFileEx.restype = wintypes.BOOL
    _EXCLUSIVE, _IMMEDIATELY = 2, 1
    _LOCK_VIOLATION = 33
    # The lock is one byte far past any data, so it never blocks a reader or a writer of the file
    # itself: Windows file locks are enforced on the bytes they cover. The native part locks the same byte.
    _LOCK_LOW, _LOCK_HIGH = 0xFFFFFFFE, 0x7FFFFFFF

    def _range():
        return _Overlapped(0, 0, _LOCK_LOW, _LOCK_HIGH, None)

    _kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                      wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                                     wintypes.DWORD]
    _kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _INVALID_HANDLE = wintypes.HANDLE(-1).value
    _GENERIC_READ, _GENERIC_WRITE, _DELETE, _SYNCHRONIZE = 0x80000000, 0x40000000, 0x10000, 0x100000
    # Read, write and delete sharing: a file kaiusap holds open can still be replaced or removed.
    _SHARE_ALL = 7
    _CREATE_NEW, _CREATE_ALWAYS, _OPEN_EXISTING, _OPEN_ALWAYS = 1, 2, 3, 4
    _FILE_ATTRIBUTE_NORMAL = 0x80
    _FILE_RENAME_INFO_EX = 22
    _REPLACE_IF_EXISTS, _POSIX_SEMANTICS = 1, 2
    _INVALID_PARAMETER = 87  # the held-open codes are _HELD_OPEN, below

    class _RenameInfo(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("RootDirectory", wintypes.HANDLE),
                    ("FileNameLength", wintypes.DWORD), ("FileName", wintypes.WCHAR * 1)]

    def _error(code, path):
        # OSError picks the subclass (FileNotFoundError, FileExistsError, PermissionError) from the code.
        return OSError(None, ctypes.FormatError(code), os.fspath(path), code)

    def _create(path, access, disposition, security=None):
        handle = _kernel32.CreateFileW(os.fspath(path), access, _SHARE_ALL, security, disposition,
                                       _FILE_ATTRIBUTE_NORMAL, None)
        if handle == _INVALID_HANDLE or handle is None:
            raise _error(ctypes.get_last_error(), path)
        return handle

    def _rename(source, target):
        handle = _create(source, _DELETE | _SYNCHRONIZE, _OPEN_EXISTING)
        try:
            # Sized in UTF-16 units, as Windows counts them: a character outside the Basic Multilingual Plane (an
            # emoji in a folder name) takes two, where len() counts one.
            name = os.path.abspath(target).encode("utf-16-le", "surrogatepass")
            size = _RenameInfo.FileName.offset + len(name) + ctypes.sizeof(wintypes.WCHAR)
            buffer = ctypes.create_string_buffer(size)
            info = _RenameInfo.from_buffer(buffer)
            info.Flags = _REPLACE_IF_EXISTS | _POSIX_SEMANTICS
            info.FileNameLength = len(name)
            ctypes.memmove(ctypes.addressof(buffer) + _RenameInfo.FileName.offset, name, len(name))
            if not _kernel32.SetFileInformationByHandle(handle, _FILE_RENAME_INFO_EX, buffer, size):
                return ctypes.get_last_error()
            return 0
        finally:
            _kernel32.CloseHandle(handle)


def lock(fd, wait=True):
    """Take the store's exclusive lock on an open file. Without `wait`, BlockingIOError when another
    holder has it. The lock goes with the open file: closing it releases the lock."""
    if not WINDOWS:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    flags = _EXCLUSIVE if wait else _EXCLUSIVE | _IMMEDIATELY
    if not _kernel32.LockFileEx(msvcrt.get_osfhandle(fd), flags, 0, 1, 0, ctypes.byref(_range())):
        code = ctypes.get_last_error()
        if code == _LOCK_VIOLATION:
            raise BlockingIOError("store lock is held")
        raise ctypes.WinError(code)


def close(fd):
    """Close a file the store may have locked. Windows frees a closed file's lock only when it gets to
    it, so the lock is released first."""
    if WINDOWS:
        _kernel32.UnlockFileEx(msvcrt.get_osfhandle(fd), 0, 1, 0, ctypes.byref(_range()))
    os.close(fd)


def open(path, flags, mode=0o666):
    """os.open for a store file, in binary mode. On Windows the file is opened with read, write and
    delete sharing, so another process can still replace or remove it while it is open here; os.open
    shares no deletion, and a replace over such a file is refused."""
    if not WINDOWS:
        return os.open(path, flags, mode)
    access = {os.O_RDONLY: _GENERIC_READ, os.O_WRONLY: _GENERIC_WRITE,
              os.O_RDWR: _GENERIC_READ | _GENERIC_WRITE}[flags & (os.O_RDONLY | os.O_WRONLY | os.O_RDWR)]
    if flags & os.O_CREAT and flags & os.O_EXCL:
        disposition = _CREATE_NEW
    elif flags & os.O_CREAT:
        disposition = _CREATE_ALWAYS if flags & os.O_TRUNC else _OPEN_ALWAYS
    elif flags & os.O_TRUNC:
        raise ValueError("O_TRUNC without O_CREAT")
    else:
        disposition = _OPEN_EXISTING
    handle = _create(path, access, disposition)
    try:
        return msvcrt.open_osfhandle(handle, flags & (os.O_APPEND | os.O_RDONLY))
    except BaseException:
        _kernel32.CloseHandle(handle)
        raise


_FLAGS = {"r": os.O_RDONLY, "w": os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
          "x": os.O_WRONLY | os.O_CREAT | os.O_EXCL, "a": os.O_WRONLY | os.O_CREAT | os.O_APPEND}


def stream(path, mode="r"):
    """A file object for a store file, opened through `open`: mode is r, w, x or a, with b for bytes.
    Text is UTF-8, and "\\n" is written as it is on every system."""
    fd = open(path, _FLAGS[mode.replace("b", "")] | BINARY, 0o600)
    try:
        text = "b" not in mode
        return os.fdopen(fd, mode, encoding="utf-8" if text else None,
                         newline="\n" if text and mode != "r" else None)
    except BaseException:
        os.close(fd)
        raise


def read_text(path):
    """A store file's text, as UTF-8."""
    with stream(path) as handle:
        return handle.read()


def read_bytes(path):
    with stream(path, "rb") as handle:
        return handle.read()


# ----- replacing, deleting and moving files that another program may hold open -----------------------------
# Windows refuses to replace, delete or move a file that another program holds open without sharing its
# deletion (an editor, a virus scanner, a running program), and a folder holding such a file. Each routine
# below retries a refused change briefly, then raises InUse naming the path; the caller decides what that
# means for it. On macOS and Linux each is the plain call, which nothing open refuses.

# How long a refused change is retried, when the caller gives no limit.
REPLACE_RETRY = 1
REMOVING = ".removing-"  # + <name>-<hex>: a folder tree delete_tree moved aside, or what is left of it


class InUse(PermissionError):
    """Windows: another program holds `path` (or a file in it) open, so it can't be changed now."""

    def __init__(self, path, code=None):
        super().__init__(13, "another program holds it open", os.fspath(path))
        self.path, self.code = os.fspath(path), code


_HELD_OPEN = (5, 32)  # ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION: what Windows says for a file held open


def _held_open(exc):
    return getattr(exc, "winerror", None) in _HELD_OPEN


def _retried(what, path, change, until, log):
    """Windows: `change()`, tried again while it is refused as held open, until `until`; then InUse."""
    until = time.monotonic() + REPLACE_RETRY if until is None else until
    tries = 0
    while True:
        try:
            result = change()
        except OSError as exc:
            if not _held_open(exc):
                raise
            tries += 1
            if time.monotonic() >= until:
                _note(log, f"{what} of {path} refused {tries} times, given up: another program holds it open")
                raise InUse(path, exc.winerror) from None
            if tries == 1:
                _note(log, f"{what} of {path} refused, another program holds it open; retrying")
            time.sleep(min(.010, max(0, until - time.monotonic())))
            continue
        if tries:
            _note(log, f"{what} of {path} succeeded after {tries} refused tries")
        return result


def delete(path, until=None, log=None, missing_ok=False):
    """os.unlink; on Windows retried while another program holds the file open, then InUse."""
    try:
        if not WINDOWS:
            os.unlink(path)
        else:
            _retried("delete", path, lambda: os.unlink(path), until, log)
    except FileNotFoundError:
        if not missing_ok:
            raise


def move_aside(source, target, until=None, log=None):
    """os.rename of a file or a folder; on Windows, where it never replaces `target`, retried while another program
    holds `source` (or a file in it) open, then InUse."""
    if not WINDOWS:
        os.rename(source, target)
        return
    _retried("move", source, lambda: os.rename(source, target), until, log)


def delete_tree(path, until=None, log=None, aside=None):
    """shutil.rmtree. With `aside` (on Windows unless told otherwise) the tree is first moved aside, beside it, to
    REMOVING<name>-<hex>, so that a refusal (InUse) deletes nothing; then the moved tree is deleted, and what a held
    file keeps of it is returned: the remainder's path, or None when all of it is gone. A remainder is deleted
    where it is. Without `aside`, the plain rmtree, which raises at the first refusal."""
    import secrets
    import shutil
    from pathlib import Path
    path = Path(path)
    if not (WINDOWS if aside is None else aside):
        shutil.rmtree(path)
        return None
    gone = path
    if not path.name.startswith(REMOVING):
        gone = path.with_name(f"{REMOVING}{path.name}-{secrets.token_hex(3)}")
        move_aside(path, gone, until, log)
    shutil.rmtree(gone, ignore_errors=True)
    return gone if os.path.lexists(gone) else None


def replace(source, target, until=None, log=None):
    """os.replace for the store. On Windows it is a rename with POSIX semantics, which succeeds while
    kaiusap's own readers hold the target (they share deletion). A program outside kaiusap that holds
    it without sharing deletion, such as an editor or a virus scanner, has it refused: the replace is
    retried until `until` (time.monotonic(); REPLACE_RETRY from now by default), each refused
    replace is logged through `log(text)`, and then InUse is raised."""
    if not WINDOWS:
        os.replace(source, target)
        return

    def change():
        code = _rename(source, target)
        if code == _INVALID_PARAMETER:
            # A file system without POSIX renames (FAT): the plain replace.
            os.replace(source, target)
        elif code:
            raise _error(code, target)  # a held-open code is retried by _retried, any other raised as it is
    _retried("replace", target, change, until, log)


TEMP = ".tmp-"  # every temporary file written beside one put in place: .tmp-<pid>-<hex>-<its name>


def write_all(fd, data):
    """Write all of `data` (bytes) to `fd`."""
    while data:
        count = os.write(fd, data)
        if count <= 0:
            raise OSError("short write made no progress")
        data = data[count:]


def sync(fd, warn=None):
    """fsync `fd`. With `warn` (the store's), a failure is its warning; else it is raised."""
    try:
        os.fsync(fd)
    except OSError as exc:
        if warn is None:
            raise
        warn(exc)


def sync_dir(path, warn=None):
    """Sync the folder `path`, where the system syncs folders. With `warn`, a failure, to open it too, is its warning;
    else it is raised."""
    if not syncs_directories():
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError as exc:
        if warn is None:
            raise
        warn(exc)
        return
    try:
        sync(fd, warn)
    finally:
        os.close(fd)


def write_file(path, data, until=None, log=None, mode=None, private=False, only_new=False, warn=None,
               sync_folder=False):
    """Put `data` (bytes) at `path` whole: written to a temporary file beside it (TEMP, this process's id, a random
    part, then its name), synced, then renamed over `path` (`replace`: on Windows retried while another program holds
    `path` open, until `until`, each refusal logged through `log`), or with `only_new` linked to `path`, which raises
    FileExistsError when a file is there. The temporary file is removed whatever happens.
    `mode`: the file's permissions, exactly; by default a new file's (0o666 less the umask). The temporary file is
    created with them, never wider, and set to them exactly after, as the umask may strip some. `private`: on Windows
    an access list naming this user alone, elsewhere 0o600. `warn`: a failed sync, or a temporary file that can't be
    removed, is its warning (the store's); else a failed sync is raised. `sync_folder`: the folder is synced after."""
    folder, name = os.path.split(os.fspath(path))
    temp = os.path.join(folder, f"{TEMP}{os.getpid()}-{os.urandom(3).hex()}-{name}")
    if private and WINDOWS:
        fd = _private(temp)
    else:
        created = 0o600 if private else 0o666 if mode is None else mode
        fd = open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | BINARY, created)
    try:
        try:
            write_all(fd, data)
            sync(fd, warn)
        finally:
            os.close(fd)
        if mode is not None:
            os.chmod(temp, mode)
        if only_new:
            os.link(temp, path)
        else:
            replace(temp, path, until, log)
        if sync_folder:
            sync_dir(folder or ".", warn)
    finally:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass
        except OSError as exc:  # left for a sweep: it holds nothing anyone reads
            if warn is not None:
                warn(exc)


def discard(path):
    """Delete a temporary file of our own, if it is there; a failure leaves it, as it holds nothing anyone reads and
    the error that matters is the caller's."""
    try:
        delete(path, missing_ok=True)
    except OSError:
        pass


def _note(log, text):
    if log:
        log(text)


def pread(fd, size, offset):
    """Up to `size` bytes at `offset`; the file's position is left where it was."""
    if not WINDOWS:
        return os.pread(fd, size, offset)
    here = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, offset, os.SEEK_SET)
        chunks = []
        while size > 0:
            chunk = os.read(fd, size)
            if not chunk:
                break
            chunks.append(chunk)
            size -= len(chunk)
        return b"".join(chunks)
    finally:
        os.lseek(fd, here, os.SEEK_SET)


def syncs_directories():
    """Whether a directory can be opened and flushed so a new name in it is durable. Windows opens no
    directory as a file; NTFS journals the names in it."""
    return not WINDOWS


# ----- the hook's hard-deadline timer -------------------------------------------------------------------
# macOS/Linux: SIGALRM from setitimer, blocked while a file is replaced. Windows has neither, so a
# thread raises TIMER_SIGNAL in the process when the time is up; the handler then runs in the main
# thread, which wakes it from a sleep. While held, the handler only notes it and raises on release.

_timer = None  # Windows: the lock the timer thread waits on; released to cancel it
_held = 0
_pending = None


def arm(seconds, expired):
    """Call `expired()` in the main thread after `seconds`: it raises to stop the hook."""
    global _timer, _pending
    if not WINDOWS:
        signal.signal(signal.SIGALRM, lambda signum, frame: expired())
        signal.setitimer(signal.ITIMER_REAL, max(.000001, seconds))
        return
    import _thread  # not threading: a hook's commit must not import it
    _pending = None
    cancel = _thread.allocate_lock()
    cancel.acquire()

    def handler(signum, frame):
        global _pending
        if _timer is not cancel:
            return
        if _held:
            _pending = expired
            return
        expired()

    def wait():
        if not cancel.acquire(timeout=max(.000001, seconds)) and _timer is cancel:
            signal.raise_signal(TIMER_SIGNAL)

    signal.signal(TIMER_SIGNAL, handler)
    _timer = cancel
    _thread.start_new_thread(wait, ())


def disarm():
    """Stop the timer; an expiry not yet handled is dropped."""
    global _timer, _pending
    if not WINDOWS:
        signal.setitimer(signal.ITIMER_REAL, 0)
        return
    cancel, _timer, _pending = _timer, None, None
    if cancel is not None:
        cancel.release()


@contextmanager
def held():
    """No timer expiry interrupts the block; one that comes during it is handled after it."""
    global _held, _pending
    if not WINDOWS:
        blocked = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
        try:
            yield
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, blocked)
        return
    _held += 1
    try:
        yield
    finally:
        _held -= 1
        if not _held and _pending is not None:
            expired, _pending = _pending, None
            expired()


# ----- process facts on Windows ---------------------------------------------------------------------------
# macOS and Linux read these with ps (and Linux's /proc); Windows has no ps, so they come from its own calls:
# a process snapshot for parents, the process's creation time, and its command line.

_STILL_ACTIVE = 259
_QUERY_LIMITED = 0x1000
_SNAPSHOT_PROCESSES = 0x2
_COMMAND_LINE_INFORMATION = 60
_LENGTH_MISMATCH = 0xC0000004
_EPOCH_DIFFERENCE = 11644473600  # seconds from 1601-01-01, where Windows times start, to 1970-01-01


def _process_api():
    """kernel32's and ntdll's process calls, typed once."""
    global _ntdll
    if _ntdll is None:
        class Entry(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]
        k = _kernel32
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        for name in ("Process32FirstW", "Process32NextW"):
            getattr(k, name).argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
            getattr(k, name).restype = wintypes.BOOL
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.GetExitCodeProcess.restype = wintypes.BOOL
        times = ctypes.POINTER(ctypes.c_ulonglong)
        k.GetProcessTimes.argtypes = [wintypes.HANDLE, times, times, times, times]
        k.GetProcessTimes.restype = wintypes.BOOL
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.ULONG,
                                                    ctypes.POINTER(wintypes.ULONG)]
        ntdll.NtQueryInformationProcess.restype = ctypes.c_ulong
        _ntdll = (ntdll, Entry)
    return _ntdll


_ntdll = None


def processes():
    """Windows: {pid: (parent pid, executable name)} for every process, from one snapshot; None when the
    snapshot can't be taken. A parent pid may name a process that has since ended, or a newer one."""
    _, Entry = _process_api()
    snapshot = _kernel32.CreateToolhelp32Snapshot(_SNAPSHOT_PROCESSES, 0)
    if snapshot == _INVALID_HANDLE or snapshot is None:
        return None
    try:
        table, entry = {}, Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        found = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            found = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return table
    finally:
        _kernel32.CloseHandle(snapshot)


@contextmanager
def _opened(pid):
    """A query handle to the running process `pid`, or None when it has ended or can't be opened."""
    _process_api()
    handle = _kernel32.OpenProcess(_QUERY_LIMITED, False, pid) if type(pid) is int and pid > 0 else None
    try:
        code = wintypes.DWORD()
        running = handle and _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == _STILL_ACTIVE
        yield handle if running else None
    finally:
        if handle:
            _kernel32.CloseHandle(handle)


def process_started(pid):
    """Windows: the running process's creation time, cut to the second, as UTC ("...Z"); None when it has
    ended or can't be opened."""
    from datetime import datetime, timezone
    with _opened(pid) as handle:
        if not handle:
            return None
        created, other = ctypes.c_ulonglong(), ctypes.c_ulonglong()
        if not _kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(other), ctypes.byref(other),
                                         ctypes.byref(other)):
            return None
    seconds = created.value // 10_000_000 - _EPOCH_DIFFERENCE
    return utc_text(datetime.fromtimestamp(seconds, timezone.utc))


def process_command(pid):
    """Windows: the running process's command line, or None when it has ended or can't be read."""
    ntdll, _ = _process_api()
    with _opened(pid) as handle:
        if not handle:
            return None
        size = wintypes.ULONG()
        ntdll.NtQueryInformationProcess(handle, _COMMAND_LINE_INFORMATION, None, 0, ctypes.byref(size))
        if not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if ntdll.NtQueryInformationProcess(handle, _COMMAND_LINE_INFORMATION, buffer, size, ctypes.byref(size)):
            return None
    # The buffer starts with a UNICODE_STRING (two lengths in bytes, then a pointer into the buffer).
    length = ctypes.c_ushort.from_buffer(buffer).value
    pointer = ctypes.c_void_p.from_buffer(buffer, ctypes.sizeof(ctypes.c_void_p)).value
    return ctypes.wstring_at(pointer, length // 2) if pointer else ""


_SNAPSHOT_MODULES = 0x8 | 0x10  # TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32: 64- and 32-bit modules
_ACCESS_DENIED = 5
# ERROR_NOACCESS: what Windows' isolated security process (LsaIso.exe, Credential Guard) returns to an elevated
# caller asking for its modules. Taken as access denied: the process is then known by its program's path alone.
_NO_ACCESS = 998
_BAD_LENGTH = 24  # the process's module list changed while it was read: Microsoft's advice is to try again
_GONE = 87  # ERROR_INVALID_PARAMETER: no such process, as it has ended
_SNAPSHOT_TRIES = 5
_modules = None


def _module_api():
    """kernel32's module-snapshot calls and the image-name query, typed once."""
    global _modules
    if _modules is None:
        _process_api()

        class Module(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("th32ModuleID", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("GlblcntUsage", wintypes.DWORD),
                        ("ProccntUsage", wintypes.DWORD), ("modBaseAddr", ctypes.c_void_p),
                        ("modBaseSize", wintypes.DWORD), ("hModule", wintypes.HMODULE),
                        ("szModule", wintypes.WCHAR * 256), ("szExePath", wintypes.WCHAR * 260)]
        for name in ("Module32FirstW", "Module32NextW"):
            getattr(_kernel32, name).argtypes = [wintypes.HANDLE, ctypes.POINTER(Module)]
            getattr(_kernel32, name).restype = wintypes.BOOL
        _kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                         ctypes.POINTER(wintypes.DWORD)]
        _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        _modules = Module
    return _modules


def program_path(pid):
    """The full path of the running process's program, asked with the least access there is; None when refused."""
    with _opened(pid) as handle:
        if not handle:
            return None
        size = wintypes.DWORD(32768)
        path = ctypes.create_unicode_buffer(size.value)
        return path.value if _kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)) else None


def processes_using(folders):
    """{folder: [(pid, name)]}: for each of `folders`, the running processes whose program or a loaded module (a DLL,
    a .pyd) is inside it, read from a module snapshot of each process; none on macOS and Linux. A file may stand for
    a folder: then a process whose program or module is that file is named. A process whose
    modules can't be read is still named when its program is inside a folder, as a program the same user started as
    administrator refuses an unelevated snapshot; one whose program can't be read either is skipped, as is one that
    has ended. Raises OSError when it can't tell: no process list, or modules refused for any other reason."""
    folders = list(folders)
    found = {folder: [] for folder in folders}
    if not WINDOWS or not folders:
        return found
    inside = [(folder, os.path.normcase(os.path.abspath(folder)).rstrip("\\")) for folder in folders]

    def note(pid, name, path):
        path = os.path.normcase(path)
        for folder, where in inside:
            if (path == where or path.startswith(where + "\\")) and (pid, name) not in found[folder]:
                found[folder].append((pid, name))

    table = processes()
    if table is None:
        raise OSError("the list of processes can't be taken")
    Module = _module_api()
    for pid, (_, name) in table.items():
        if pid == 0:  # the idle process; asking for pid 0 would read this one
            continue
        for _ in range(_SNAPSHOT_TRIES):
            snapshot = _kernel32.CreateToolhelp32Snapshot(_SNAPSHOT_MODULES, pid)
            code = 0 if snapshot not in (_INVALID_HANDLE, None) else ctypes.get_last_error()
            if code != _BAD_LENGTH:
                break
        if code == _GONE:
            continue
        if code in (_ACCESS_DENIED, _NO_ACCESS):
            program = program_path(pid)
            if program:
                note(pid, name, program)
            continue
        if code:
            raise OSError(code, f"the modules of process {pid} ({name}) can't be read")
        try:
            entry = Module()
            entry.dwSize = ctypes.sizeof(Module)
            more = _kernel32.Module32FirstW(snapshot, ctypes.byref(entry))
            while more:
                note(pid, name, entry.szExePath)
                more = _kernel32.Module32NextW(snapshot, ctypes.byref(entry))
        finally:
            _kernel32.CloseHandle(snapshot)
    return found


# ----- the programs kaiusap starts -----------------------------------------------------------------------
# On Windows a program outlives the one that started it. A job ends the programs Python starts when Python
# ends, however it ends: its one handle closes then. What such a program starts is never in the job: a
# service started on purpose stays.

def which(name, path, windows=WINDOWS):
    """The program `name` as found on `path`, or None: `windows_which` on Windows (`windows`: the real platform unless
    a caller, such as a test, says otherwise); elsewhere shutil.which, which looks only on `path`."""
    if not windows:
        import shutil
        return shutil.which(name, path=path)
    return windows_which(name, path)


def short(path, home, windows=WINDOWS):
    """`path` for display, with the home folder `home` as `~`: home itself is `~`, a path under it `~` and the rest
    as it is, anything else whole. A `home` given with a trailing separator matches the same. On Windows (`windows`:
    the real system unless a caller, such as a test, says otherwise) case doesn't matter."""
    text, home = str(path), str(home)
    root = home.rstrip(os.sep) or home
    same = (lambda a, b: a.lower() == b.lower()) if windows else (lambda a, b: a == b)
    if same(text, root) or same(text[:len(root) + 1], root + os.sep):
        return "~" + text[len(root):]
    return text


def shell_path(path, home, windows=WINDOWS):
    """`path` as it goes into a command the user pastes into a shell: under the home folder `home` as `~/...` (as
    `short` gives it) when the shell takes that as it is, else quoted whole, since a quoted `~` isn't expanded."""
    import re
    import shlex
    text = str(path)
    display = short(text, home, windows)
    return display if re.fullmatch(r"[\w@%+=:,./~-]+", display) else shlex.quote(text)


def windows_which(name, path):
    """A program as Windows finds it on `path`, but never in the current folder: in each folder of `path` in turn,
    name.exe, then name.cmd (npm installs its programs as .cmd files). Python's shutil.which, and Windows itself, look
    in the current folder first, so a program left in whatever folder a session runs in would be started; a folder in
    `path` that isn't absolute would be taken from the current folder too, so it is skipped."""
    if os.path.dirname(name):
        return name if os.path.isfile(name) else None
    names = [name] if os.path.splitext(name)[1].lower() in {".exe", ".cmd"} else [name + ".exe", name + ".cmd"]
    for folder in (path or "").split(os.pathsep):
        folder = folder.strip('"')
        if not os.path.isabs(folder):
            continue
        for candidate in names:
            found = os.path.join(folder, candidate)
            if os.path.isfile(found):
                return found
    return None


def cmd_line(program, args):
    """The command line that runs a .cmd file with exactly `args`. Windows starts a .cmd through cmd.exe, which reads
    the whole line as commands: every argument is quoted, so & | < > ^ ( ) are plain text, delayed expansion (!) is
    off, and each % is followed by an expansion of nothing, so no %NAME% is expanded. Backslashes that end an
    argument are doubled for the program the .cmd starts. A quote or a line break can't be passed safely at all, so
    it is refused with ValueError."""
    shell = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "cmd.exe")
    quoted = []
    for arg in [program, *args]:
        if any(c in arg for c in '"\r\n\0'):
            raise ValueError(f"{arg!r} can't be passed to {os.path.basename(program)}: a .cmd can't take a quote or a "
                             "line break")
        # The program behind it reads its arguments as Windows programs do, where backslashes before a quote escape it.
        trailing = len(arg) - len(arg.rstrip('\\'))
        quoted.append('"' + arg.replace("%", "%%cd:~,%") + '\\' * trailing + '"')
    return f'"{shell}" /d /v:off /s /c "{" ".join(quoted)}"'


def command(program, args):
    """What to start for `program` with `args`: for a .cmd on Windows, the quoted command line (`cmd_line`);
    otherwise the list, which Python quotes for the program itself."""
    if WINDOWS and program.lower().endswith(".cmd"):
        return cmd_line(program, list(args))
    return [program, *args]


_KILL_ON_JOB_CLOSE, _SILENT_BREAKAWAY_OK = 0x2000, 0x1000
_tools = None  # the job, or False when Windows refuses it


def _job():
    """Windows: the job for the programs this process starts, made once. This process isn't in it."""
    global _tools
    if _tools is None:
        k = _kernel32
        k.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k.SetInformationJobObject.restype = wintypes.BOOL
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.AssignProcessToJobObject.restype = wintypes.BOOL
        job = k.CreateJobObjectW(None, None)
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, with only its flags.
        limits = (ctypes.c_ulonglong * 18)()
        limits[2] = _KILL_ON_JOB_CLOSE | _SILENT_BREAKAWAY_OK
        if job and not k.SetInformationJobObject(job, 9, limits, ctypes.sizeof(limits)):
            k.CloseHandle(job)
            job = None
        _tools = job or False
    return _tools


def run_command(argv, limit, env=None, cwd=None, own_group=False, with_errors=False, errors="strict"):
    """Run a program that mustn't outlive this process (`run`) and wait for it: (exit code, its output). Raises
    TimeoutExpired or OSError; on Windows also ValueError, for an argument a .cmd launcher can't take.
    `own_group`: in a session of its own (on Windows, a process group of its own), which a Ctrl-C at the terminal
    doesn't reach. `with_errors`: its stderr follows the output when it failed.
    On Windows the program is found on the PATH only, never in the current folder (`which`); a .cmd launcher, as npm
    installs claude and codex, gets its arguments quoted (`command`), so cmd.exe reads none of them as commands; and
    the output is read as UTF-8, whatever the code page, with `errors` as bytes.decode takes it. cmd.exe writes its
    own messages to stderr in another code page, so stderr is decoded with replacements."""
    import subprocess
    options = {"capture_output": True, "timeout": limit, "env": env, "cwd": cwd, "stdin": subprocess.DEVNULL}
    if own_group and WINDOWS:
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    elif own_group:
        options["start_new_session"] = True
    if WINDOWS:
        program = which(argv[0], (os.environ if env is None else env).get("PATH"))
        if program is None:
            raise FileNotFoundError(f"{argv[0]} isn't on the PATH")
        completed = run(command(program, argv[1:]), **options)
        out = completed.stdout.decode("utf-8", errors).replace("\r\n", "\n").replace("\r", "\n")
        err = completed.stderr.decode("utf-8", "replace").replace("\r\n", "\n") if with_errors else ""
    else:
        completed = run(argv, text=True, **options)
        out, err = completed.stdout, (completed.stderr if with_errors else "")
    return completed.returncode, out if completed.returncode == 0 else out + err


def popen(argv, **options):
    """subprocess.Popen for a program that mustn't outlive this process. On Windows it is put in the job as
    soon as it has started; when Windows refuses that, it may outlive this process."""
    import subprocess
    job = WINDOWS and _job()
    process = subprocess.Popen(argv, **options)
    if job:
        _kernel32.AssignProcessToJobObject(job, int(process._handle))
    return process


def run(argv, **options):
    """subprocess.run for a program that mustn't outlive this process (`popen`)."""
    import subprocess
    if not WINDOWS:
        return subprocess.run(argv, **options)
    given, timeout = options.pop("input", None), options.pop("timeout", None)
    captures = options.pop("capture_output", False)
    if given is not None and options.get("stdin") is not None:
        raise ValueError("stdin and input arguments may not both be used.")
    if captures and (options.get("stdout") is not None or options.get("stderr") is not None):
        raise ValueError("stdout and stderr arguments may not be used with capture_output.")
    if given is not None:
        options["stdin"] = subprocess.PIPE
    if captures:
        options["stdout"] = options["stderr"] = subprocess.PIPE
    text, newlines, encoding, errors = (options.pop(name, None) for name in
                                        ("text", "universal_newlines", "encoding", "errors"))
    if text is not None and newlines is not None and bool(text) != bool(newlines):
        raise subprocess.SubprocessError("Cannot disambiguate when both text and universal_newlines are supplied but "
                                         "different. Pass one or the other.")
    as_text = {"encoding": encoding, "errors": errors} if text or newlines or encoding or errors else None
    process = popen(argv, **options)
    try:
        data = [bytearray() if pipe else None for pipe in (process.stdout, process.stderr)]
        try:
            _exchange(process, _encoded(given, as_text) if given else b"", data, timeout)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.wait()
            for pipe, into in zip((process.stdout, process.stderr), data):
                if pipe:
                    _read(pipe, into)  # what it wrote before it ended
            exc.stdout, exc.stderr = (_decoded(part, as_text and {**as_text, "errors": errors or "replace"}) for part in data)
            raise
        return subprocess.CompletedProcess(process.args, process.returncode, *(_decoded(part, as_text) for part in data))
    except BaseException:
        process.kill()
        process.wait()
        raise
    finally:
        for pipe in (process.stdin, process.stdout, process.stderr):
            if pipe:
                pipe.close()


def _exchange(process, left, data, timeout):
    """Write `left` to a program, read its output into `data` to the end, and wait for it, all within `timeout`.
    Windows: subprocess's own way has a thread for each pipe, waiting in a read that only the last program to
    hold the pipe's other end can finish. That may be one this program started, which stays when it is ended.
    Here nothing waits in a read or a write, so the limit holds, and a pipe can be closed at any time."""
    import _winapi
    import subprocess
    end = None if timeout is None else time.monotonic() + timeout
    left = memoryview(left)
    if process.stdin:
        _winapi.SetNamedPipeHandleState(msvcrt.get_osfhandle(process.stdin.fileno()), _PIPE_NOWAIT, None, None)
    unread = [(pipe, into) for pipe, into in zip((process.stdout, process.stderr), data) if pipe]
    idle = 0
    while unread or process.stdin and not process.stdin.closed:
        moved = 0
        if process.stdin and not process.stdin.closed:
            wrote = _write(process.stdin, left[:_PIPE_SIZE]) if left else None
            if wrote is None:
                process.stdin.close()
            else:
                left, moved = left[wrote:], wrote
        for item in list(unread):
            got = _read(*item)
            if got is None:
                unread.remove(item)
            moved += got or 0
        if end is not None and time.monotonic() >= end:
            raise subprocess.TimeoutExpired(process.args, timeout)
        idle = 0 if moved else idle + 1
        if idle > 20:  # at first only let others run; then ever longer waits, to 1/64 s
            time.sleep(min(.0005 * 2 ** min(idle // 20, 5), 1 / 64))
        elif idle:
            time.sleep(0)
    try:
        process.wait(None if end is None else max(0, end - time.monotonic()))
    except subprocess.TimeoutExpired as exc:
        exc.timeout = timeout
        raise


_PIPE_NOWAIT, _PIPE_SIZE = 1, 4096


def _read(pipe, into):
    """Add what a pipe holds now to `into`, without waiting for more: how much that was, None at its end."""
    import _winapi
    handle = msvcrt.get_osfhandle(pipe.fileno())
    try:
        count = _winapi.PeekNamedPipe(handle, 0)[0]
        if count:
            into += _winapi.ReadFile(handle, count)[0]
        return count
    except BrokenPipeError:
        return None


def _write(pipe, part):
    """Write what a PIPE_NOWAIT pipe takes of `part` now: how much that was, None when nobody reads it any more."""
    import _winapi
    try:
        return _winapi.WriteFile(msvcrt.get_osfhandle(pipe.fileno()), part)[0]
    except BrokenPipeError:
        return None


def _encoded(text, as_text):
    if not as_text:
        return text
    import io
    raw = io.BytesIO()
    with io.TextIOWrapper(raw, write_through=True, **as_text) as writer:
        writer.write(text)
        return raw.getvalue()


def _decoded(data, as_text):
    if data is None or not as_text:
        return data if data is None else bytes(data)
    import io
    return io.TextIOWrapper(io.BytesIO(data), **as_text).read()


# ----- the wall clock ---------------------------------------------------------------------------------------
# Python 3.12's clock on Windows moves in steps of about 15.6 ms, so two store records written close together
# would share a time, and the native part's clock is precise; Windows' precise clock is read instead.

def wall():
    """Seconds since 1970, to the microsecond."""
    if not WINDOWS:
        return time.time()
    return _precise() / 10_000_000 - _EPOCH_DIFFERENCE


def utcnow():
    """The time now as an aware UTC datetime, to the microsecond."""
    from datetime import datetime, timedelta, timezone
    if not WINDOWS:
        return datetime.now(timezone.utc)
    return datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=_precise() // 10)


def as_utc(moment):
    """`moment`, read as UTC when it carries no zone."""
    from datetime import timezone
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def utc_text(moment, timespec="seconds"):
    """`moment` as the store writes a time: ISO 8601 in UTC, ending in Z (`timespec` as datetime.isoformat takes it).
    A `moment` with no zone is this machine's local time."""
    from datetime import timezone
    return moment.astimezone(timezone.utc).isoformat(timespec=timespec).replace("+00:00", "Z")


def local(at, format="%Y-%m-%d %H:%M"):
    """A stored time (ISO 8601 text) as this machine's local time, in `format`. ValueError or TypeError when `at`
    isn't one."""
    from datetime import datetime
    return datetime.fromisoformat(at).astimezone().strftime(format)


def local_stamp(moment):
    """`moment` as `yymmddhhmmss`, this machine's local time to the second, as backups and retired handles are
    named. A `moment` with no zone is local time already."""
    return moment.astimezone().strftime("%y%m%d%H%M%S")


def _precise():
    """Windows: 100 ns steps since 1601."""
    value = ctypes.c_ulonglong()
    _kernel32.GetSystemTimePreciseAsFileTime(ctypes.byref(value))
    return value.value


# ----- secrets and inboxes on Windows ---------------------------------------------------------------------
# A Claude session's inbox on Windows is a named pipe that takes a frame only after an auth line with the
# session's token. The token is kept encrypted for the user's account (DPAPI), in a file only the user
# can open.

_ENTROPY = b"kaiusap inbox tokens"
_UI_FORBIDDEN = 1
_api = None


def _secrets_api():
    """crypt32's and advapi32's calls, typed once: (crypt32, advapi32, the DATA_BLOB type)."""
    global _api
    if _api is None:
        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        for name in ("CryptProtectData", "CryptUnprotectData"):
            getattr(crypt32, name).argtypes = [ctypes.POINTER(Blob), wintypes.LPVOID, ctypes.POINTER(Blob),
                                               wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(Blob)]
            getattr(crypt32, name).restype = wintypes.BOOL
        _kernel32.LocalFree.argtypes = [wintypes.LPVOID]
        _kernel32.LocalFree.restype = wintypes.LPVOID
        _kernel32.GetCurrentProcess.argtypes = []
        _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
                                                 ctypes.POINTER(wintypes.DWORD)]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.ConvertSidToStringSidW.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), wintypes.LPVOID]
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
        _api = (crypt32, advapi32, Blob)
    return _api


def _crypt(name, data):
    crypt32, _, Blob = _secrets_api()
    keep = []

    def blob(value):
        buffer = ctypes.create_string_buffer(value, len(value))
        keep.append(buffer)
        return Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    source, entropy, out = blob(data), blob(_ENTROPY), Blob()
    if not getattr(crypt32, name)(ctypes.byref(source), None, ctypes.byref(entropy), None, None, _UI_FORBIDDEN,
                                  ctypes.byref(out)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _kernel32.LocalFree(ctypes.cast(out.pbData, wintypes.LPVOID))


def protect(data):
    """Windows: `data` encrypted so only this user's account, on this machine, can decrypt it."""
    return _crypt("CryptProtectData", data)


def unprotect(data):
    """Windows: what `protect` encrypted; OSError when it isn't this user's, or is damaged."""
    return _crypt("CryptUnprotectData", data)


def _user_sid():
    _, advapi32, _ = _secrets_api()
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), 0x8, ctypes.byref(token)):  # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        text = wintypes.LPWSTR()
        sid = ctypes.c_void_p.from_buffer(buffer).value  # TOKEN_USER starts with the SID's address
        if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value
        finally:
            _kernel32.LocalFree(ctypes.cast(text, wintypes.LPVOID))
    finally:
        _kernel32.CloseHandle(token)


def _private(path):
    """Windows: a new file at `path`, open for writing, whose access list names this user alone (no inherited
    entries, so not Administrators or SYSTEM); its descriptor. A rename keeps the access list."""
    class Security(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", wintypes.LPVOID),
                    ("bInheritHandle", wintypes.BOOL)]
    _, advapi32, _ = _secrets_api()
    sid = _user_sid()
    descriptor = wintypes.LPVOID()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            f"O:{sid}D:P(A;;FA;;;{sid})", 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        security = Security(ctypes.sizeof(Security), descriptor.value, False)
        handle = _create(path, _GENERIC_WRITE, _CREATE_NEW, ctypes.byref(security))
    finally:
        _kernel32.LocalFree(descriptor)
    return msvcrt.open_osfhandle(handle, 0)


def is_pipe(path):
    """Whether `path` names a Windows named pipe, as a Claude session's inbox on Windows does."""
    return WINDOWS and isinstance(path, str) and path.startswith("\\\\.\\pipe\\")


def pipe_exists(path):
    """Windows: whether a named pipe `path` is there, without connecting to it (a connection would reach the
    session's inbox): a wait of 1 ms says so, as a free pipe or a busy one."""
    import _winapi
    try:
        _winapi.WaitNamedPipe(path, 1)
        return True
    except OSError as exc:
        return exc.winerror not in (2, 3, 123, 161)  # not found, no such path, a bad name


def pipe_send(path, lines, connect, write, sent):
    """Windows: write `lines` (a list of bytes) to the named pipe `path` and close it. The connection
    waits up to `connect` seconds for a free pipe; each write, and the flush that waits until the other
    end has read everything, up to the time `write()` gives, which raises TimeoutError when none is left.
    sent[0] counts the bytes of the last line written, so a caller can tell a failure before any of it
    from one after part of it. FileNotFoundError when no such pipe exists."""
    import _winapi
    end = time.monotonic() + connect
    while True:
        try:
            handle = _winapi.CreateFile(path, _GENERIC_WRITE | _GENERIC_READ, 0, 0, _OPEN_EXISTING,
                                        0x40000000, 0)  # FILE_FLAG_OVERLAPPED
            break
        except OSError as exc:
            if exc.winerror != _winapi.ERROR_PIPE_BUSY:
                raise
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError("the inbox pipe stayed busy") from None
            _winapi.WaitNamedPipe(path, max(1, int(left * 1000)))
    try:
        for index, line in enumerate(lines):
            last = index == len(lines) - 1
            done = 0
            while done < len(line):
                overlapped, error = _winapi.WriteFile(handle, line[done:], overlapped=True)
                if error == 997:  # ERROR_IO_PENDING
                    if _winapi.WaitForSingleObject(overlapped.event, max(0, int(write() * 1000))) != 0:
                        overlapped.cancel()
                        try:
                            overlapped.GetOverlappedResult(True)
                        except OSError:
                            pass
                        raise TimeoutError("the inbox pipe didn't take the line in time")
                count, _ = overlapped.GetOverlappedResult(True)
                if count <= 0:
                    raise OSError("inbox closed while writing")
                done += count
                if last:
                    sent[0] += count
        write()
    finally:
        _winapi.CloseHandle(handle)
