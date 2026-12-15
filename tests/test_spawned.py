"""Spawned agents as rows of `sessions --json`: the base's part, with a stub provider.

Each provider's reading of its own agents is tested beside its adapter (test_claude, test_codex, test_opencode),
but for how a Claude subagent's end is told, which is at the end here.
"""
import json

import pytest

from kaiusap.adapters import SPAWNED_LIMIT, Identity, Providers, UnavailableProvider, newest_spawned, utc_time
from kaiusap.cli import render
from kaiusap.core import Core

LIVE, IDLE = "claude:live-session", "claude:stopped-session"
SPAWNED_FIELDS = {"spawned_by", "can_be_woken", "can_send", "can_hold_handle", "kind", "label", "started_at", "ended_at",
                  "end_status"}


def agent(name, minute, parent=LIVE, **extra):
    """A spawned agent as an adapter gives it: `minute` orders the start times, None for an unknown one."""
    return {"session_key": f"{LIVE}/{name}", "spawned_by": parent if parent == LIVE else f"{LIVE}/{parent}",
            "started_at": None if minute is None else f"2026-12-11T10:{minute:02d}:00.000Z", "ended_at": None,
            "kind": "general-purpose", "label": f"task {name}", **extra}


class Stub(UnavailableProvider):
    """One live session and one stopped one; the live one spawned `agents`."""
    harness_maker = "anthropic"

    def __init__(self, agents=(), fail=None, wakeable=True):
        self.agents, self.fail, self.wakeable = list(agents), fail, wakeable
        self.asked = []

    def list(self):
        return [{"provider": "claude", "session_id": key.split(":")[1], "session_key": key, **self.where(key)}
                for key in (LIVE, IDLE)]

    def where(self, session_key):
        live = session_key == LIVE
        return {"cwd": "/work", "name": None, "where": "tmux" if live else "not_running",
                "tmux_panes": [{"tmux_session": "w", "attached": True, "pane": "%1", "trusted": None}] if live else [],
                "command": "tmux attach -t w" if live else "claude --resume x", "trusted": None, "detached": False,
                "note": None}

    def liveness(self, session_key):
        live = session_key == LIVE
        return {"can_be_woken": live and self.wakeable, "reason_code": None if live else "not_live", "why_not": None,
                "fix": None, "detached": False, "live": live}

    def harness(self, session_key):
        return self.harness_maker

    def spawned(self, session_key):
        self.asked.append(session_key)
        if self.fail:
            raise self.fail
        return newest_spawned(self.agents, session_key)


def sessions(store, stub):
    return Core(store, Identity(), Providers({"claude": stub}, store)).run("sessions", {})


def test_newest_spawned_keeps_the_newest_ten_and_unknown_times_last():
    found = [agent(f"a{n}", n) for n in range(12)] + [agent("unknown", None)]
    kept = newest_spawned(found, LIVE)
    assert len(kept) == SPAWNED_LIMIT == 10
    assert [row["session_key"].rsplit("/", 1)[1] for row in kept] == [f"a{n}" for n in range(11, 1, -1)]
    few = newest_spawned([agent("unknown", None), agent("old", 1)], LIVE)
    assert [row["session_key"].rsplit("/", 1)[1] for row in few] == ["old", "unknown"]


def test_newest_spawned_keeps_every_kept_agents_parent_and_never_passes_the_limit():
    # A grandchild is newest, but its parent is the oldest agent: both are kept, together.
    found = [agent("parent", 0), *(agent(f"a{n}", n) for n in range(1, 11)), agent("grandchild", 30, parent="parent")]
    kept = {row["session_key"].rsplit("/", 1)[1] for row in newest_spawned(found, LIVE)}
    assert {"grandchild", "parent"} <= kept and len(kept) == 10
    assert "a1" not in kept and "a2" not in kept  # the two oldest children made room
    # Nine newer agents leave room for one: the grandchild doesn't fit with its parent and is passed over; its
    # parent, older still, fits alone.
    tight = [*(agent(f"a{n}", n + 20) for n in range(9)), agent("parent", 0), agent("grandchild", 19, parent="parent")]
    kept = {row["session_key"].rsplit("/", 1)[1] for row in newest_spawned(tight, LIVE, limit=10)}
    assert kept == {f"a{n}" for n in range(9)} | {"parent"}


