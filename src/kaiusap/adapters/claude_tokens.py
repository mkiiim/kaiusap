"""Claude's inbox tokens on Windows.

A Claude session's inbox there is a named pipe that takes a frame only after an auth line carrying the
session's CLAUDE_CODE_MESSAGING_TOKEN, which only the session's own processes are given. The start hook keeps
it here for the senders: one file, `sessions/claude/inbox-tokens`, holding nothing but the tokens, encrypted
for the user's account (DPAPI) and with an access list naming the user alone. A token goes when its session's
process has ended, or the process has started another session; uninstalling deletes the file. No command,
log or message shows a token: the errors here name the file, never what is in it.
"""
import json

from .. import system
from ..errors import Error

LOCK = "sessions/claude/inbox-tokens.lock"


def path(store):
    return store.adapter_dir("claude") / "inbox-tokens"


def running(entry):
    """Whether the entry's process still runs: the same pid, started at the same second."""
    return system.process_started(entry.get("pid")) == entry.get("process_started_at")


def _read(store):
    try:
        data = system.read_bytes(path(store))
    except FileNotFoundError:
        return {}
    try:
        tokens = json.loads(system.unprotect(data))["tokens"]
        if not isinstance(tokens, dict) or not all(isinstance(e, dict) for e in tokens.values()):
            raise ValueError("not a token table")
        return tokens
    except (OSError, ValueError, KeyError, TypeError) as exc:
        store.log(f"Claude inbox tokens unreadable ({type(exc).__name__}); kaiusap starts the file again")
        return {}


def keep(store, session_id, pid, started, socket, token, deadline=None):
    """Record the session's token, under the file's lock, dropping the tokens of ended processes and any
    other session of the same process."""
    with store.locked(LOCK, deadline):
        tokens = {sid: entry for sid, entry in _read(store).items()
                  if sid != session_id and (entry.get("pid"), entry.get("process_started_at")) != (pid, started)
                  and running(entry)}
        tokens[session_id] = {"pid": pid, "process_started_at": started, "socket": socket, "token": token}
        system.write_file(path(store), system.protect(json.dumps({"tokens": tokens}).encode()), store.until, store.log,
                          private=True)


def token(store, session_id, socket):
    """The session's token for the inbox `socket`, while its process runs; else None. Tokens of ended
    processes found on the way are removed."""
    tokens = _read(store)
    ended = [sid for sid, entry in tokens.items() if not running(entry)]
    if ended:
        prune(store)
    entry = tokens.get(session_id)
    if entry and session_id not in ended and entry.get("socket") == socket and isinstance(entry.get("token"), str):
        return entry["token"]
    return None


def prune(store):
    """Remove the tokens of ended processes, under the file's lock; a failure is logged and left for later."""
    try:
        with store.locked(LOCK):
            tokens = _read(store)
            kept = {sid: entry for sid, entry in tokens.items() if running(entry)}
            if kept != tokens:
                system.write_file(path(store), system.protect(json.dumps({"tokens": kept}).encode()), store.until,
                                  store.log, private=True)
    except (OSError, TimeoutError, Error) as exc:  # Error: a newer store refuses writes
        store.log(f"Claude inbox tokens of ended sessions not removed: {type(exc).__name__}")
