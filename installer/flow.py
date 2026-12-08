"""The installer's flow:
check, recommend closing every session, plan, ask once, change in order, verify, close with one list.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from kaiusap import system
from kaiusap.adapters import display_name
from kaiusap.adapters.codex import APPROVAL_ITEM
from kaiusap.adapters.opencode_choice import MCP_ITEM
from kaiusap.build import label
from kaiusap.setup import LAUNCHED_ITEM, PANE_TITLES_ITEM, TMUX_ITEM

from . import checks, plan as plans, record as records, sessions
from .context import RUN, Stop, StepFailed

NUMBERS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"]
NAME_EXAMPLES = {"claude": "api-cld", "codex": "web-cdx", "opencode": "web-oc"}
VERIFY_LIMIT = 60
STORE_ASK = "Ask about your mail in {home}/"


def parse(argv):
    parser = argparse.ArgumentParser(prog=RUN["install"],
                                     description="Install, upgrade, roll back or uninstall kaiusap.")
    what = parser.add_mutually_exclusive_group()
    what.add_argument("--uninstall", action="store_true", help="remove what the installer added")
    what.add_argument("--rollback", action="store_true", help="go back to the version the last upgrade replaced")
    parser.add_argument("--opencode", choices=["1", "2"], help="kaiusap's OpenCode 1 or 2 plugin, whatever is found")
    parser.add_argument("--opencode-command", metavar="CMD", help="the OpenCode command, if not opencode")
    parser.add_argument("--opencode-config", metavar="DIR", help="the OpenCode config directory, if not the default")
    parser.add_argument("--plan", action="store_true", help="print the check and the plan, and change nothing")
    return parser.parse_args(argv)


def main(argv, ctx):
    try:
        opts = parse(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 64
    if opts.opencode_config and opts.opencode_config.startswith("~"):
        opts.opencode_config = str(ctx.home) + opts.opencode_config[1:]
    ctx.again = RUN["uninstall" if opts.uninstall else "rollback" if opts.rollback else "install"]
    try:
        if opts.uninstall:
            return uninstall(ctx, opts)
        if opts.rollback:
            return rollback(ctx, opts)
        return install(ctx, opts)
    except Stop as stop:
        ctx.say("", stop.message)
        return stop.code
    except system.InUse as exc:  # the record, outside any change: written again by the rerun
        ctx.say("", f"Stopped: {held(ctx, exc.path)}.")
        return 1
    except KeyboardInterrupt:
        ctx.say("", "Stopped. Nothing was changed.")
        return 130


# ----- shared pieces ------------------------------------------------------------------------------------------

def when(ctx, iso):
    """`15:58 today`, or `15:58 on 2026-11-12`."""
    try:
        clock, day = system.local(iso, "%H:%M"), system.local(iso, "%Y-%m-%d")
    except (TypeError, ValueError):
        return "an unknown time"
    return clock + (" today" if day == ctx.now().astimezone().strftime("%Y-%m-%d") else f" on {day}")


def show_lines(ctx, lines):
    for line in lines:
        ctx.say(*line.render())


# What keeps running as it was in a session left open, by kind, for an install, an upgrade (a rollback too, where
# {new} is the version it goes back to) and an uninstall. Hooks start kaiusap anew on every call, in every kind, so
# they run what is installed as soon as it is.
TOOLS_ON_OLD = "hooks run {new} at once; kaiusap's tools stay on {old} until you restart it"
RECONNECTS = ("reconnects by itself within a couple of minutes after the daemon restart, {}; a running turn has up "
              "to 60 seconds to finish first")
CONTINUING = {
    "claude": ("kaiusap loads once you restart it or run /reload-plugins", TOOLS_ON_OLD,
               "kaiusap's tools keep running until you restart it or run /reload-plugins; its hooks say kaiusap isn't "
               "installed"),
    "codex-daemon": (RECONNECTS.format("with kaiusap loaded"), RECONNECTS.format("then runs {new}"),
                     RECONNECTS.format("without kaiusap")),
    "codex": ("kaiusap loads once you restart it", TOOLS_ON_OLD, "kaiusap's tools keep running until you restart it"),
    "opencode1": ("kaiusap loads once you quit and reopen it",
                  "hooks run {new} at once; kaiusap's tools and plugin stay on {old} until you quit and reopen it",
                  "kaiusap's tools and plugin keep running until you quit and reopen it"),
    "opencode2": ('the terminal shows "Reconnecting" and reattaches when the service restarts; kaiusap\'s terminal '
                  "part loads once you restart the terminal",
                  "the terminal reattaches when the service restarts, and the service runs {new}; kaiusap's terminal "
                  "part stays on {old} until you restart the terminal",
                  "the terminal reattaches when the service restarts, without kaiusap; kaiusap's terminal part keeps "
                  "running until you restart the terminal"),
}
COLUMN = {"install": 0, "upgrade": 1, "rollback": 1, "uninstall": 2}
KINDS = {"claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode"}


def named_builds(old, new):
    """Two builds as the installer names them side by side: bare versions when the version numbers differ, each
    build's label when they are the same."""
    if old and new and old.get("version") != new.get("version"):
        return old["version"], new["version"]
    return label(old), label(new)


def continuing_lines(survey, plan, found, command, old=None, new=None):
    """What happens to each kind of session left open while `command` runs ("install", "upgrade", "rollback" or
    "uninstall"): a heading, then a line for each open kind; [] when nothing is open. An upgrade and a rollback name
    `old`, the build running now, and `new`, the one they install (`named_builds`)."""
    old, new = named_builds(old, new)
    restarts = any(s.id == "codex-daemon" and s.runs for s in plan.steps)
    rows = {"claude": "claude", "codex": "codex-daemon" if restarts else "codex"}
    if survey.opencode and not survey.ctx.windows:
        rows["opencode"] = f"opencode{survey.opencode['provider']}"
    lines = [f"  • {KINDS[kind]}: " + CONTINUING[row][COLUMN[command]].format(old=old, new=new)
             for kind, row in rows.items() if found.get(kind)]
    return ["Continuing without closing them:", *lines] if lines else []


