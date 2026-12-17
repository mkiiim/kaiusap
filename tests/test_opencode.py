"""OpenCode's behaviour checklist: scenarios from the OpenCode adapter's rules,
each through the public surface only: `kaiusap hook opencode <event>` with the plugin's inputs, the verbs
(CLI and MCP), the store's records and the hook's output."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading

import pytest

from kaiusap.adapters import SPAWNED_AGENT_TEXT
from kaiusap.mcp import call
from kaiusap.model import handles
from kaiusap.notice import SESSION_LINE, notice
from kaiusap.store import Store
from skips import no_opencode  # noqa: E402
from fake_program import fake_program  # noqa: E402

pytestmark = no_opencode

ROOT = "ses_aaaaaaaaaaaaaaaaaaaaaaaaaaaa"
NEXT = "ses_bbbbbbbbbbbbbbbbbbbbbbbbbbbb"
CHILD = "ses_cccccccccccccccccccccccccccc"
OTHER_PID = 4343
DEFAULT_TITLE = "New session - 2026-11-10T16:23:58.123Z"


def lstart(delta):
    return (datetime.now().astimezone() + timedelta(seconds=delta)).strftime("%a %b %d %H:%M:%S %Y")


class Plugin:
    """A fake of the plugin's socket: one request line per connection, one answer line. `touched` are
    the sessions this process has seen; `refuse` makes a notice answer `refused`; `activity` is the answer to an
    `activity` line and `tasks` to a `tasks` line, by default an older plugin's `unknown_request`."""

    def __init__(self, path, touched, title=None):
        self.path, self.touched, self.title, self.refuse = path, set(touched), title, None
        self.activity = self.tasks = {"ok": False, "code": "unknown_request"}
        self.requests = []
        Path(path).unlink(missing_ok=True)
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen()
        threading.Thread(target=self.serve, daemon=True).start()

    def answer(self, request):
        if request.get("session_id") not in self.touched:
            return {"ok": False, "code": "not_live"}
        if request["type"] == "notice" and self.refuse:
            return {"ok": False, "code": "refused", "message": self.refuse}
        if request["type"] == "activity":
            return self.activity
        if request["type"] == "tasks":
            return self.tasks
        if request["type"] == "rename":
            self.title = request["name"]
        if request["type"] == "session":
            return {"ok": True, "root": ROOT if request["session_id"] == CHILD else request["session_id"],
                    "parent_id": ROOT if request["session_id"] == CHILD else None, "title": self.title}
        return {"ok": True}

    def serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                data = b""
                while b"\n" not in data and (chunk := connection.recv(8192)):
                    data += chunk
                request = json.loads(data.split(b"\n", 1)[0])
                self.requests.append(request)
                connection.sendall((json.dumps(self.answer(request)) + "\n").encode())

    def close(self):
        self.server.close()
        Path(self.path).unlink(missing_ok=True)