def test_newest_spawned_leaves_out_an_agent_whose_chain_doesnt_reach_the_session():
    found = [agent("orphan", 5, parent="missing"), agent("loop-a", 6, parent="loop-b"), agent("loop-b", 7, parent="loop-a"),
             agent("ok", 1), {"no": "key"}, "not a dict", {**agent("self", 2), "session_key": LIVE}]
    assert [row["session_key"] for row in newest_spawned(found, LIVE)] == [f"{LIVE}/ok"]


@pytest.mark.parametrize("value, expected", [
    ("2026-12-11T10:00:00Z", "2026-12-11T10:00:00.000Z"),
    ("2026-12-11T05:00:00.123456-05:00", "2026-12-11T10:00:00.123Z"),
    ("2026-12-11T10:00:00", "2026-12-11T10:00:00.000Z"),  # no zone: UTC
    ("yesterday", None), ("", None), (None, None), (1765447200, None),
])
def test_utc_time(value, expected):
    assert utc_time(value) == expected


def test_every_row_has_the_link_and_capability_fields(store):
    stub = Stub([agent("a", 1, kind=None), agent("b", 2, ended_at="2026-12-11T10:05:00.000Z", cwd="/work/b",
                                                activity={"state": "working", "waiting_on": [], "observed_at": "x"})])
    rows = {row["session_key"]: row for row in sessions(store, stub)["sessions"]}
    assert set(rows) == {LIVE, IDLE, f"{LIVE}/a", f"{LIVE}/b"}
    assert all(SPAWNED_FIELDS <= set(row) for row in rows.values())
    for key in (LIVE, IDLE):
        top = rows[key]
        assert top["spawned_by"] is None and top["can_hold_handle"] is True and top["can_send"] is False
        assert [top[field] for field in ("kind", "label", "started_at", "ended_at")] == [None] * 4
    assert rows[LIVE]["can_be_woken"] is True and rows[IDLE]["can_be_woken"] is False
    b = rows[f"{LIVE}/b"]
    assert (b["spawned_by"], b["can_be_woken"], b["can_send"], b["can_hold_handle"]) == (LIVE, False, False, False)
    assert (b["kind"], b["label"], b["started_at"], b["ended_at"]) == (
        "general-purpose", "task b", "2026-12-11T10:02:00.000Z", "2026-12-11T10:05:00.000Z")
    assert b["activity"]["state"] == "working" and b["cwd"] == "/work/b" and rows[f"{LIVE}/a"]["kind"] is None
    # Nothing is copied from the parent: no terminal, no handle, no context of its own.
    assert (b["where"], b["command"], b["tmux_panes"], b["hosts"], b["handle"], b["formerly"]) == (None, None, [], [], None, [])
    assert (b["provider"], b["session_id"], b["harness_maker"], b["context"], b["harness_version"]) == (
        "claude", "live-session", "anthropic", None, None)


def test_spawned_rows_follow_their_parent_and_only_live_sessions_are_asked(store):
    stub = Stub([agent("old", 1), agent("child", 2), agent("grandchild", 3, parent="child")])
    keys = [row["session_key"] for row in sessions(store, stub)["sessions"]]
    assert keys == [LIVE, f"{LIVE}/grandchild", f"{LIVE}/child", f"{LIVE}/old", IDLE]
    assert stub.asked == [LIVE]


def test_a_holder_can_send_and_a_stopped_session_has_no_spawned_rows(store):
    stub = Stub([agent("a", 1)], wakeable=False)
    Core(store, Identity("claude", "live-session", LIVE, "/work", "root"), Providers({"claude": stub}, store)).run(
        "iam", {"handle": "alpha"})
    live = next(row for row in sessions(store, stub)["sessions"] if row["session_key"] == LIVE)
    assert (live["handle"], live["can_send"], live["can_be_woken"]) == ("alpha", True, False)