def before(ctx, survey, plan, found, command, old=None, new=None):
    """What is open now, by kind, and what happens to each kind if left open (`continuing_lines`)."""
    if not sessions.total(found):
        return
    ctx.say("", "⚠ BEFORE PROCEEDING, CLOSE ALL SESSIONS (recommended):",
            f"  Open now: {sessions.describe(found, survey)}",
            "  → Let any running turn finish, then close each session in its own window.",
            "  → Your conversations are kept. You'll reopen them at the end.")
    ctx.say(*[f"  {line}" for line in continuing_lines(survey, plan, found, command, old, new)])


def show_plan(ctx, steps, offset, header, extra=()):
    ctx.say("", header)
    for i, step in enumerate(steps, offset + 1):
        if step.interrupts:
            ctx.say(f" {i:>2}  ⚠ {step.title}" + (f"   runs: {step.runs}" if step.runs else ""))
            ctx.say(*[f"       {line}" for line in step.effects])
        else:
            ctx.say(f" {i:>2}  {step.title}")
        ctx.say(*[f"       {line}" for line in step.details])
        ctx.say(*[f"       → {line}" for line in step.notes])
    for line in extra:
        ctx.say(f"  {line}")


def show_left(ctx, entries):
    """The plan's closing notes, shown before the question too, so --plan and the yes cover them."""
    if not entries:
        return
    ctx.say("", "I'll leave these for you (they're in the closing list too):")
    for first, *more in entries:
        ctx.say(f"  -  {first}", *[f"     {line}" for line in more])


def changes_header(n, resumed=False):
    if resumed:
        return f"{n} change{'s' if n != 1 else ''} left:"
    return f"This will make {n} change{'s' if n != 1 else ''}:"