class Machine:
    """One `opencode` process (pid `pid`, started 60 s ago) with its plugin's socket, and a fake `ps` on PATH.
    The process is this test's parent, so an MCP call made here has it as its nearest ancestor."""

    def __init__(self, tmp_path):
        self.home = Path(os.environ["KAIUSAP_HOME"])
        self.bin = Path(os.environ["PATH"].split(os.pathsep)[0])
        self.store = Store(self.home)
        self.pid = os.getppid()
        self.started = lstart(-60)
        self.dir = tempfile.mkdtemp(prefix="kai-oc-")
        self.socket = os.path.join(self.dir, f"{self.pid}-0a1b2c3d.sock")
        self.plugin = None
        self.alive = {self.pid: self.started, OTHER_PID: lstart(-30)}
        self.write_ps()

    def write_ps(self):
        alive = {str(pid): started for pid, started in self.alive.items()}
        fake_program(self.bin, "ps", f'''args = sys.argv[1:]
if args == ["-A", "-o", "pid=,ppid="]:
    print("{self.pid} 1")
    print("1 0")
elif "ppid=" in " ".join(args):
    print(1)
elif args and args[-1] in {alive!r}:
    print({alive!r}[args[-1]])
else:
    sys.exit(1)''')

    def serve(self, touched, title=None):
        self.plugin = Plugin(self.socket, touched, title)
        return self.plugin

    def hook(self, event, session=ROOT, agent=None, **extra):
        payload = dict(session_id=session, cwd="/work", pid=self.pid, socket=self.socket, tmux_pane=None, title=DEFAULT_TITLE)
        if agent:
            payload["agent_id"] = agent
        if event == "session.start":
            payload |= dict(parent_id=session if agent else None, created_here=True, roots_started_here=0, prompted_roots=[])
        if event == "chat.message":
            payload |= dict(prompt="Hello")
        payload |= extra
        result = subprocess.run([sys.executable, "-m", "kaiusap", "hook", "opencode", event], input=json.dumps(payload),
                                text=True, capture_output=True, timeout=10, env=os.environ)
        assert result.returncode == 0 and result.stderr == "", result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else None

    def cli(self, *argv, session=ROOT, pid=None):
        env = {**os.environ, "KAIUSAP_OPENCODE_SESSION": session, "OPENCODE_PID": str(pid or self.pid), "PWD": "/work"}
        result = subprocess.run([sys.executable, "-m", "kaiusap", *argv, "--json"], text=True, capture_output=True,
                                timeout=30, env=env)
        return result.returncode, json.loads(result.stdout or result.stderr or "null")

    def starts(self):
        return [r for r in self.store.rows("sessions/starts.jsonl")]

    def prompts(self):
        return [r for r in self.store.rows("sessions/prompts.jsonl")]

    def close(self):
        if self.plugin:
            self.plugin.close()


@pytest.fixture
def machine(tmp_path):
    made = Machine(tmp_path)
    yield made
    made.close()


def told(output):
    return ((output or {}).get("hookSpecificOutput") or {}).get("tell")


# ----- the plugin's hooks ------------------------------------------------------------------------


def test_a_first_prompt_records_the_start_and_gives_the_session_line(machine):
    output = machine.hook("session.start")
    assert told(output).startswith(SESSION_LINE)
    [record] = machine.starts()
    assert list(record) == ["at", "provider", "session_id", "session_key", "source", "cwd", "pid", "process_started_at",
                            "socket", "tmux_pane"]
    assert (record["provider"], record["session_key"], record["source"], record["pid"], record["socket"]) == (
        "opencode", f"opencode:{ROOT}", "startup", machine.pid, machine.socket)
    assert record["process_started_at"].endswith("Z")


@pytest.mark.parametrize("facts,source", [
    ({"created_here": False}, "resume"),
    ({"roots_started_here": 2}, "clear"),
    ({"title": "alpha (fork #3)"}, "fork"),
    ({}, "startup"),
])
def test_the_adapter_derives_the_source_from_the_plugins_facts(machine, facts, source):
    machine.hook("session.start", **facts)
    assert [r["source"] for r in machine.starts()] == [source]


def test_a_prompt_writes_a_prompt_record_with_the_pid_and_a_notice_writes_none(machine):
    machine.hook("session.start")
    machine.hook("chat.message")
    [record] = machine.prompts()
    assert list(record) == ["at", "provider", "session_id", "session_key", "source", "cwd", "pid"]
    assert (record["source"], record["pid"], record["cwd"]) == ("prompt", machine.pid, "/work")
    message = {"id": "20261110T120000Z-abcdef", "in_reply_to": None, "reply_needed": False, "subject": "S",
               "from": {"handle": "beta", "provider": "claude"}}
    machine.hook("chat.message", prompt=notice(message))
    assert len(machine.prompts()) == 1


def test_a_child_session_records_a_subagent_start_says_nothing_and_writes_no_prompt(machine):
    assert machine.hook("session.start", agent=CHILD) is None
    [record] = machine.starts()
    assert list(record) == ["at", "provider", "session_id", "session_key", "source", "agent_id", "parent_id", "cwd",
                            "pid", "process_started_at", "socket", "tmux_pane"]
    assert (record["source"], record["session_id"], record["agent_id"], record["parent_id"], record["session_key"]) == (
        "subagent", ROOT, CHILD, ROOT, f"opencode:{ROOT}/{CHILD}")
    assert machine.hook("chat.message", agent=CHILD) is None
    assert machine.prompts() == []