def test_a_failed_read_is_no_rows_with_a_warning(store):
    result = sessions(store, Stub([agent("a", 1)], fail=OSError("unreadable")))
    assert [row["session_key"] for row in result["sessions"]] == [LIVE, IDLE]
    assert any("unreadable" in warning for warning in result["warnings"])


def test_keys_are_stable_across_calls(store):
    stub = Stub([agent(f"a{n}", n) for n in range(4)])
    first = [row["session_key"] for row in sessions(store, stub)["sessions"]]
    assert first == [row["session_key"] for row in sessions(store, stub)["sessions"]]


def test_the_text_output_shows_no_spawned_rows(store):
    result = sessions(store, Stub([agent("a", 1), agent("b", 2)]))
    text = render("sessions", result)
    assert "/a" not in text and "/b" not in text
    assert text.count("(no handle)") == 2  # a spawned row never counts as a session with no handle
    assert render("sessions", {**result, "sessions": [r for r in result["sessions"] if not r["spawned_by"]]}) == text


# ----- how a Claude subagent's end is told: background and foreground, resumed, and older records ------------------

WORKER = "a0worker"
CALL, RESUME = "toolu_launch", "toolu_resume"


def stamp(second):
    return f"2026-11-13T12:00:{second:06.3f}Z"


def agent_call(second, **given):
    return {"type": "assistant", "timestamp": stamp(second), "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": CALL, "name": "Agent", "input": {"description": "d", "prompt": "p", **given}}]}}


