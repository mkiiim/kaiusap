"""OpenCode 1.x's plugin socket: a reply arrives whole, however long (reported 2026-11-12: a context
reply cut at 8192 bytes). Runs the real plugin module under the Bun inside an installed OpenCode executable
(`BUN_BE_BUN=1`), with a fake OpenCode client; skipped when no OpenCode executable is found."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "plugins/opencode/kaiusap.ts"

HARNESS = r'''
import { KaiusapPlugin } from "PLUGIN"
// A reply that never ends is a failure, not a hang.
setTimeout(() => { console.log(JSON.stringify({ timed_out: true })); process.exit(0) }, 10_000)
const SESSION = "ses_socket_test"
const title = "t".repeat(200_000)  // a reply far past one socket write
const models: Record<string, any> = {}
for (let i = 0; i < 2000; i++) models[`model-${i}-with-a-long-name`] = { limit: { context: 1000 + i } }
models["gemini-3.8-flash"] = { limit: { context: 1048576 } }
const client = {
  session: {
    get: async () => ({ data: { id: SESSION, parentID: null, title } }),
    messages: async () => ({ data: [{ info: { role: "assistant", modelID: "gemini-3.8-flash", providerID: "google",
      tokens: { input: 10, output: 5, reasoning: 0, cache: { read: 0, write: 0 } }, time: { created: 1, completed: 2 } } }] }),
  },
  config: { providers: async () => ({ data: { providers: [{ id: "google", models }, { id: "other", models }] } }) },
  // The SDK's own HTTP client, through which the plugin asks its process for `/global/health`.
  _client: { get: async ({ url }: any) => (url === "/global/health" ? { data: { healthy: true, version: "1.19.5" } } : {}) },
}
const hooks: any = await KaiusapPlugin({ client, directory: process.cwd() })
// The plugin answers only for a session this process created or started: OpenCode's event for it.
await hooks.event({ event: { type: "session.created", properties: { info: { id: SESSION, parentID: null, title } } } })
const dir = process.env.XDG_RUNTIME_DIR + "/kaiusap-oc"
const { readdirSync } = await import("node:fs")
const socket = dir + "/" + readdirSync(dir).find((f: string) => f.endsWith(".sock"))
async function ask(request: any): Promise<string> {
  const chunks: Uint8Array[] = []
  await new Promise<void>((resolve, reject) => {
    Bun.connect({ unix: socket, socket: {
      open(s) { s.write(JSON.stringify(request) + "\n") },
      data(s, chunk) { chunks.push(new Uint8Array(chunk)) },
      close() { resolve() },
      error(s, e) { reject(e) },
    } })
  })
  return Buffer.concat(chunks).toString()
}
const session = await ask({ type: "session", session_id: SESSION })
const context = await ask({ type: "context", session_id: SESSION })
console.log(JSON.stringify({ session_length: session.length, session: JSON.parse(session).title === title,
                             context: JSON.parse(context) }))
process.exit(0)
'''


def bun():
    """An OpenCode executable to run as Bun: the one on the PATH, else the opencode2 install's."""
    for candidate in (shutil.which("opencode"), str(Path.home() / ".opencode2/app/node_modules/@opencode/cli/bin/opencode.exe")):
        if candidate and Path(candidate).exists():
            return os.path.realpath(candidate)
    return None


# An exception to conftest's rule that no test runs a real provider: OpenCode's executable is used only as the Bun
# it contains (`BUN_BE_BUN=1`), to run kaiusap's own plugin module, with HOME, KAIUSAP_HOME and the runtime
# directory in the test's temporary folder; no OpenCode command runs and no OpenCode state is read. Found, and
# the unpatched Popen kept, at import, before conftest isolates PATH and HOME.
BUN = bun()
POPEN = subprocess.Popen