@pytest.mark.parametrize("tool,args", [("kaiusap_send", {"to": "beta"}), ("kaiusap_iam", {"handle": "x"}),
                                       ("bash", {"command": "kaiusap reply abc --body hi"})])
def test_the_screen_refuses_a_childs_acting_call_with_the_spawned_agent_text(machine, tool, args):
    assert machine.hook("tool.execute.before", agent=CHILD, tool=tool, args=args) == {"hookSpecificOutput": {"deny": SPAWNED_AGENT_TEXT}}


@pytest.mark.parametrize("agent,tool,args", [(CHILD, "kaiusap_whoami", {}), (CHILD, "bash", {"command": "ls"}),
                                             (None, "kaiusap_send", {"to": "beta"}),
                                             (CHILD, "bash", {"command": "kaiusap inbox"})])
def test_the_screen_lets_looking_calls_and_root_callers_through(machine, agent, tool, args):
    output = machine.hook("tool.execute.before", agent=agent, tool=tool, args=args)
    assert not (output or {}).get("hookSpecificOutput", {}).get("deny")


def test_unknown_input_keys_are_not_the_plugins(machine):
    assert machine.hook("session.start", surprise=1) is None
    assert machine.starts() == []


# ----- identity: the shell and the identity argument ----------------------------------------------


def test_the_shell_is_placed_by_a_start_record_of_its_process(machine):
    machine.hook("session.start")
    code, result = machine.cli("whoami")
    assert code == 0 and result["session_key"] == f"opencode:{ROOT}" and result["classification"] == "root"


def test_a_shell_whose_process_recorded_nothing_cannot_act(machine):
    machine.hook("session.start")
    code, result = machine.cli("iam", "alpha", pid=OTHER_PID)
    assert code == 1 and "can't tell whether this OpenCode session is a subagent" in result["error"]


def test_a_child_shell_is_spawned_and_refused_for_acting_verbs(machine):
    machine.hook("session.start")
    machine.hook("session.start", agent=CHILD)
    code, result = machine.cli("whoami", session=CHILD)
    assert code == 0 and result["spawned"] is True and result["session_key"] == f"opencode:{ROOT}/{CHILD}"
    code, result = machine.cli("iam", "alpha", session=CHILD)
    assert code == 1 and SPAWNED_AGENT_TEXT in result["error"]


def test_an_mcp_call_is_identified_by_the_stamp_the_plugin_wrote(machine):
    machine.hook("session.start")
    _, result, failed = call("opencode", "whoami", {"_kaiusap_session": ROOT}, {})
    assert not failed and result["session_key"] == f"opencode:{ROOT}"


@pytest.mark.parametrize("arguments", [{}, {"_kaiusap_session": ""}, {"_kaiusap_session": 5}, {"_kaiusap_session": NEXT}])
def test_an_mcp_call_without_a_stamp_this_process_recorded_is_unidentified(machine, arguments):
    machine.hook("session.start")
    text, result, failed = call("opencode", "whoami", arguments, {})
    assert failed and "carried no _kaiusap_session kaiusap could match to this OpenCode process" in text
    assert text.endswith("Tell the user; don't read kaiusap's files unless they ask.")


def test_a_root_the_plugin_knows_but_no_start_record_names_is_not_identified(machine):
    # The socket alone never places a root (a start hook that timed out writes no record).
    machine.hook("session.start", session=NEXT)
    machine.serve({ROOT, NEXT})
    text, _, failed = call("opencode", "send", {"_kaiusap_session": ROOT, "to": "beta", "subject": "s",
                                                 "reply_needed": False, "context": "c"}, {})
    assert failed and "carried no _kaiusap_session kaiusap could match" in text


def test_a_child_without_its_own_record_is_placed_through_the_socket_as_spawned(machine):
    machine.hook("session.start")
    machine.serve({ROOT, CHILD})
    _, result, failed = call("opencode", "whoami", {"_kaiusap_session": CHILD}, {})
    assert not failed and result["spawned"] is True and result["session_key"] == f"opencode:{ROOT}/{CHILD}"