def call_result(second, outcome, call=CALL):
    return {"type": "user", "timestamp": stamp(second), "toolUseResult": outcome, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": call, "content": "text"}]}}


def acknowledged(second):
    return call_result(second, {"isAsync": True, "status": "async_launched", "agentId": WORKER})


def notice(second, call=CALL, agent=WORKER, status="<status>completed</status>"):
    return {"type": "queue-operation", "operation": "enqueue", "timestamp": stamp(second), "sessionId": "s",
            "content": f"<task-notification>\n<task-id>{agent}</task-id>\n<tool-use-id>{call}</tool-use-id>\n{status}\n"
                       "<summary>done</summary>\n</task-notification>"}


def own(second, kind="assistant", content=(), **message):
    """A line of the subagent's own transcript."""
    return {"type": kind, "isSidechain": True, "agentId": WORKER, "timestamp": stamp(second), "cwd": "/work",
            "message": {"role": kind, "content": list(content), **message}}


HANDBACK = [own(8, content=[{"type": "tool_use", "id": "toolu_back", "name": "SubagentHandback", "input": {}}], stop_reason="tool_use"),
            own(9, "user", [{"type": "tool_result", "tool_use_id": "toolu_back", "content": "ok"}])]
END_TURN = [own(9, content=[{"type": "text", "text": "done"}], stop_reason="end_turn")]
BACKGROUND, FINISHED = {"requestShape": "background"}, {"requestShape": "background", "finished": True}


@pytest.fixture
def claude_worker(store, tmp_path, monkeypatch):
    """The row of one subagent, started at second 2, from the session's lines, its own lines and its `meta.json`."""
    from kaiusap.adapters.claude import ClaudeAdapter
    adapter = ClaudeAdapter(store)
    transcript = tmp_path / "s.jsonl"
    folder = tmp_path / "s" / "subagents"
    folder.mkdir(parents=True)
    monkeypatch.setattr(adapter, "transcript_record", lambda sid: {"transcript": str(transcript)})
    monkeypatch.setattr(adapter, "activity_basis", lambda sid: {"asks": {}})

    def row(session, lines, meta, shown="activity"):
        transcript.write_text("".join(json.dumps(line) + "\n" for line in session))
        (folder / f"agent-{WORKER}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in [own(2, "user"), *lines]))
        (folder / f"agent-{WORKER}.meta.json").write_text(json.dumps(
            {"agentType": "Explore", "description": "d", "toolUseId": CALL, "spawnDepth": 1, **meta}))
        rows = adapter.spawned("claude:s")
        assert [found["session_key"] for found in rows] == [f"claude:s/{WORKER}"]
        found = rows[0]
        return found["ended_at"], found["end_status"] if shown == "end_status" else found["activity"] and found["activity"]["state"]

    return row


RUNNING = (None, "working")
LAUNCHES = {"no run_in_background": {}, "true": {"run_in_background": True}, "the text true": {"run_in_background": "true"}}


@pytest.mark.parametrize("given", LAUNCHES.values(), ids=LAUNCHES)
@pytest.mark.parametrize("meta", [BACKGROUND, {}], ids=["shape", "no shape"])
def test_a_background_claude_subagent_runs_past_its_launchs_result(claude_worker, given, meta):
    session = [agent_call(1.9, **given), acknowledged(2.015)]
    assert claude_worker(session, [own(5)], meta) == RUNNING
    # A reply that ended its turn isn't the end without `finished` or a notice.
    assert claude_worker(session, END_TURN, meta) == RUNNING


@pytest.mark.parametrize("given", [True, "true"])
def test_the_calls_input_tells_a_background_launch_when_its_result_isnt_an_object(claude_worker, given):
    session = [agent_call(1.9, run_in_background=given), call_result(2.015, "launched")]
    assert claude_worker(session, [own(5)], {}) == RUNNING


@pytest.mark.parametrize("lines", [HANDBACK, END_TURN], ids=["handback", "end_turn"])
def test_a_finished_background_claude_subagent_ended_at_its_own_last_line(claude_worker, lines):
    session = [agent_call(1.9), acknowledged(2.015), notice(9.01)]
    assert claude_worker(session, lines, FINISHED) == (stamp(9), None)
    assert claude_worker(session[:2], lines, FINISHED) == (stamp(9), None)  # `finished` needs no notice


def test_a_resumed_background_claude_subagent_runs_until_it_finishes_again(claude_worker):
    session = [agent_call(1.9), acknowledged(2.015), notice(9.01), call_result(20, {"success": True}, RESUME)]
    resumed = [*HANDBACK, own(20.1, "user"), own(25)]
    assert claude_worker(session, resumed, BACKGROUND) == RUNNING  # newer than the first run's notice
    # The second notice names the call that resumed it, and the same agent.
    assert claude_worker([*session, notice(25.01, RESUME)], resumed, FINISHED) == (stamp(25), None)
    assert claude_worker([*session, notice(25.01, RESUME)], resumed, BACKGROUND) == (stamp(25), None)


@pytest.mark.parametrize("meta", [{}, BACKGROUND], ids=["neither key", "no finished"])
def test_an_old_background_record_ends_with_its_notice(claude_worker, meta):
    session = [agent_call(1.9), acknowledged(2.015)]
    assert claude_worker([*session, notice(9.02)], END_TURN, meta) == (stamp(9), None)
    assert claude_worker([*session, notice(9)], END_TURN, meta) == (stamp(9), None)  # within the same millisecond
    # Neither another agent's notice nor one with no status is this one's end.
    assert claude_worker([*session, notice(9.02, agent="a0other"), notice(9.03, status="")], END_TURN, meta) == RUNNING


@pytest.mark.parametrize("meta", [{"requestShape": "foreground"}, {}], ids=["shape", "no shape"])
def test_a_foreground_claude_subagent_ends_at_its_calls_result(claude_worker, meta):
    session = [agent_call(1.9, run_in_background=False)]
    assert claude_worker(session, [own(5)], meta) == RUNNING
    done = [*session, call_result(9.5, {"status": "completed"})]
    assert claude_worker(done, END_TURN, meta) == (stamp(9.5), None)
    assert claude_worker(done, END_TURN, {**meta, "finished": True}) == (stamp(9.5), None)


def test_a_finished_foreground_claude_subagent_whose_call_isnt_the_sessions_ended_at_its_last_line(claude_worker):
    assert claude_worker([], END_TURN, {"requestShape": "foreground", "finished": True}) == (stamp(9), None)


def test_a_background_claude_subagents_notice_ends_the_read_of_the_sessions_transcript(tmp_path):
    from kaiusap.adapters.claude import ClaudeAdapter
    path = tmp_path / "s.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in [agent_call(1.9, run_in_background=True), acknowledged(2.015), notice(9.01)]))
    # Known to be in the background: its newest notice is enough. Otherwise its launch is read too, to tell.
    assert ClaudeAdapter.results(str(path), {CALL: stamp(2)}, {WORKER: CALL}) == ({WORKER: (stamp(9.01), "completed")}, set())
    assert ClaudeAdapter.results(str(path), {CALL: stamp(2)}, {WORKER: None}) == ({WORKER: (stamp(9.01), "completed")}, {CALL})


def test_a_foreground_claude_subagent_moved_to_the_background_isnt_ended_by_that(claude_worker):
    session = [agent_call(1.9), acknowledged(4)]
    assert claude_worker(session, [own(5)], {"requestShape": "foreground"}) == RUNNING
    assert claude_worker([*session, notice(9.01)], END_TURN, {"requestShape": "foreground"}) == (stamp(9), None)


# ----- how it ended: `end_status` --------------------------------------------------------------------------------


@pytest.mark.parametrize("given, expected", [
    ("completed", "completed"), ("failed", "failed"), ("stopped", "stopped"), ("killed", "stopped"), ("paused", None)])
@pytest.mark.parametrize("meta", [FINISHED, BACKGROUND, {}], ids=["finished", "no finished", "neither key"])
def test_a_background_claude_subagents_end_status_is_its_notices(claude_worker, given, expected, meta):
    session = [agent_call(1.9), acknowledged(2.015), notice(9.01, status=f"<status>{given}</status>")]
    assert claude_worker(session, HANDBACK, meta, "end_status") == (stamp(9), expected)


def test_a_background_claude_subagents_end_status_is_null_without_this_runs_notice(claude_worker):
    session = [agent_call(1.9), acknowledged(2.015)]
    assert claude_worker(session, HANDBACK, FINISHED, "end_status") == (stamp(9), None)  # its end is still given
    session.append(notice(9.01, status="<status>failed</status>"))
    resumed = [*HANDBACK, own(20, "user"), own(25)]
    assert claude_worker(session, resumed, BACKGROUND, "end_status") == (None, None)  # running again
    assert claude_worker(session, resumed, FINISHED, "end_status") == (stamp(25), None)  # the notice is the first run's
    assert claude_worker([*session, notice(25.01, RESUME)], resumed, FINISHED, "end_status") == (stamp(25), "completed")


@pytest.mark.parametrize("outcome, expected", [
    ({"status": "completed"}, "completed"), ({"status": "other"}, None), ("Error: text", None), (None, None)])
def test_a_foreground_claude_subagents_end_status_is_its_results(claude_worker, outcome, expected):
    session = [agent_call(1.9), call_result(9.5, outcome)]
    assert claude_worker(session, END_TURN, {"requestShape": "foreground"}, "end_status") == (stamp(9.5), expected)


def test_end_status_is_null_whenever_ended_at_is(store):
    stub = Stub([agent("running", 1, end_status="completed"),
                 agent("done", 2, ended_at="2026-12-11T10:05:00.000Z", end_status="stopped"),
                 agent("unsaid", 3, ended_at="2026-12-11T10:05:00.000Z")])
    rows = {row["session_key"]: row["end_status"] for row in sessions(store, stub)["sessions"]}
    assert rows == {LIVE: None, IDLE: None, f"{LIVE}/running": None, f"{LIVE}/done": "stopped", f"{LIVE}/unsaid": None}


# ----- a subagent started by another subagent ----------------------------------------------------------------------

LEAD, CHILD = "a0lead", "a0child"
LEAD_CALL, CHILD_CALL = "toolu_lead", "toolu_child"


def lines(*records):
    return "".join(json.dumps(record) + "\n" for record in records)


def lead_call(second, call=CHILD_CALL):
    """The lead subagent's own line calling the Agent tool, as Claude writes it in the lead's transcript."""
    return {**own(second, content=[{"type": "tool_use", "id": call, "name": "Agent",
                                    "input": {"description": "child", "prompt": "p"}}]), "agentId": LEAD}


def lead_result(second, outcome=None, call=CHILD_CALL):
    """The child's result in the lead's transcript: a nested foreground result carries no `toolUseResult`."""
    line = {**own(second, "user", [{"type": "tool_result", "tool_use_id": call, "content": "report"}]), "agentId": LEAD}
    return {**line, "toolUseResult": outcome} if outcome is not None else line


@pytest.fixture
def nested(store, tmp_path, monkeypatch):
    """The rows of a session's subagents: `agents` maps an id to (its meta.json, its own lines); the session's
    transcript is `session`."""
    from kaiusap.adapters.claude import ClaudeAdapter
    adapter = ClaudeAdapter(store)
    transcript = tmp_path / "s.jsonl"
    folder = tmp_path / "s" / "subagents"
    folder.mkdir(parents=True)
    monkeypatch.setattr(adapter, "transcript_record", lambda sid: {"transcript": str(transcript)})
    monkeypatch.setattr(adapter, "activity_basis", lambda sid: {"asks": {}})

    def rows(session, agents):
        transcript.write_text(lines(*session))
        for name, (meta, own_lines) in agents.items():
            (folder / f"agent-{name}.jsonl").write_text(lines(*own_lines))
            (folder / f"agent-{name}.meta.json").write_text(json.dumps({"agentType": "general-purpose", **meta}))
        return {row["session_key"].rsplit("/", 1)[1]: row for row in adapter.spawned("claude:s")}

    rows.adapter = adapter
    return rows


def lead(*extra, **meta):
    """A background lead subagent, started at second 2, finished, that started the child at second 3."""
    return ({"description": "lead", "toolUseId": LEAD_CALL, "spawnDepth": 1, "requestShape": "background",
             "finished": True, **meta}, [own(2, "user"), *extra])


def child(own_lines, **meta):
    return ({"description": "child", "toolUseId": CHILD_CALL, "parentAgentId": LEAD, "spawnDepth": 2, **meta},
            [{**line, "agentId": CHILD} for line in own_lines])


LEAD_SESSION = [agent_call(1.9), acknowledged(2.015)]


def test_a_nested_foreground_claude_subagent_names_its_lead_and_ends_at_its_result_there(nested):
    running = nested(LEAD_SESSION, {LEAD: lead(lead_call(3)), CHILD: child([own(3.1, "user"), own(5)], requestShape="foreground")})
    assert running[CHILD]["spawned_by"] == f"claude:s/{LEAD}" and running[LEAD]["spawned_by"] == "claude:s"
    assert (running[CHILD]["ended_at"], running[CHILD]["end_status"], running[CHILD]["activity"]["state"]) == (
        None, None, "working")
    done = nested(LEAD_SESSION, {LEAD: lead(lead_call(3), lead_result(9.5)),
                                 CHILD: child([own(3.1, "user"), *END_TURN], requestShape="foreground", finished=True)})
    # Its result in the lead's transcript is its end; it carries no `toolUseResult`, so how it ended isn't said.
    assert (done[CHILD]["ended_at"], done[CHILD]["end_status"], done[CHILD]["activity"]) == (stamp(9.5), None, None)
    # The session's transcript doesn't hold that call: a result there for the same id isn't read.
    elsewhere = nested([*LEAD_SESSION, call_result(7, {"status": "completed"}, CHILD_CALL)],
                       {LEAD: lead(lead_call(3)), CHILD: child([own(3.1, "user"), own(5)], requestShape="foreground")})
    assert elsewhere[CHILD]["ended_at"] is None


def test_a_nested_background_claude_subagent_ends_with_its_notice_in_the_sessions_transcript(nested):
    # Its launch is acknowledged in the lead's transcript; its end notice is the session's, as for any subagent.
    launched = [lead_call(3), lead_result(3.05, {"isAsync": True, "status": "async_launched", "agentId": CHILD})]
    agents = {LEAD: lead(*launched), CHILD: child([own(3.1, "user"), *END_TURN])}  # an older record: no shape, no finished
    running = nested(LEAD_SESSION, agents)
    assert (running[CHILD]["spawned_by"], running[CHILD]["ended_at"], running[CHILD]["activity"]["state"]) == (
        f"claude:s/{LEAD}", None, "working")
    done = nested([*LEAD_SESSION, notice(9.01, CHILD_CALL, CHILD, "<status>killed</status>")], agents)
    assert (done[CHILD]["ended_at"], done[CHILD]["end_status"]) == (stamp(9), "stopped")
    shaped = nested([*LEAD_SESSION, notice(9.01, CHILD_CALL, CHILD)],
                    {LEAD: lead(lead_call(3)), CHILD: child([own(3.1, "user"), *END_TURN], requestShape="background")})
    assert (shaped[CHILD]["ended_at"], shaped[CHILD]["end_status"]) == (stamp(9), "completed")


@pytest.mark.parametrize("named", ["a0nobody", None, CHILD], ids=["unknown", "none", "itself"])
def test_a_parent_agent_id_naming_no_other_subagent_leaves_it_the_sessions(nested, named):
    meta = {"parentAgentId": named} if named else {}
    session = [*LEAD_SESSION, {**agent_call(2.9), "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": CHILD_CALL, "name": "Agent", "input": {}}]}}, call_result(9.5, {"status": "completed"}, CHILD_CALL)]
    found = nested(session, {LEAD: lead(), CHILD: ({"description": "child", "toolUseId": CHILD_CALL, "requestShape": "foreground",
                                                    **meta}, [{**own(3.1, "user"), "agentId": CHILD}, own(5)])})
    # The session's own: spawned by it, and its call and result read from its transcript.
    assert (found[CHILD]["spawned_by"], found[CHILD]["ended_at"], found[CHILD]["end_status"]) == (
        "claude:s", stamp(9.5), "completed")