def confirm(ctx, opts):
    """`Proceed? [y/N]`, asked once. --plan and no terminal change nothing."""
    if opts.plan:
        ctx.say("", "Nothing was changed (--plan).")
        return False
    if not ctx.interactive:
        ctx.say("", f"There's no terminal to ask on, so nothing was changed. Run {ctx.again} in a terminal to make "
                "these changes.")
        return False
    try:
        answer = ctx.ask("\nProceed? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in {"y", "yes"}:
        ctx.say("Nothing was changed.")
        return False
    return True


def wait_for_sessions(ctx, survey, first):
    """After the yes: count again; while any is open, name them and wait, unless the user goes ahead.
    Returns what was left open."""
    if not sessions.total(first):
        return {}
    while True:
        ctx.say("", "Checking again for open sessions…")
        found = sessions.count(ctx, survey)
        if not sessions.total(found):
            ctx.say("  ✓ No sessions open.")
            return {}
        it = "it" if sessions.total(found) == 1 else "them"
        ctx.say(f"  ! Still open: {sessions.describe(found, survey)}")
        try:
            answer = ctx.ask(f'  Close {it}, then press Enter to check again, or type "continue" to go ahead with '
                             f'{it} open: ')
        except EOFError:
            raise Stop("Stopped. Nothing was changed.") from None
        if answer.strip().lower() == "continue":
            return found


@contextmanager
def interrupt_guard(ctx):
    """While changes run, Ctrl-C asks to stop after the change in progress. The real runner starts
    each command in its own session, so the terminal's interrupt reaches only the installer."""
    import signal
    import threading
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handler(signum, frame):
        ctx.stop_requested = True
        ctx.say("  ^C  stopping once this change finishes…")

    previous = signal.signal(signal.SIGINT, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def held(ctx, path):
    """What a change says when another program holds a file it must replace, delete or move (system.InUse); for a
    folder, a file in it."""
    what = f"a file in {system.short(path, ctx.home, ctx.windows)}" if os.path.isdir(path) else system.short(path,
                                                                                                             ctx.home, ctx.windows)
    return f"another program holds {what} open: close the program that holds it, then run {ctx.again} again"


def run_steps(ctx, steps, offset, total, on_done):
    """Each change in order; the record is written as each finishes. Returns (outcome, last number, failure). A file
    another program holds open stops the change that needs it, with `held`'s text; a rerun (ctx.again) finishes."""
    with interrupt_guard(ctx):
        for i, step in enumerate(steps, offset + 1):
            try:
                kind, rec, lines = step.action(ctx)
            except StepFailed as exc:
                return "failed", i, exc
            except system.InUse as exc:
                return "failed", i, StepFailed(held(ctx, exc.path))
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                return "failed", i, StepFailed(f"{type(exc).__name__}: {exc}")
            try:
                on_done(step, kind, rec)
            except system.InUse as exc:  # the change is made, but the record can't say so yet: a rerun sees it
                return "failed", i, StepFailed(held(ctx, exc.path))
            ctx.say(f"  ✓ {i:<2} {step.done}", *[f"       {line}" for line in lines])
            if ctx.stop_requested and i < total:
                return "stopped", i, None
    return "finished", offset + len(steps), None


def report_stop(ctx, outcome, number, total, failure, undo):
    """A failure or a Ctrl-C: what was done, and how to finish or undo it."""
    if outcome == "failed":
        ctx.say(f"  ✗ {number:<2} {failure.reason}")
        tail = [line for line in failure.output.strip().splitlines() if line.strip()][-10:]
        ctx.say(*[f"       {line}" for line in tail])
        made = number - 1
        ctx.say("", f"Stopped at change {number} of {total}: it failed, so nothing after it was made.")
        if made and undo:
            ctx.say(f"Fix the cause, then run {ctx.again} to finish, or {undo} to undo the {made} made.")
        elif made:
            ctx.say(f"Fix the cause, then run {ctx.again} to finish.")
        else:
            ctx.say(f"Fix the cause, then run {ctx.again}.")
        return 1
    ctx.say("", f"Stopped after change {number} of {total}. Each change either finished or wasn't started.",
            f"Run {ctx.again} again to finish, or {undo} to undo these {number}." if undo else
            f"Run {ctx.again} again to finish.")
    return 130


def entry(ctx, step, kind, rec, run):
    return {"step": step.id, "description": step.title, "kind": kind, "record": rec, **step.meta,
            "at": ctx.iso_now(), "run": run}


def verify(ctx, survey, plan):
    """The installed `kaiusap setup`, shown. Returns its items, or None when it didn't run."""
    ctx.say("", "Verifying: kaiusap setup")
    argv = [ctx.kaiusap_bin, "setup", "--json"]
    if survey.opencode:
        argv += ["--opencode", str(survey.opencode["provider"])]
        if survey.opts.opencode_command:
            argv += ["--opencode-command", survey.opts.opencode_command]
        if survey.opts.opencode_config:
            argv += ["--opencode-config", survey.opts.opencode_config]
    try:
        code, out = ctx.run(argv, VERIFY_LIMIT)
        items = json.loads(out)["items"] if code == 0 else None
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        ctx.say(f"  ✗ kaiusap setup didn't run ({type(exc).__name__})")
        return None
    if not isinstance(items, list):
        ctx.say(f"  ✗ kaiusap setup exited {code}")
        return None
    # An item of a part the check skipped is shown as the check showed the part: skipped, with setup's detail.
    skipped = {display_name(part) for part in survey.skipped - {"tmux"}}
    skipped |= {TMUX_ITEM, PANE_TITLES_ITEM} if "tmux" in survey.skipped else set()
    for item in items:
        name = item.get("item")
        if item.get("done") and name in skipped:
            ctx.say(*checks.Line("skip", name, item.get("detail") or "").render())
        elif item.get("done"):
            ctx.say(f"  ✓ {name}")
        elif name == APPROVAL_ITEM:
            ctx.say(f"  → {name:<22} waiting on you, below")
        elif name == TMUX_ITEM:
            ctx.say(f"  ! {name}   {item.get('detail') or ''}".rstrip())
        else:
            ctx.say(f"  ✗ {name}   {item.get('detail') or ''}".rstrip())
    return items


def approval_entry(survey, hooks_again, items):
    """The closing's reminder to approve kaiusap's hooks in Codex, for an install, an upgrade and a rollback alike:
    when `kaiusap setup` (`items`, None when it didn't run) finds no approval recorded, or when this run changed
    Codex's copy of the plugin so that Codex asks about its hooks again (`hooks_again`, from plan.hooks_again).
    Its action is kaiusap's own fix for that setup item. None when there is nothing to approve."""
    if not survey.codex:
        return None
    waiting = any(i.get("item") == APPROVAL_ITEM and not i.get("done") for i in items or [])
    if not waiting and not hooks_again:
        return None
    from kaiusap.adapters.codex import APPROVAL_FIX
    return [APPROVAL_FIX[0].upper() + APPROVAL_FIX[1:]]


REOPEN = "Reopen your sessions. kaiusap sessions prints the exact command for each."


def reopen_entries(survey, plan, found, left, command, old=None, new=None):
    """The closing's entries for bringing back the sessions `command` ("install", "upgrade", "rollback" or
    "uninstall") affected: `found` is what was open before the plan, `left` what was still open when the changes
    began, `old` and `new` an upgrade's builds. A kind that couldn't be counted is listed: it may have been open."""
    if command == "rollback":
        return [[REOPEN]]
    if command == "upgrade":
        entry = [REOPEN]
        if sessions.total(left):
            running, installed = named_builds(old, new)
            entry.append(f"Still running {running}: {sessions.describe(left, survey)}; restart each to load "
                         f"{installed}.")
        return [entry]
    if command == "uninstall":
        entries = []
        ids = {s.id for s in plan.steps}
        if "undo-claude" in ids:
            entries.append(["Restart open Claude Code sessions, or run /reload-plugins in each."])
        if "undo-opencode-link" in ids and survey.opencode:
            if survey.opencode["provider"] == 1:
                entries.append(["Quit and reopen open OpenCode sessions: each keeps kaiusap's plugin until it quits."])
            else:
                opencode = system.shell_path(survey.opencode["command"], survey.ctx.home, survey.ctx.windows)
                entries.append([f"Restart OpenCode's service when it suits you ({opencode} service "
                                "restart): it keeps kaiusap's plugin loaded until then."])
        return entries

    def was_open(kind):
        return found is None or found.get(kind, 1) > 0
    lines = ["Bring open sessions back. kaiusap sessions prints the exact command for each."]
    if survey.claude and was_open("claude"):
        lines.append("Claude Code: restart it, or run /reload-plugins in it")
    if survey.codex and was_open("codex"):
        lines += ["Codex: open terminals reconnect by themselves; for any other thread,",
                  "       cd <its folder> && codex resume <thread id>"]
    if survey.opencode and was_open("opencode"):
        opencode = system.shell_path(survey.opencode["command"], survey.ctx.home, survey.ctx.windows)
        if survey.opencode["provider"] == 1:
            lines.append(f"OpenCode: quit each open session, then cd <its folder> && {opencode} -s <id>")
        else:
            lines += ["OpenCode: open terminals reconnect by themselves; to reopen one,",
                      f"          cd <its folder> && {opencode} --session <id>"]
    return [lines] if len(lines) > 1 else []


def handles_given(ctx):
    """Whether the store already has a handle taken: a kaiusap installed before the installer (no record) whose
    sessions have names, so "say who it is" would be noise. A store it can't read counts as none."""
    try:
        from kaiusap.store import Store
        return next(iter(Store(ctx.kaiusap_home).rows("handles.jsonl")), None) is not None
    except Exception:
        return False


def setup_leftovers(ctx, items, plan):
    """`setup` items still missing after the install that only the user can fix, as closing entries."""
    out = []
    for item in items or []:
        name = item.get("item")
        if item.get("done") or name in {APPROVAL_ITEM, TMUX_ITEM, PANE_TITLES_ITEM} | plan.left:
            continue  # a closing note from the plan already covers it
        if name == LAUNCHED_ITEM and ctx.kaiusap_bin.exists():
            if ctx.windows:
                out.append(["To run kaiusap by name in a terminal, add "
                            f"{system.short(ctx.bin_dir, ctx.home, ctx.windows)} to your user PATH yourself"])
            else:
                out.append([f"Put {system.short(ctx.bin_dir, ctx.home, ctx.windows)} on your shell's PATH, so kaiusap "
                            "runs there: uv tool update-shell"])
            continue
        out.append([f"kaiusap setup still reports {name} missing" + (f": {item['detail']}" if item.get("detail") else ""),
                    *(item.get("command") or "").splitlines()])
    return out


def closing(ctx, heading, entries, footer=()):
    """One list of what only the user can do."""
    entries = [e for e in entries if e]
    n = len(entries)
    count = NUMBERS[n] if n < len(NUMBERS) else str(n)
    if not n:
        ctx.say("", f"{heading}. Nothing is left for you to do.")
    else:
        ctx.say("", f"{heading}. {count} thing{'s' if n != 1 else ''} only you can do:")
        for i, (first, *more) in enumerate(entries, 1):
            ctx.say(f"  {i}  {first}", *[f"     {line}" for line in more])
    if footer:
        ctx.say("", *footer)


# ----- install, upgrade, resume ---------------------------------------------------------------------------------

def windows_launcher_unknown(ctx, rec):
    """Windows: a kaiusap.exe in ~/.local/bin that no install record lists isn't the installer's to replace."""
    if not ctx.windows or not ctx.kaiusap_bin.exists():
        return False
    return not any(change["step"] == "launcher" for change in records.live_changes(rec))


def install(ctx, opts):
    rec = records.load(ctx)
    resumed = rec is not None and not records.finished(rec)
    if windows_launcher_unknown(ctx, rec):
        raise Stop(f"{system.short(ctx.kaiusap_bin, ctx.home, ctx.windows)} is there, and no install record lists it, "
                   "so I left it. Move it aside, "
                   f"then run {ctx.again} again. Nothing was changed.")
    survey = checks.Survey(ctx, opts)
    checkout = survey.checkout
    ctx.say(f"kAIusap installer {checkout['version']}")
    mode, old = "install", None
    if resumed:
        done = records.run_changes(rec)
        at = done[-1]["at"] if done else rec.get("started_at")
        what = "an upgrade" if rec.get("previous") else "an install"
        ctx.say(f"You stopped {what} at {when(ctx, at)} after {len(done)} of {rec.get('planned') or len(done)} "
                "changes. Picking up from there.")
        if rec.get("previous"):
            mode, old = "upgrade", rec["previous"]
    elif records.finished(rec):
        installed = records.build(rec)
        if checks.same_build(installed, checkout):
            ctx.say(f"kaiusap {label(checkout)} was installed from this checkout. Checking that every piece "
                    "is in place." if not survey.current else
                    f"kaiusap {label(checkout)} is installed, the same as this checkout. Checking that every "
                    "piece is in place.")
        else:
            mode, old = "upgrade", installed
            ctx.say(f"kaiusap {label(old)} is installed. This upgrades it to {label(checkout)}.")
    ctx.say("", "Checking this machine again. Nothing is changed yet." if resumed else
            "Checking this machine. Nothing is changed yet.")
    show_lines(ctx, survey.lines)
    if survey.problems:
        n = survey.problems
        ctx.say("", f"{n} problem{'s' if n != 1 else ''}. Nothing was changed.",
                f"Fix them, then run {ctx.again} again.")
        return 1
    checks.stop_without_provider(survey)
    plan = plans.build(ctx, survey, opts, mode, rec if resumed else None)
    if resumed:
        for change in records.run_changes(rec):
            if change["step"] in plan.present:
                ctx.say(f"  ✓ {done_text(change):<38} done earlier")
    offset = len(records.run_changes(rec)) if resumed else 0
    if not plan.steps:
        ctx.say("", "Everything is in place. Nothing to change.")
        if resumed:
            rec["finished_at"] = ctx.iso_now()
            records.save(ctx, rec)
        if plan.closing:
            closing(ctx, "Nothing to install", plan.closing)
        return 0
    found = sessions.count(ctx, survey)
    before(ctx, survey, plan, found, mode, old, checkout)
    unchanged = [f"No change needed: {', '.join(plan.unchanged)}."] if mode == "upgrade" and plan.unchanged else []
    total = offset + len(plan.steps)
    show_plan(ctx, plan.steps, offset, changes_header(len(plan.steps), resumed), unchanged)
    show_left(ctx, plan.closing)
    if not confirm(ctx, opts):
        return 0
    left = wait_for_sessions(ctx, survey, found)
    if resumed:
        run_record = rec
    elif mode == "upgrade":
        old_store = survey.store[0] if survey.store else None
        previous = {**records.build(rec), "store_backup": None, "store_format": old_store, "run": rec.get("run"),
                    "started_at": rec.get("started_at"), "finished_at": rec.get("finished_at"),
                    "planned": rec.get("planned"), "upgraded_at": None, "upgrade_run": None}
        if ctx.windows:
            # the version folder this upgrade replaces: kept, so that a rollback can make it current again
            from . import versions
            replaced = versions.current(ctx)
            previous["folder"] = replaced.name if replaced else None
        run_record = records.new(ctx, checkout, ctx.repo, previous, rec["changes"])
        previous["upgraded_at"], previous["upgrade_run"] = run_record["started_at"], run_record["run"]
    else:
        run_record = records.new(ctx, checkout, ctx.repo, rec.get("previous") if rec else None,
                                 rec["changes"] if rec else ())
    run_record["planned"] = total
    run = run_record["run"]

    def on_done(step, kind, result):
        run_record["changes"].append(entry(ctx, step, kind, result, run))
        if step.id == "store-backup" and run_record.get("previous") and mode == "upgrade":
            run_record["previous"]["store_backup"] = result["backup"]
        records.save(ctx, run_record)

    ctx.say("")
    outcome, number, failure = run_steps(ctx, plan.steps, offset, total, on_done)
    if outcome != "finished":
        return report_stop(ctx, outcome, number, total, failure, RUN["uninstall"])
    run_record["finished_at"] = ctx.iso_now()
    records.save(ctx, run_record)
    items = verify(ctx, survey, plan)
    entries = []
    approval = approval_entry(survey, plans.hooks_again(plan.steps), items)
    if approval:
        entries.append(approval)
    entries += reopen_entries(survey, plan, found, left, mode, old, checkout)
    if mode != "upgrade":
        if not records.finished(rec) and not (rec or {}).get("previous") and not handles_given(ctx):
            names = ", ".join(f'"you are {NAME_EXAMPLES[p]}"' for p in survey.providers)
            entries.append([f"In each session, say who it is: {names}"])
    entries += plan.closing
    entries += setup_leftovers(ctx, items, plan)
    if mode == "upgrade":
        closing(ctx, f"Upgraded to {checkout['version']}", entries, [f"If something's wrong: {RUN['rollback']}"])
    else:
        closing(ctx, "Installed", entries, ["Check any time with: kaiusap setup", f"Undo with: {RUN['uninstall']}"])
    return 0


def done_text(change):
    """A change from an earlier run, as the check names it."""
    names = {"kaiusap": "kaiusap installed", "claude-marketplace": plans.CLAUDE_MARKETPLACE,
             "claude-plugin": "kaiusap@kaiusap in Claude Code", "claude-enable": "kaiusap@kaiusap enabled in Claude Code",
             "codex-marketplace": "kaiusap marketplace in Codex", "codex-plugin": "kaiusap@kaiusap in Codex",
             "codex-title": "thread-id in Codex's terminal title", "opencode-link": "OpenCode plugin linked",
             "opencode-mcp": MCP_ITEM, "opencode2-command": "opencode2_command set",
             "store-backup": "store backed up", "store-migrate": "store format updated",
             "version": "kaiusap built", "plugins": "kaiusap's plugins folder in place", "launcher": "kaiusap launcher in place",
             "current": "the version that starts", "removal": "old versions removed"}
    return names.get(change["step"], change.get("description") or change["step"])


# ----- uninstall --------------------------------------------------------------------------------------------------

UNDOES = {"undo-claude": {"claude-plugin", "claude-marketplace", "claude-enable"},
          "undo-codex": {"codex-plugin", "codex-marketplace"}, "undo-codex-title": {"codex-title"},
          "undo-opencode-mcp": {"opencode-mcp"}, "undo-opencode2-command": {"opencode2-command"},
          "undo-opencode-link": {"opencode-link"},
          "undo-kaiusap": {"kaiusap", "version", "plugins", "current", "launcher", "removal"}}


# What the installer adds, removed by hand, for an uninstall with no record to go by: the providers' lines, the same
# everywhere, then what each platform adds.
BY_HAND_PROVIDERS = """To remove kaiusap by hand, run the lines for the tools you use, in this order:
  claude plugin uninstall kaiusap@kaiusap
  claude plugin marketplace remove kaiusap
  codex plugin remove kaiusap@kaiusap
  codex plugin marketplace remove kaiusap
  codex app-server daemon restart"""
BY_HAND_ELSEWHERE = """  rm ~/.config/opencode/plugin/kaiusap.ts      (OpenCode 1)
  rm ~/.config/opencode/plugins/kaiusap        (OpenCode 2)
  uv tool uninstall kaiusap
Then remove these by hand:
  "thread-id" from [tui] terminal_title in ~/.codex/config.toml
  the kaiusap@kaiusap entries under hooks.state in ~/.codex/config.toml
  mcp.kaiusap (OpenCode 1) or mcp.servers.kaiusap (OpenCode 2) from ~/.config/opencode/opencode.json"""
BY_HAND_WINDOWS = """Then delete ~\\.local\\bin\\kaiusap.exe and the folder ~\\.local\\share\\kaiusap\\,
and remove these by hand:
  "thread-id" from [tui] terminal_title in ~\\.codex\\config.toml
  the kaiusap@kaiusap entries under hooks.state in ~\\.codex\\config.toml"""
BY_HAND_STORE = "~/.kaiusap/ holds every message and record; delete it only if you want them gone."


def by_hand(ctx):
    return "\n".join([BY_HAND_PROVIDERS, BY_HAND_WINDOWS if ctx.windows else BY_HAND_ELSEWHERE, BY_HAND_STORE])


def uninstall(ctx, opts):
    rec = records.load(ctx)
    checkout = checks.checkout_build(ctx)
    ctx.say(f"kAIusap uninstaller {checkout['version']}")
    home = ctx.kaiusap_home
    # What an earlier uninstall left of the store, as a program still held a file in it: deleted first, record or
    # not, as a reinstall since then may have made a new store and record.
    remainders = sorted(home.parent.glob(f"{system.REMOVING}{home.name}-*"))
    for remainder in remainders:
        left = system.delete_tree(remainder)
        ctx.say(f"  ✓ Deleted {system.short(remainder, ctx.home, ctx.windows)}/, what an earlier uninstall left of "
                f"{system.short(home, ctx.home, ctx.windows)}/"
                if not left else f"  ✗ Kept {system.short(remainder, ctx.home, ctx.windows)}/: {held(ctx, remainder)}")
    if rec is None and remainders:
        return 1 if any(os.path.lexists(r) for r in remainders) else 0
    if rec is None:
        raise Stop(f"There's no install record ({system.short(records.path(ctx), ctx.home, ctx.windows)}), so I can't "
                   "tell what the installer "
                   "added. Nothing was changed.\n" + by_hand(ctx))
    survey = checks.Survey(ctx, opts, requirements=False)
    plan = plans.uninstall(ctx, survey, rec)
    found = sessions.count(ctx, survey)
    before(ctx, survey, plan, found, "uninstall")
    store_line = STORE_ASK.format(home=system.short(ctx.kaiusap_home, ctx.home, ctx.windows))
    total = len(plan.steps) + 1
    show_plan(ctx, plan.steps, 0, changes_header(total))
    ctx.say(f" {total:>2}  {store_line}")
    if not confirm(ctx, opts):
        return 0
    wait_for_sessions(ctx, survey, found)
    rec.setdefault("uninstall", {"started_at": ctx.iso_now(), "done": []})
    kept = []  # Windows: what the removal of kaiusap's own files kept, as a running kaiusap uses it

    def on_done(step, kind, result):
        rec["uninstall"]["done"].append(step.id)
        if step.id == "undo-kaiusap" and isinstance(result, dict) and (
                result.get("in_use") or result.get("left") or result.get("busy")):
            kept.append(step.id)  # its changes stay live, so that the next --uninstall plans it again
            records.save(ctx, rec)
            return
        for change in rec["changes"]:
            if change["step"] in UNDOES.get(step.id, ()) and not change.get("undone_at"):
                change["undone_at"] = ctx.iso_now()
        records.save(ctx, rec)

    ctx.say("")
    outcome, number, failure = run_steps(ctx, plan.steps, 0, total, on_done)
    if outcome != "finished":
        return report_stop(ctx, outcome, number, total, failure, None)
    if kept:
        # Deleting the store would delete the record a rerun needs: it is asked about once nothing else is left.
        tokens = delete_tokens(ctx)
        records.save(ctx, rec)
        ctx.say(f"  ✓ {total:<2} Kept {system.short(home, ctx.home, ctx.windows)}/ for now: once nothing uses what was "
                "kept above, run "
                f"{ctx.again} again; it removes that, then asks about {system.short(home, ctx.home, ctx.windows)}/")
        if tokens:
            ctx.say(f"       Its inbox tokens aren't deleted yet: {held(ctx, tokens[0])}")
        closing(ctx, "Uninstalled, all but what was kept above", reopen_entries(survey, plan, found, None, "uninstall"))
        return 0
    ctx.say(f"  ? {system.short(ctx.kaiusap_home, ctx.home, ctx.windows)}/ holds every message and record. Deleting it "
            "can't be undone.")
    try:
        answer = ctx.ask("     Delete it? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        answer = ""  # the default: kept
    if answer.strip().lower() in {"y", "yes"}:
        # On Windows the store is moved aside first, so a file another program holds open deletes nothing; a part
        # it still holds after the move is named, and the next --uninstall deletes it.
        try:
            left = system.delete_tree(home)
        except system.InUse as exc:
            ctx.say(f"  ✗ {total:<2} Kept {system.short(home, ctx.home, ctx.windows)}/: {held(ctx, exc.path)}")
            return 1
        ctx.say(f"  ✓ {total:<2} Deleted {system.short(home, ctx.home, ctx.windows)}/" if not left else
                f"  ✓ {total:<2} Deleted {system.short(home, ctx.home, ctx.windows)}/, all but "
                f"{system.short(left, ctx.home, ctx.windows)}/: {held(ctx, left)}")
    else:
        # The inbox tokens go with kaiusap: nothing kept is a secret. One a running session still holds is named, and
        # the record stays, so that the next --uninstall deletes it.
        tokens = delete_tokens(ctx)
        for change in rec["changes"]:
            change.setdefault("undone_at", ctx.iso_now())
        if tokens:
            records.save(ctx, rec)
            ctx.say(f"  ✓ {total:<2} Kept {system.short(home, ctx.home, ctx.windows)}/; its inbox tokens aren't "
                    "deleted yet: "
                    f"{held(ctx, tokens[0])}")
        else:
            rec["uninstall"]["finished_at"] = ctx.iso_now()
            records.save(ctx, rec)
            # The next ./install.sh is a fresh install; the record is kept beside it, renamed.
            system.replace(records.path(ctx), records.path(ctx).with_name(f"install.uninstalled-{ctx.stamp}.json"))
            ctx.say(f"  ✓ {total:<2} Kept {system.short(home, ctx.home, ctx.windows)}/")
    closing(ctx, "Uninstalled", reopen_entries(survey, plan, found, None, "uninstall"))
    return 0


def delete_tokens(ctx):
    """The store's inbox tokens go with kaiusap: nothing kept is a secret. Returns those a running session still
    holds, which are named, and which the next --uninstall deletes."""
    held_tokens = []
    for name in plans.TOKEN_FILES:
        try:
            system.delete(ctx.kaiusap_home.joinpath(*name.split("/")), missing_ok=True)
        except system.InUse as exc:
            held_tokens.append(exc.path)
    return held_tokens


# ----- rollback ---------------------------------------------------------------------------------------------------

@contextmanager
def worktree(ctx, commit):
    """The checkout at `commit`, in a temporary git worktree, removed after."""
    parent = Path(tempfile.mkdtemp(prefix="kaiusap-rollback-", dir=ctx.environ.get("TMPDIR") or None))
    tree = parent / "kaiusap"
    plans.run_or_fail(ctx, ["git", "-C", ctx.repo, "worktree", "add", "--detach", tree, commit], plans.COMMAND_LIMIT)
    try:
        yield tree
    finally:
        try:
            ctx.run(["git", "-C", ctx.repo, "worktree", "remove", "--force", tree], 60)
        except (OSError, subprocess.SubprocessError):
            pass
        shutil.rmtree(parent, ignore_errors=True)


def lost_messages(ctx, backup):
    """Messages in the store now that the backup doesn't hold, oldest first: (created, from, to, subject)."""
    held = {p.name for p in (backup / "messages").glob("*.json")} if (backup / "messages").is_dir() else set()
    out = []
    for path in sorted((ctx.kaiusap_home / "messages").glob("*.json")):
        if path.name.startswith(".") or path.name in held:
            continue
        try:
            message = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            message = {}
        sender = (message.get("from") or {}).get("handle") or "?"
        recipient = (message.get("to") or {}).get("handle") or "?"
        out.append((message.get("created") or "", sender, recipient, message.get("subject") or ""))
    return sorted(out)


def rollback(ctx, opts):
    rec = records.load(ctx)
    checkout = checks.checkout_build(ctx)
    ctx.say(f"kAIusap installer {checkout['version']}")
    previous = (rec or {}).get("previous")
    if not previous:
        raise Stop("There's nothing to roll back to: only an upgrade records the version it replaced, and the install "
                   "record names none. Nothing was changed.")
    if not previous.get("commit"):
        raise Stop(f"The install record names no commit for {previous.get('version')}, so I can't reinstall it. "
                   "Nothing was changed.")
    folder = windows_rollback_folder(ctx, rec) if ctx.windows else None
    now = records.build(rec)
    ctx.say(f"kaiusap {label(now)} is installed. Rolling back to {label(previous)}, the version it "
            f"replaced at {when(ctx, previous.get('upgraded_at'))}.")
    survey = checks.Survey(ctx, opts)
    # Python, uv, rustc: needed to reinstall. On Windows nothing is built: the version folder is still there.
    blocking = [line for line in survey.lines[:3] if line.mark == "bad"] if not ctx.windows else []
    if blocking:
        show_lines(ctx, blocking)
        raise Stop(f"{len(blocking)} problem{'s' if len(blocking) != 1 else ''}. Nothing was changed.")
    state = rec.setdefault("rollback", {"started_at": ctx.iso_now(), "done": []})
    done = set(state["done"])
    steps = []
    backup = previous.get("store_backup")
    if backup and "store-restore" not in done and Path(backup).is_dir():
        steps.append(restore_step(ctx, Path(backup)))
    if ctx.windows:
        # The version folder is put back in place as an install puts a built one: nothing is built.
        steps += plans.placement_steps(ctx, folder, lambda: folder, label(previous), skip=done)[0]
    elif "kaiusap" not in done and not checks.same_build(survey.installed, previous):
        steps.append(plans.Step("kaiusap", f"Reinstall kaiusap {previous['version']}",
                                f"kaiusap {previous['version']} installed", reinstall_action(previous["commit"])))
    codex_plugin = False
    if survey.codex:
        from kaiusap.adapters.codex import CodexAdapter
        from kaiusap.setup import read_toml
        codex_home = ctx.home / ".codex"
        codex_plugin = CodexAdapter.setup_plugin(survey.codex["setup"], codex_home,
                                                 read_toml(codex_home / "config.toml"))["done"]
    if codex_plugin and "codex-plugin" not in done:
        # Codex keeps its own copy of the plugin. On Windows the marketplace is the plugins folder, which holds the
        # version's plugins by then, so the copy is refreshed only when it differs from them.
        if not ctx.windows:
            steps.append(plans.codex_refresh_step(previous["version"], codex_refresh_action(previous["commit"]),
                                                  notes=[plans.HOOKS_AGAIN]))
        elif plans.codex_cache_differs(ctx, folder / "plugins" / "plugins" / "codex"):
            steps.append(plans.codex_refresh_step(label(previous), notes=[plans.HOOKS_AGAIN]))
    upgraded = previous.get("upgrade_run")
    for change in records.run_changes(rec, upgraded):
        if change.get("kind") == "edit" and not change.get("undone_at") and f"undo-{change['step']}" not in done:
            steps.append(plans.undo_edit_step(ctx, change))
    program_changed = {"kaiusap", "codex-plugin", "plugins", "current", "launcher"} & ({s.id for s in steps} | done)
    if survey.codex and survey.codex["daemon"] and "codex-daemon" not in done and program_changed:
        steps.append(plans.codex_daemon_step())
    if survey.opencode and survey.opencode["provider"] == 2 and "opencode-service" not in done and program_changed:
        steps.append(plans.opencode_service_step(survey))
    found = sessions.count(ctx, survey)
    plan = plans.Plan(steps=steps)
    before(ctx, survey, plan, found, "rollback", now, previous)
    offset = len(done)
    total = offset + len(steps)
    show_plan(ctx, steps, offset, changes_header(len(steps), bool(done)))
    if not confirm(ctx, opts):
        return 0
    wait_for_sessions(ctx, survey, found)

    def on_done(step, kind, result):
        state["done"].append(step.id)
        if plans.hooks_again([step]):  # kept for the closing of a rollback that stops and is run again
            state["hooks_again"] = True
        if step.id.startswith("undo-"):
            for change in records.run_changes(rec, upgraded):
                if f"undo-{change['step']}" == step.id:
                    change["undone_at"] = ctx.iso_now()
        records.save(ctx, rec)

    ctx.say("")
    outcome, number, failure = run_steps(ctx, steps, offset, total, on_done)
    if outcome != "finished":
        return report_stop(ctx, outcome, number, total, failure, None)
    # One step back: the record is the one the upgrade replaced, without the upgrade's changes. On Windows the
    # upgrade's version folder stays listed, marked rolled back, so that the next install's removal takes it.
    kept = [c for c in rec["changes"] if c.get("run") != upgraded]
    if ctx.windows:
        kept += [{**c, "undone_at": c.get("undone_at") or ctx.iso_now()} for c in records.run_changes(rec, upgraded)
                 if c.get("step") == "version"]
    final = {**rec, **records.build(previous), "run": previous.get("run") or rec.get("run"),
             "started_at": previous.get("started_at") or rec["started_at"],
             "finished_at": previous.get("finished_at") or ctx.iso_now(), "planned": previous.get("planned"),
             "previous": None, "changes": kept}
    final.pop("rollback", None)
    records.save(ctx, final)
    entries = []
    approval = approval_entry(survey, plans.hooks_again(steps) or state.get("hooks_again", False), None)
    if approval:
        entries.append(approval)
    entries += reopen_entries(survey, plan, found, None, "rollback")
    closing(ctx, f"Rolled back to {previous['version']}", entries)
    return 0


def windows_rollback_folder(ctx, rec):
    """Windows: the version folder the last upgrade replaced, which the removal keeps; a stop when it is gone."""
    from . import versions
    name = plans.replaced_folder(rec)
    folder = versions.root(ctx) / name if name else None
    if folder is None or not folder.is_dir() or not versions.mark(folder):
        where = system.short(folder, ctx.home, ctx.windows) if folder is not None else "the install record names none"
        raise Stop(f"The version folder it replaced is gone ({where}); nothing was changed.")
    return folder


def restore_step(ctx, backup):
    kept = ctx.kaiusap_home.with_name(f"{ctx.kaiusap_home.name}.rolled-back-{ctx.stamp}")
    lost = lost_messages(ctx, backup)
    effects = []
    if lost:
        n = len(lost)
        effects.append(f"{n} message{'s' if n != 1 else ''} since the upgrade {'aren' if n != 1 else 'isn'}'t in it "
                       f"and will be lost:")
        for created, sender, recipient, subject in lost:
            try:
                at = system.local(created, "%H:%M")
            except ValueError:
                at = ""
            effects.append(f"  {sender} → {recipient}   \"{subject}\"   {at}".rstrip())
    effects.append(f"today's store is kept as {system.short(kept, ctx.home, ctx.windows)}")

    def action(ctx):
        # Windows won't move a folder while another program holds a file in it open (system.InUse): the change
        # stops with the store as it was.
        system.move_aside(ctx.kaiusap_home, kept)
        shutil.copytree(backup, ctx.kaiusap_home, symlinks=True)
        # Today's inbox tokens, never the backup's: moved, which keeps their access list, and leaves no copy behind.
        for name in plans.TOKEN_FILES:
            here, today = ctx.kaiusap_home.joinpath(*name.split("/")), kept.joinpath(*name.split("/"))
            system.delete(here, missing_ok=True)
            if today.exists():
                here.parent.mkdir(parents=True, exist_ok=True)
                system.replace(today, here)
        return "store", {"restored": str(backup), "kept": str(kept)}, []

    # Effects print right under the title, then the details: the order the mock shows (from, lost mail, kept).
    return plans.Step("store-restore", "Put back your mail and records from before the upgrade",
                      "store from before the upgrade put back", action,
                      effects=[f"from {system.short(backup, ctx.home, ctx.windows)}", *effects],
                      warn=True)


def reinstall_action(commit):
    def action(ctx):
        with worktree(ctx, commit) as tree:
            plans.run_or_fail(ctx, ["uv", "tool", "install", "--reinstall", tree], plans.COMMAND_LIMIT)
        return "command", {"commands": [["uv", "tool", "install", "--reinstall", f"<{commit} worktree>"]]}, []
    return action


def codex_refresh_action(commit):
    """Codex copies the plugin from its marketplace, which is the checkout: point it at the older tree for one
    `codex plugin add`, then back at the checkout."""
    def action(ctx):
        market = plans.MARKETPLACE
        with worktree(ctx, commit) as tree:
            plans.run_or_fail(ctx, ["codex", "plugin", "marketplace", "remove", market], plans.COMMAND_LIMIT)
            on_tree = False
            try:
                plans.run_or_fail(ctx, ["codex", "plugin", "marketplace", "add", tree], plans.COMMAND_LIMIT)
                on_tree = True
                plans.run_or_fail(ctx, ["codex", "plugin", "add", plans.PLUGIN_ID], plans.COMMAND_LIMIT)
                plans.run_or_fail(ctx, ["codex", "plugin", "marketplace", "remove", market], plans.COMMAND_LIMIT)
                on_tree = False
            finally:
                if on_tree:
                    ctx.run(["codex", "plugin", "marketplace", "remove", market])
                plans.run_or_fail(ctx, ["codex", "plugin", "marketplace", "add", ctx.repo], plans.COMMAND_LIMIT)
        return "command", {"commands": [["codex", "plugin", "add", plans.PLUGIN_ID]]}, []
    return action