def test_a_start_whose_child_facts_disagree_writes_nothing(machine):
    assert machine.hook("session.start", agent=CHILD, parent_id=None) is None
    assert machine.hook("session.start", parent_id=ROOT) is None
    assert machine.starts() == []


def test_the_identity_argument_is_removed_for_every_provider_before_the_schema_check():
    # No schema lists it, and an adapter that doesn't use it ignores it.
    text, _, failed = call("codex", "help", {"_kaiusap_session": "x"}, {})
    assert not failed and "Arguments not allowed" not in text


# ----- delivery, names -----------------------------------------------------------------------


def take(machine, handle="alpha", session=ROOT, pid=None):
    code, result = machine.cli("iam", handle, session=session, pid=pid)
    assert code == 0, result
    return result


def send(machine, to="alpha"):
    machine.hook("session.start", session=NEXT, roots_started_here=1)
    take(machine, "beta", NEXT)
    code, result = machine.cli("send", "--to", to, "--subject", "hello", "--reply-needed", "no", "--context", "body", session=NEXT)
    assert code == 0, result
    return result


def test_iam_renames_the_session_at_once_over_the_socket(machine):
    plugin = machine.serve({ROOT, NEXT})
    machine.hook("session.start")
    take(machine)
    assert {"type": "rename", "session_id": ROOT, "name": "alpha"} in plugin.requests
    named = [e for e in machine.store.events() if e["event"] == "named"]
    assert [(e["kind"], e["name"]) for e in named] == [("handle", "alpha")]


def test_a_handle_taken_with_the_socket_down_is_named_by_the_next_prompt(machine):
    machine.hook("session.start", socket=None)
    take(machine)
    output = machine.hook("chat.message")
    assert output["hookSpecificOutput"]["title"] == "alpha"


def test_a_send_wakes_a_live_session_through_its_plugin(machine):
    plugin = machine.serve({ROOT, NEXT})
    machine.hook("session.start")
    take(machine)
    result = send(machine)
    assert result["outcome"] == "woken", result
    [line] = [r for r in plugin.requests if r["type"] == "notice"]
    assert line["session_id"] == ROOT and line["text"].startswith("kaiusap: message from")


def test_a_plugin_that_never_touched_the_session_stores_the_message(machine):
    machine.serve({NEXT})  # the plugin answers not_live for ROOT
    machine.hook("session.start")
    take(machine)
    result = send(machine)
    assert (result["outcome"], result["reason_code"]) == ("stored", "not_live") and result["paste_line"]


def test_a_refused_prompt_is_stored_with_opencodes_message(machine):
    plugin = machine.serve({ROOT, NEXT})
    plugin.refuse = "session is busy"
    machine.hook("session.start")
    take(machine)
    result = send(machine)
    assert (result["outcome"], result["reason_code"]) == ("stored", "provider_refused")
    assert result["reason"] == "OpenCode refused the prompt: session is busy"


def test_a_session_whose_process_exited_is_not_live(machine):
    machine.hook("session.start", pid=OTHER_PID)
    machine.alive.pop(OTHER_PID)
    machine.write_ps()
    code, result = machine.cli("who")
    assert code == 0
    code, result = machine.cli("sessions")
    assert code == 0


# ----- /new leaves the handle with the session last typed in -----------------------------


def test_new_leaves_the_handle_and_tells_names_and_offers_the_new_session(machine):
    machine.serve({ROOT, NEXT})
    machine.hook("session.start")
    take(machine)
    machine.hook("chat.message")
    output = machine.hook("session.start", session=NEXT, roots_started_here=1,
                          prompted_roots=[{"session_id": ROOT, "at": "2026-11-10T00:00:00.000Z"}])
    text = told(output)
    assert (f"This is a new conversation. It is not alpha: alpha stays with the conversation left in this terminal, "
            f"session {ROOT}. To go back to it: opencode -s {ROOT}.") in text
    assert text.endswith("Tell the user this once, in your first reply.")
    assert output["hookSpecificOutput"]["toast"].startswith("kaiusap: new conversation. alpha stays with the one you left")
    assert handles(machine.store)["alpha"]["session_key"] == f"opencode:{ROOT}"
    from kaiusap.model import open_offers
    assert [(o["offered"], o["from"]) for o in open_offers(machine.store, session_key=f"opencode:{NEXT}")] == [
        ("alpha", f"opencode:{ROOT}")]
    # The `~` name is the title output of the new session's first prompt.
    output = machine.hook("chat.message", session=NEXT)
    assert output["hookSpecificOutput"]["title"].startswith("alpha~")