def test_a_loop_of_parent_agent_ids_leaves_its_agents_and_theirs_the_sessions(nested):
    # The lead and the child name each other; a third names the child. None of their chains ends at an agent of the
    # session's own, so all three are the session's and none is left out.
    third = ({"description": "third", "parentAgentId": CHILD, "requestShape": "background"},
             [{**own(4, "user"), "agentId": "a0third"}])
    found = nested(LEAD_SESSION, {LEAD: lead(lead_call(3), parentAgentId=CHILD), CHILD: child([own(3.1, "user"), own(5)]),
                                  "a0third": third})
    assert {name: row["spawned_by"] for name, row in found.items()} == {
        LEAD: "claude:s", CHILD: "claude:s", "a0third": "claude:s"}


def test_sessions_lists_a_nested_claude_subagent_with_its_lead_within_the_ten(store, nested):
    # Twelve newer subagents of the session's own and an old lead whose child is the newest of all.
    others = {f"a0other{n:02d}": ({"description": f"o{n}", "requestShape": "background", "finished": True},
                                  [{**own(20 + n, "user"), "agentId": f"a0other{n:02d}"}]) for n in range(12)}
    nested(LEAD_SESSION, {LEAD: lead(lead_call(40)), CHILD: child([own(40.1, "user"), own(41)], requestShape="foreground"),
                          **others})
    adapter = nested.adapter

    class Live(Stub):
        def spawned(self, session_key):
            return adapter.spawned("claude:s") if session_key == LIVE else []

    rows = sessions(store, Live())["sessions"]
    spawned = [row for row in rows if row["spawned_by"]]
    keys = [row["session_key"].rsplit("/", 1)[1] for row in spawned]
    assert len(spawned) == SPAWNED_LIMIT and keys[0] == CHILD and LEAD in keys
    by_key = {row["session_key"]: row for row in rows}
    assert by_key[spawned[0]["spawned_by"]]["label"] == "lead"