def run_harness(tmp_path, harness):
    """Run a harness script against the real plugin: the JSON object it prints last."""
    script = tmp_path / "harness.ts"
    script.write_text(harness.replace("PLUGIN", str(PLUGIN)))
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    env = {"BUN_BE_BUN": "1", "HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": str(runtime),
           "KAIUSAP_HOME": str(tmp_path / "home"), "OPENCODE_PID": str(os.getpid())}
    with POPEN([BUN, "run", str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
               cwd=tmp_path) as process:
        try:
            out, err = process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            out, err = process.communicate()
    assert process.returncode == 0, err
    found = json.loads(out.strip().splitlines()[-1])
    assert not found.get("timed_out"), "a socket reply never ended"
    return found


@pytest.mark.skipif(BUN is None, reason="no OpenCode executable to run the plugin under")
def test_a_long_reply_arrives_whole_and_context_names_only_the_models_used(tmp_path):
    found = run_harness(tmp_path, HARNESS)
    assert found["session"] is True and found["session_length"] > 200_000  # the whole reply, past any one write
    assert found["context"]["ok"] is True
    assert found["context"]["limits"] == {"google/gemini-3.8-flash": 1048576}  # only the model the messages used
    assert found["context"]["version"] == "1.19.5"  # the running process's version, for harness_version


# The plugin's `activity` answer: the facts it reads of OpenCode's session statuses, pending approvals and pending
# questions, with no verdict, through a fake client whose state each case sets before asking. ROOT runs CHILD as
# a subagent; OTHER is unrelated.
ACTIVITY_HARNESS = r'''
import { KaiusapPlugin } from "PLUGIN"
setTimeout(() => { console.log(JSON.stringify({ timed_out: true })); process.exit(0) }, 10_000)
const ROOT = "ses_root", CHILD = "ses_child", OTHER = "ses_other"
const parents: Record<string, string | null> = { [ROOT]: null, [CHILD]: ROOT, [OTHER]: null }
let state: any = {}
const call = (session: string, n: number) => ({ messageID: `msg_${session}_${n}`, callID: `call_${n}` })
const client = {
  session: {
    get: async ({ path }: any) => ({ data: { id: path.id, parentID: parents[path.id] ?? null, title: "t" } }),
    status: async () => (state.statusFails ? { error: { name: "Broken" } } : { data: state.status ?? {} }),
    // The message a request's tool call is in: its tool part, with the status the case gives that call.
    message: async ({ path }: any) => {
      const n = Number(path.messageID.split("_").pop())
      const status = state.calls?.[`${path.id}/${n}`] ?? "error"
      return { data: { info: { id: path.messageID }, parts: [{ type: "text", text: "x" }, ...(status === "absent" ? [] :
        [{ type: "tool", callID: `call_${n}`, tool: "bash", state: { status } }])] } }
    },
  },
  _client: { get: async ({ url }: any) => ({ data: url === "/permission" ? state.permissions ?? []
                                                  : url === "/question" ? state.questions ?? [] : {} }) },
}
const hooks: any = await KaiusapPlugin({ client, directory: process.cwd() })
for (const id of [ROOT, CHILD, OTHER]) {
  await hooks.event({ event: { type: "session.created", properties: { info: { id, parentID: parents[id], title: "t" } } } })
}
const dir = process.env.XDG_RUNTIME_DIR + "/kaiusap-oc"
const { readdirSync } = await import("node:fs")
const socket = dir + "/" + readdirSync(dir).find((f: string) => f.endsWith(".sock"))
async function ask(request: any): Promise<any> {
  const chunks: Uint8Array[] = []
  await new Promise<void>((resolve, reject) => {
    Bun.connect({ unix: socket, socket: {
      open(s) { s.write(JSON.stringify(request) + "\n") },
      data(s, chunk) { chunks.push(new Uint8Array(chunk)) },
      close() { resolve() },
      error(s, e) { reject(e) },
    } })
  })
  return JSON.parse(Buffer.concat(chunks).toString())
}
const busy = { type: "busy" }
const cases: Record<string, any> = {
  idle: {},
  working: { status: { [ROOT]: busy } },
  retrying: { status: { [ROOT]: { type: "retry", attempt: 2, message: "overloaded", next: 1 } } },
  approval: { status: { [ROOT]: busy }, permissions: [{ id: "per_1", sessionID: ROOT, tool: call(ROOT, 1) }],
              calls: { [`${ROOT}/1`]: "running" } },
  question: { status: { [ROOT]: busy }, questions: [{ id: "que_1", sessionID: ROOT, tool: call(ROOT, 1) }],
              calls: { [`${ROOT}/1`]: "running" } },
  // An interrupt during a wait: the turn ended and its tool call was marked failed, the request still listed.
  leftover: { permissions: [{ id: "per_1", sessionID: ROOT, tool: call(ROOT, 1) }],
              questions: [{ id: "que_1", sessionID: ROOT, tool: call(ROOT, 1) }] },
  leftover_in_a_new_turn: { status: { [ROOT]: busy }, permissions: [{ id: "per_1", sessionID: ROOT, tool: call(ROOT, 1) }] },
  leftover_and_a_new_approval: { status: { [ROOT]: busy }, calls: { [`${ROOT}/2`]: "running" },
              permissions: [{ id: "per_1", sessionID: ROOT, tool: call(ROOT, 1) }, { id: "per_2", sessionID: ROOT, tool: call(ROOT, 2) }] },
  subagent_approval: { status: { [ROOT]: busy, [CHILD]: busy }, calls: { [`${CHILD}/1`]: "pending" },
              permissions: [{ id: "per_1", sessionID: CHILD, tool: call(CHILD, 1) }] },
  subagent_working: { status: { [CHILD]: busy } },
  no_tool_call: { status: { [ROOT]: busy }, permissions: [{ id: "per_1", sessionID: ROOT }] },
  call_not_in_its_message: { status: { [ROOT]: busy }, calls: { [`${ROOT}/1`]: "absent" },
              permissions: [{ id: "per_1", sessionID: ROOT, tool: call(ROOT, 1) }] },
  another_sessions_wait: { status: { [OTHER]: busy }, calls: { [`${OTHER}/1`]: "running" },
              permissions: [{ id: "per_1", sessionID: OTHER, tool: call(OTHER, 1) }] },
  failed_read: { statusFails: true },
}
const found: Record<string, any> = {}
for (const [name, value] of Object.entries(cases)) {
  state = value
  found[name] = await ask({ type: "activity", session_id: ROOT })
}
found.not_live = await ask({ type: "activity", session_id: "ses_unseen" })
console.log(JSON.stringify(found))
process.exit(0)
'''


@pytest.mark.skipif(BUN is None, reason="no OpenCode executable to run the plugin under")
def test_activity_reports_opencodes_own_state_for_the_session_and_its_subagents(tmp_path):
    found = run_harness(tmp_path, ACTIVITY_HARNESS)
    facts = {name: (a.get("sessions"), a.get("requests")) if a.get("ok") else a.get("code") for name, a in found.items()}
    perm = lambda session, call: {"kind": "permission", "session_id": session, "tool_call": call}
    ask = lambda session, call: {"kind": "question", "session_id": session, "tool_call": call}
    root, child = "ses_root", "ses_child"
    assert facts == {
        "idle": ({}, []),
        "working": ({root: "busy"}, []),
        "retrying": ({root: "retry"}, []),
        "approval": ({root: "busy"}, [perm(root, "running")]),
        "question": ({root: "busy"}, [ask(root, "running")]),
        "leftover": ({}, [perm(root, "error"), ask(root, "error")]),
        "leftover_in_a_new_turn": ({root: "busy"}, [perm(root, "error")]),
        "leftover_and_a_new_approval": ({root: "busy"}, [perm(root, "error"), perm(root, "running")]),
        "subagent_approval": ({root: "busy", child: "busy"}, [perm(child, "pending")]),
        "subagent_working": ({child: "busy"}, []),
        "no_tool_call": ({root: "busy"}, [perm(root, None)]),
        "call_not_in_its_message": ({root: "busy"}, [perm(root, "missing")]),
        "another_sessions_wait": ({}, []),  # another root's session and request aren't reported
        "failed_read": "refused",
        "not_live": "not_live",
    }


# The plugin's `tasks` answer: what the messages of each child's immediate parent say of it, with no verdict. ROOT ran
# every child but GRANDCHILD, which CHILD ran.
TASKS_HARNESS = ACTIVITY_HARNESS.split("const ROOT =")[0] + r'''
const ROOT = "ses_root", CHILD = "ses_child", GRANDCHILD = "ses_grandchild", BACK = "ses_back", FAILED = "ses_failed"
const QUIET = "ses_quiet", OTHER = "ses_other", STRANGER = "ses_stranger"
const parents: Record<string, string | null> = { [ROOT]: null, [CHILD]: ROOT, [GRANDCHILD]: CHILD, [BACK]: ROOT, [FAILED]: ROOT,
                                                 [QUIET]: ROOT, [OTHER]: null, [STRANGER]: OTHER }
const task = (child: string | null, status: string, end: number | null, extra: any = {}, description = "look around") => ({
  type: "tool", tool: "task", state: { status, input: { subagent_type: "explore", description, prompt: "p" },
    ...(child ? { metadata: { sessionId: child, ...extra.metadata } } : {}), ...(extra.error ? { error: extra.error } : {}),
    time: { start: 1, ...(end ? { end } : {}) } } })
const says = (role: string, created: number, ...parts: any[]) => ({ info: { role, time: { created } }, parts })
const notice = (child: string, state: string, body: string, synthetic = true) => ({ type: "text", synthetic,
  text: `<task id="${child}" state="${state}">\n<summary>s</summary>\n${body}\n</task>` })
const messages: Record<string, any[]> = {
  [ROOT]: [
    says("user", 1, { type: "text", text: "go" }),
    says("assistant", 2, task(CHILD, "completed", 10), task(BACK, "completed", 11, { metadata: { background: true } }),
         { type: "tool", tool: "bash", state: { status: "completed", metadata: { sessionId: FAILED } } }),
    // Given more work, under another description; a call still asking to run names no child yet.
    says("assistant", 3, task(CHILD, "running", null, {}, "go on"), task(null, "running", null)),
    says("assistant", 4, task(FAILED, "error", 20, { metadata: { interrupted: true }, error: "e".repeat(5000) })),
    says("user", 30, notice(BACK, "error", "<task_error>\nit broke\n</task_error>")),
    says("user", 31, notice(BACK, "completed", "<task_result>\nx\n</task_result>", false)),  // typed by the user: no notice
  ],
  [CHILD]: [says("assistant", 5, task(GRANDCHILD, "completed", 15))],
  [OTHER]: [says("assistant", 5, task(STRANGER, "completed", 15))],
}
let fails = false
const client = {
  session: {
    get: async ({ path }: any) => ({ data: { id: path.id, parentID: parents[path.id] ?? null, title: "t" } }),
    messages: async ({ path }: any) => (fails ? { error: { name: "Broken" } } : { data: messages[path.id] ?? [] }),
  },
}
const hooks: any = await KaiusapPlugin({ client, directory: process.cwd() })
for (const id of [ROOT''' + ACTIVITY_HARNESS.split("for (const id of [ROOT", 1)[1].split("const busy =")[0].replace(", CHILD, OTHER]", "]") + r'''
const children = [CHILD, GRANDCHILD, BACK, FAILED, QUIET, STRANGER, "ses_unknown", 7]
const found: Record<string, any> = { all: await ask({ type: "tasks", session_id: ROOT, children }) }
found.none = await ask({ type: "tasks", session_id: ROOT })
fails = true
found.failed_read = await ask({ type: "tasks", session_id: ROOT, children })
console.log(JSON.stringify(found))
process.exit(0)
'''


@pytest.mark.skipif(BUN is None, reason="no OpenCode executable to run the plugin under")
def test_tasks_reports_each_childs_first_call_and_the_newest_word_of_it(tmp_path):
    found = run_harness(tmp_path, TASKS_HARNESS)

    def last(status, at, background=False, interrupted=False, error=None):
        return {"status": status, "background": background, "interrupted": interrupted, "error": error, "at": at}

    named = {"kind": "explore", "label": "look around"}
    assert found["all"] == {"ok": True, "tasks": {
        "ses_child": {**named, "last": last("running", None)},  # its first call's label, its newest call's state
        "ses_grandchild": {**named, "last": last("completed", 15)},  # from its immediate parent's messages
        "ses_back": {**named, "last": last("error", 30, error="it broke")},
        "ses_failed": {**named, "last": last("error", 20, interrupted=True, error="e" * 200)},
    }}  # nothing for a child no call names, another session's or an unknown one
    assert found["none"] == {"ok": True, "tasks": {}}
    assert (found["failed_read"]["ok"], found["failed_read"]["code"]) == (False, "refused")