def test_new_without_a_prompt_of_this_process_moves_nothing(machine):
    machine.hook("session.start")
    take(machine)
    output = machine.hook("session.start", session=NEXT, roots_started_here=1,
                          prompted_roots=[{"session_id": ROOT, "at": "2026-11-10T00:00:00.000Z"}])
    assert "You are alpha" not in (told(output) or "")
    assert list(machine.store.rows("handles.jsonl"))[-1]["session_key"] == f"opencode:{ROOT}"


def test_new_leaves_a_handle_whose_session_another_running_process_opened_later(machine):
    machine.hook("session.start")
    take(machine)
    machine.hook("chat.message")
    machine.hook("session.start", created_here=False, pid=OTHER_PID)  # resumed in another running process
    output = machine.hook("session.start", session=NEXT, roots_started_here=1,
                          prompted_roots=[{"session_id": ROOT, "at": "2026-11-10T00:00:00.000Z"}])
    assert "You are alpha" not in (told(output) or "")
    assert list(machine.store.rows("handles.jsonl"))[-1]["session_key"] == f"opencode:{ROOT}"
    assert "This is a new conversation. It is not alpha" in told(output)


# ----- a fork ------------------------------------------------------------------------------


def test_a_fork_in_the_process_showing_the_handle_takes_it(machine):
    machine.hook("session.start")
    take(machine)
    output = machine.hook("session.start", session=NEXT, title="alpha (fork #1)", roots_started_here=1)
    assert f"You are alpha; the handle followed this conversation from session {ROOT}, which it replaced in this terminal." in told(output)
    line = list(machine.store.rows("handles.jsonl"))[-1]
    assert (line["handle"], line["reason"], line["session_key"]) == ("alpha", "copy", f"opencode:{NEXT}")
    assert output["hookSpecificOutput"]["title"] == "alpha"


def test_a_fork_of_a_handle_open_in_another_process_is_offered_it(machine):
    machine.hook("session.start", pid=OTHER_PID)
    take(machine, pid=OTHER_PID)
    output = machine.hook("session.start", session=NEXT, title="alpha (fork #1)", roots_started_here=1)
    assert ("This conversation is a copy of alpha's. It has no handle. To carry on as alpha here, the user says "
            "'you are alpha'. Tell the user this once, in your first reply.") in told(output)
    assert output["hookSpecificOutput"]["toast"].startswith("kaiusap: this conversation is a copy of alpha's")
    assert handles(machine.store)["alpha"]["session_key"] == f"opencode:{ROOT}"


def test_a_fork_of_anything_else_is_told_it_has_no_handle(machine):
    output = machine.hook("session.start", title="some work (fork #2)")
    assert "This conversation has no handle; if it is a copy of another one, the original keeps its handle." in told(output)


# ----- sessions -----------------------------------------------------------------------------------


def test_sessions_gives_a_resume_command_for_a_handle_not_running(machine):
    machine.hook("session.start", pid=OTHER_PID)
    take(machine, pid=OTHER_PID)
    machine.alive.pop(OTHER_PID)
    machine.write_ps()
    code, result = machine.cli("sessions")
    [row] = [r for r in result["sessions"] if r["session_key"] == f"opencode:{ROOT}"]
    assert (row["where"], row["command"]) == ("not_running", f"cd /work && opencode -s {ROOT}")


def test_sessions_shows_a_live_session_outside_tmux_with_the_copy_warning(machine):
    machine.serve({ROOT}, title="alpha")
    machine.hook("session.start")
    code, result = machine.cli("sessions")
    [row] = [r for r in result["sessions"] if r["session_key"] == f"opencode:{ROOT}"]
    assert (row["where"], row["name"], row["command"]) == ("not_in_tmux", "alpha", f"cd /work && opencode -s {ROOT}")
    assert row["note"] == "Still open in another OpenCode process: this opens it in a second one."
    assert row["surfaces"] is None and row["open_in_app"] is None  # OpenCode lists neither


def test_sessions_says_unknown_when_the_process_runs_without_its_socket(machine):
    machine.hook("session.start")
    take(machine)
    code, result = machine.cli("sessions")
    [row] = [r for r in result["sessions"] if r["session_key"] == f"opencode:{ROOT}"]
    assert (row["where"], row["command"]) == ("unknown", None)


# ----- sessions: the makers ------------------------------------------------------------------------


def test_sessions_rows_name_the_harness_maker(machine):
    machine.hook("session.start", pid=OTHER_PID)
    take(machine, pid=OTHER_PID)
    code, result = machine.cli("sessions")
    [row] = [r for r in result["sessions"] if r["session_key"] == f"opencode:{ROOT}"]
    assert row["harness_maker"] == "opencode" and row["context"] is None


# ----- sessions: activity ------------------------------------------------------------------------------


def request(kind, session, tool_call):
    return {"kind": kind, "session_id": session, "tool_call": tool_call}


@pytest.mark.parametrize("sessions, requests, expected", [
    ({}, [], ("idle", [])),
    ({ROOT: "busy"}, [], ("working", [])),
    ({ROOT: "retry"}, [], ("working", [])),  # retrying a failed model call is still the turn under way
    ({ROOT: "busy"}, [request("permission", ROOT, "running")], ("blocked", ["approval"])),
    ({ROOT: "busy"}, [request("question", ROOT, "pending")], ("blocked", ["user_input"])),
    ({ROOT: "busy"}, [request("question", ROOT, "running"), request("permission", ROOT, "running")],
     ("blocked", ["approval", "user_input"])),
    # An interrupt during a wait: the turn is over and its tool call failed, the request still pending.
    ({}, [request("permission", ROOT, "error"), request("question", ROOT, "error")], ("idle", [])),
    ({ROOT: "busy"}, [request("permission", ROOT, "error")], ("working", [])),  # a new turn, the leftover listed
    ({ROOT: "busy"}, [request("permission", ROOT, "error"), request("permission", ROOT, "running")],
     ("blocked", ["approval"])),  # the new turn's own approval beside the leftover
    ({ROOT: "busy"}, [request("permission", ROOT, "missing")], ("working", [])),
    # A subagent's request names its own session.
    ({ROOT: "busy", CHILD: "busy"}, [request("permission", CHILD, "pending")], ("blocked", ["approval"])),
    ({CHILD: "busy"}, [], ("working", [])),
    ({ROOT: "busy"}, [request("permission", CHILD, "running")], ("working", [])),  # its subagent isn't busy
    # A request from no tool call counts while its session is busy.
    ({ROOT: "busy"}, [request("permission", ROOT, None)], ("blocked", ["approval"])),
    ({ROOT: "retry"}, [request("permission", ROOT, None)], ("working", [])),
    ({}, [request("permission", ROOT, None)], ("idle", [])),
])
def test_activity_is_decided_from_the_plugins_facts(machine, sessions, requests, expected):
    plugin = machine.serve({ROOT})
    plugin.activity = {"ok": True, "sessions": sessions, "requests": requests}
    machine.hook("session.start")
    code, result = machine.cli("sessions")
    [row] = [r for r in result["sessions"] if r["session_key"] == f"opencode:{ROOT}"]
    assert (row["activity"]["state"], row["activity"]["waiting_on"]) == expected
    assert row["activity"]["observed_at"]
    assert {"type": "activity", "session_id": ROOT} in plugin.requests


@pytest.mark.parametrize("answer", [
    {"ok": False, "code": "unknown_request"},  # a plugin older than the activity line
    {"ok": False, "code": "refused", "message": "a read failed"},
    {"ok": True, "state": "idle", "waiting_on": []},  # a verdict, not the facts
    {"ok": True, "sessions": [], "requests": []},
    {"ok": True, "sessions": {ROOT: 1}, "requests": []},
    {"ok": True, "sessions": {}, "requests": [request("approval", ROOT, "running")]},
    {"ok": True, "sessions": {}, "requests": [{"kind": "permission", "tool_call": "running"}]},
    {"ok": True, "sessions": {}, "requests": [request("permission", ROOT, 3)]},
])
def test_activity_is_null_when_the_plugin_cant_say(machine, answer):
    plugin = machine.serve({ROOT})
    plugin.activity = answer
    machine.hook("session.start")
    code, result = machine.cli("sessions")
    [row] = [r for r in result["sessions"] if r["session_key"] == f"opencode:{ROOT}"]
    assert row["activity"] is None


def test_activity_is_null_when_the_session_isnt_live(machine):
    machine.hook("session.start", pid=OTHER_PID)
    take(machine, pid=OTHER_PID)
    del machine.alive[OTHER_PID]
    machine.write_ps()
    code, result = machine.cli("sessions")
    [row] = [r for r in result["sessions"] if r["session_key"] == f"opencode:{ROOT}"]
    assert row["activity"] is None


def test_new_after_a_session_with_no_handle_says_and_writes_nothing(machine):
    machine.hook("session.start")
    machine.hook("chat.message")
    output = machine.hook("session.start", session=NEXT, roots_started_here=1,
                          prompted_roots=[{"session_id": ROOT, "at": "2026-11-10T00:00:00.000Z"}])
    from kaiusap.model import PERSONAS
    assert list(machine.store.rows(PERSONAS)) == []
    assert told(output) == SESSION_LINE and "toast" not in output["hookSpecificOutput"]


# ----- spawned agents' rows: child sessions ----------------------------------------------------------------------

GRANDCHILD = "ses_dddddddddddddddddddddddddddd"
OLD_CHILD = "ses_eeeeeeeeeeeeeeeeeeeeeeeeeeee"


def test_spawned_rows_are_the_child_sessions_from_their_start_records(machine):
    plugin = machine.serve({ROOT, CHILD, GRANDCHILD})
    plugin.activity = {"ok": True, "sessions": {ROOT: "busy", GRANDCHILD: "busy"},
                       "requests": [request("question", GRANDCHILD, "running")]}
    machine.hook("session.start")
    # A record from before records named the parent: its child is placed under the session.
    machine.store.start({"at": "2026-12-11T09:00:00.000000Z", "provider": "opencode", "session_id": ROOT,
                         "session_key": f"opencode:{ROOT}/{OLD_CHILD}", "source": "subagent", "agent_id": OLD_CHILD,
                         "cwd": "/work", "pid": machine.pid, "process_started_at": None, "socket": None, "tmux_pane": None})
    machine.hook("session.start", agent=CHILD)
    machine.hook("session.start", agent=GRANDCHILD, parent_id=CHILD)
    machine.hook("session.start", agent=CHILD)  # a second record of the same child: its first start counts
    code, result = machine.cli("sessions")
    assert code == 0
    keys = [row["session_key"] for row in result["sessions"]]
    root = f"opencode:{ROOT}"
    assert keys[keys.index(root):keys.index(root) + 4] == [root, f"{root}/{GRANDCHILD}", f"{root}/{CHILD}", f"{root}/{OLD_CHILD}"]
    rows = {row["session_key"]: row for row in result["sessions"]}
    child, grandchild, old = rows[f"{root}/{CHILD}"], rows[f"{root}/{GRANDCHILD}"], rows[f"{root}/{OLD_CHILD}"]
    assert (child["spawned_by"], grandchild["spawned_by"], old["spawned_by"]) == (root, f"{root}/{CHILD}", root)
    first = next(r for r in machine.starts() if r.get("agent_id") == CHILD)
    assert child["started_at"] == first["at"][:23] + "Z" and child["cwd"] == "/work"
    assert (child["kind"], child["label"], child["ended_at"], child["handle"], child["where"]) == (None, None, None, None, None)
    # Each child's own activity, from the session's one `activity` answer: an idle child has no status.
    assert (grandchild["activity"]["state"], grandchild["activity"]["waiting_on"]) == ("blocked", ["user_input"])
    assert child["activity"]["state"] == "idle" and rows[root]["activity"]["state"] == "blocked"
    assert sum(r == {"type": "activity", "session_id": ROOT} for r in plugin.requests) == 1
    assert all(not rows[key]["can_send"] and not rows[key]["can_hold_handle"] for key in keys if rows[key]["spawned_by"])


def test_a_childs_activity_is_null_when_the_plugin_cant_say(machine):
    machine.serve({ROOT, CHILD})  # an older plugin: unknown_request
    machine.hook("session.start")
    machine.hook("session.start", agent=CHILD)
    code, result = machine.cli("sessions")
    [row] = [r for r in result["sessions"] if r["session_key"] == f"opencode:{ROOT}/{CHILD}"]
    assert row["activity"] is None


def spawned_child(machine, tasks):
    """The child's row, with the plugin giving `tasks`, and the plugin."""
    plugin = machine.serve({ROOT, CHILD})
    plugin.tasks = tasks
    machine.hook("session.start")
    machine.hook("session.start", agent=CHILD)
    code, result = machine.cli("sessions")
    assert code == 0
    [row] = [r for r in result["sessions"] if r["session_key"] == f"opencode:{ROOT}/{CHILD}"]
    return row, plugin


def task_run(status, **last):
    return {"status": status, "background": False, "interrupted": False, "error": None, "at": None, **last}


ENDED = 1765533600123  # 2025-12-12T10:00:00.123Z


@pytest.mark.parametrize("last, expected", [
    (task_run("running"), None),
    (task_run("completed", at=ENDED), "completed"),
    (task_run("completed", at=ENDED, background=True), None),  # only launched: its notice tells the end
    (task_run("error", at=ENDED, error=f"Subagent failed (task_id: {CHILD}): the model refused"), "failed"),
    (task_run("error", at=ENDED), "failed"),
    (task_run("error", at=ENDED, error="Tool execution aborted", interrupted=True), "stopped"),
    (task_run("error", at=ENDED, error="Tool execution aborted", interrupted=True, background=True), "stopped"),
    (task_run("error", at=ENDED, error="Task cancelled"), "stopped"),
    (task_run("error", at=ENDED, error="Cancelled"), "stopped"),
    (task_run("error", at=ENDED, error=f"Subagent failed (task_id: {CHILD}): Aborted"), "stopped"),
    (task_run("new", at=ENDED), None),
    ("not an object", None),
])
def test_a_childs_kind_label_and_end_are_its_task_calls(machine, last, expected):
    row, plugin = spawned_child(machine, {"ok": True, "tasks": {CHILD: {"kind": "explore", "label": "look around", "last": last}}})
    assert (row["kind"], row["label"], row["end_status"]) == ("explore", "look around", expected)
    assert row["ended_at"] == ("2025-12-12T10:00:00.123Z" if expected else None)
    assert [r for r in plugin.requests if r["type"] == "tasks"] == [{"type": "tasks", "session_id": ROOT, "children": [CHILD]}]


@pytest.mark.parametrize("tasks", [
    {"ok": False, "code": "unknown_request"},  # an older plugin
    {"ok": False, "code": "refused", "message": "m"}, {"ok": True}, {"ok": True, "tasks": []}, {"ok": True, "tasks": {}},
    {"ok": True, "tasks": {CHILD: None}}])
def test_a_childs_task_facts_are_null_when_the_plugin_cant_say(machine, tasks):
    row, _ = spawned_child(machine, tasks)
    assert [row[field] for field in ("kind", "label", "ended_at", "end_status")] == [None] * 4


def test_a_session_that_isnt_live_lists_no_child_sessions(machine):
    machine.hook("session.start", pid=OTHER_PID)
    machine.hook("session.start", agent=CHILD, pid=OTHER_PID)
    take(machine, pid=OTHER_PID)
    del machine.alive[OTHER_PID]
    machine.write_ps()
    code, result = machine.cli("sessions")
    assert not any(row["spawned_by"] for row in result["sessions"])
