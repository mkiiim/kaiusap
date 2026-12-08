"""The plan: every change, in order, made only
from the checks. A piece already in place is not planned; a key holding something else is left alone and goes
to the closing list. The record decides nothing about what is installed; it only says which restarts a stopped
run still owes, since a restart can't be checked afterwards.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
import importlib
import ntpath
import os
from pathlib import Path
import re
import shutil
import tempfile

from kaiusap import system

from kaiusap.adapters.claude_tokens import LOCK as TOKEN_LOCK
from kaiusap.adapters.opencode_choice import MCP_ITEM
from kaiusap.build import label

from .checks import storeformat
from .context import StepFailed
from . import record as records

PLUGIN_ID = "kaiusap@kaiusap"
MARKETPLACE = "kaiusap"
DAEMON_EFFECTS = ["open Codex terminals reconnect by themselves within a couple of minutes;",
                  "a thread with no open terminal waits until you resume it"]
SERVICE_EFFECTS = ['open OpenCode terminals show "Reconnecting" and reattach;',
                   "terminals inside sessions are closed"]
CLAUDE_MARKETPLACE = "kaiusap marketplace in Claude Code"  # its step's name, here and in a resume
HOOKS_AGAIN = "Codex will ask you to approve kaiusap's hooks again"  # in a plan, when its hooks changed
# An uninstall's restart: kaiusap's server, which the daemon runs, stops with it.
UNINSTALL_DAEMON_EFFECTS = ["stops kaiusap's server; open Codex terminals reconnect within a couple of minutes"]
TITLE_DEFAULTS = ("activity", "thread-name", "project-name")
# Steps after which, in a stopped run, a restart is still owed (the restart itself can't be checked).
DAEMON_TRIGGERS = {"kaiusap", "current", "codex-marketplace", "codex-plugin", "codex-title"}
# The steps that build or install a kaiusap: "kaiusap" with uv elsewhere, "version" on Windows.
BUILDS = {"kaiusap", "version"}
SERVICE_TRIGGERS = {"kaiusap", "opencode-link", "opencode-mcp"}
COMMAND_LIMIT = None  # a change runs to its end (uv builds the hook program)


def edits():
    """`installer.edits`, the format-preserving TOML and JSON editor (built beside this module)."""
    return importlib.import_module("installer.edits")


@dataclass
class Step:
    id: str
    title: str
    done: str
    action: object  # ctx -> (kind, record, lines printed after the done line)
    details: list = field(default_factory=list)
    runs: str | None = None  # an interrupting step's command
    effects: list = field(default_factory=list)  # what it does to open sessions
    notes: list = field(default_factory=list)  # for the user, in the plan
    name: str = ""  # what the piece is called in "No change needed" and "done earlier"
    warn: bool = False  # flagged like an interrupting step, with no command (putting the store back)
    meta: dict = field(default_factory=dict)  # kept on the change's entry in install.json (an edit's file and key)

    @property
    def interrupts(self):
        return bool(self.runs or self.warn)


@dataclass
class Plan:
    steps: list = field(default_factory=list)
    unchanged: list = field(default_factory=list)  # pieces in place, by name
    closing: list = field(default_factory=list)  # [first line, *more lines] for the closing list
    left: set = field(default_factory=set)  # `setup` items a closing note already covers
    present: set = field(default_factory=set)  # step ids whose piece the checks found in place


def commands_action(*argvs, cwd=None, failed=None):
    """Each command in order; the first that fails stops the rest. `failed`: {command (tuple): ctx -> the text its
    non-zero exit says}, for a command whose failure has a known cause."""
    def action(ctx):
        for argv in argvs:
            says = (failed or {}).get(tuple(argv))
            run_or_fail(ctx, argv, COMMAND_LIMIT, cwd=cwd, failed=says and says(ctx))
        return "command", {"commands": [list(map(str, a)) for a in argvs]}, []
    return action


def run_or_fail(ctx, argv, limit, cwd=None, failed=None):
    """`argv`'s output, given `limit` seconds; StepFailed when it can't be run or fails, saying `failed` (when
    given) for a non-zero exit."""
    try:
        code, out = ctx.run(argv, limit, cwd=cwd)
    except OSError as exc:
        raise StepFailed(f"{' '.join(map(str, argv))} couldn't be run ({exc})") from None
    if code != 0:
        raise StepFailed(failed or f"{' '.join(map(str, argv))} exited {code}", out)
    return out


def edit_action(spec):
    def action(ctx):
        module = edits()
        try:
            rec = module.apply(spec, ctx.stamp)
        except module.CannotEdit as exc:
            raise StepFailed(f"{system.short(spec.file, ctx.home, ctx.windows)} can't be changed by key: "
                             f"{exc.instruction}") from None
        backup = rec.get("backup") if isinstance(rec, dict) else None
        return "edit", rec, [f"backup: {system.short(backup, ctx.home, ctx.windows)}"] if backup else []
    return action


def link_action(link, target):
    def action(ctx):
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, link)
        return "link", {"link": str(link), "target": str(target)}, []
    return action


def relink_action(link, target, old):
    """Points a link that names another checkout's plugin at this checkout's (it may lead nowhere now)."""
    def action(ctx):
        system.delete(link)
        os.symlink(target, link)
        return "link", {"link": str(link), "target": str(target), "replaced": old}, []
    return action


def edit_state(ctx, spec, plan, what, by_hand, item=None):
    """The edit's check: "present", "missing", or None after reporting a conflict or a file it can't change.
    `item` is the `setup` item that checks the same piece: its note is noted in `plan.left`, so the closing list
    doesn't repeat it from `setup`'s report."""
    module = edits()
    try:
        state = module.check(spec)
    except module.CannotEdit as exc:
        reason = str(exc) or f"{system.short(spec.file, ctx.home, ctx.windows)} can't be changed by key"
        plan.closing.append([f"{what}: {reason}, so I left it. The change, to make by hand:",
                             getattr(exc, "instruction", None) or by_hand])
        plan.left.add(item)
        return None
    if state == "conflict":
        plan.closing.append([f"{what}: {system.short(spec.file, ctx.home, ctx.windows)} already holds something else "
                             "there, so I left it.",
                             by_hand])
        plan.left.add(item)
        return None
    return state


def owed(record, triggers, restart):
    """Whether a stopped run made a change in `triggers` with no `restart` after it."""
    owing = False
    for change in records.run_changes(record):
        if change["step"] in triggers:
            owing = True
        elif change["step"] == restart:
            owing = False
    return owing


def plugin_entries(directory):
    """What Codex hashes of a plugin's folder, to compare two: each entry by its path in the folder, a folder's
    with None (empty ones too) and a file's with its bytes, leaving out __pycache__, .venv, *.pyc and *.egg-info as
    Codex does. None when an entry can't be read or is neither a folder nor a file, which Codex can't hash either."""
    entries, pending = {}, [Path(directory)]
    try:
        while pending:
            for path in pending.pop().iterdir():
                if path.name in {"__pycache__", ".venv"} or path.name.endswith((".pyc", ".egg-info")):
                    continue
                key = path.relative_to(directory).as_posix()
                if path.is_symlink():
                    return None
                if path.is_dir():
                    entries[key] = None
                    pending.append(path)
                elif path.is_file():
                    entries[key] = path.read_bytes()
                else:
                    return None
    except OSError:
        return None
    return entries


def codex_loaded_version(versions):
    """Of Codex's copies of the plugin, the one Codex loads and hashes: the folder named local when there is one, else
    the highest version. None when that can't be told here: several copies not all named major.minor.patch."""
    by_name = {v.name: v for v in versions}
    if "local" in by_name or len(versions) == 1:
        return by_name.get("local") or versions[0]
    if all(re.fullmatch(r"\d+\.\d+\.\d+", v.name) for v in versions):
        return max(versions, key=lambda v: tuple(int(part) for part in v.name.split(".")))
    return None


def codex_cache_differs(ctx, source):
    """Whether Codex would find kaiusap's plugin changed against `source`, and so ask about its hooks again: None when
    Codex holds no copy. It compares the copy Codex loads, or every copy when which one can't be told, and anything
    that can't be read counts as changed."""
    from kaiusap.adapters.codex import plugin_versions
    versions = plugin_versions(ctx.home / ".codex")
    if not versions:
        return None
    loaded = codex_loaded_version(versions)
    wanted = plugin_entries(source)
    return wanted is None or any(plugin_entries(v) != wanted for v in ([loaded] if loaded else versions))


def hooks_again(steps):
    """Whether a step among `steps` makes Codex ask about kaiusap's hooks again: the one rule for the plan's note and
    the closing's reminder, as the note on the step."""
    return any(HOOKS_AGAIN in step.notes for step in steps)


def opencode_files(directory):
    return [directory / name for name in ("opencode.json", "opencode.jsonc") if (directory / name).exists()]


def mcp_value(ctx, provider):
    if provider == 1:
        return {"type": "local", "command": [str(ctx.kaiusap_bin), "mcp", "opencode"]}
    return {"type": "local", "command": [str(ctx.kaiusap_bin), "mcp", "opencode2"], "codemode": False}


def mcp_path(provider):
    return ("mcp", "kaiusap") if provider == 1 else ("mcp", "servers", "kaiusap")


def title_spec(ctx):
    return edits().TomlListItem(file=str(ctx.home / ".codex" / "config.toml"), table=("tui",), key="terminal_title",
                                item="thread-id", aliases=("session-id",), default=TITLE_DEFAULTS)


# ----- install and upgrade ------------------------------------------------------------------------------------

def build(ctx, survey, opts, mode, stopped=None):
    """The install or upgrade plan: what the checks found missing, in order."""
    plan = Plan()
    repo = ctx.repo
    version = survey.checkout["version"]
    named = label(survey.checkout)  # version and commit: two builds can share a version number
    store_steps(ctx, survey, plan, version)
    if ctx.windows:
        windows_steps(ctx, survey, plan, named)
    elif survey.current:
        plan.unchanged.append("kaiusap")
        plan.present.add("kaiusap")
    else:
        title = (f"Upgrade kaiusap to {named}" if mode == "upgrade" else
                 f"Install kaiusap into {system.short(ctx.bin_dir, ctx.home, ctx.windows)}")
        plan.steps.append(Step("kaiusap", title, f"kaiusap {named} installed",
                               commands_action(["uv", "tool", "install", "--reinstall", repo]), name="kaiusap"))
    reinstalling = any(s.id in BUILDS for s in plan.steps) or owed(stopped, BUILDS, "codex-plugin")
    if survey.claude:
        claude_steps(ctx, survey, plan)
    if survey.codex:
        with windows_codex_files(ctx, survey) as compared:
            codex_steps(ctx, survey, plan, named, reinstalling, compared)
    if survey.opencode:
        opencode_steps(ctx, survey, plan)
    restart_steps(ctx, survey, plan, stopped)
    if survey.tmux:
        plan.closing.append(["Turn on pane titles in tmux: add the first line to ~/.tmux.conf, then run the second.",
                             *survey.tmux["command"].splitlines()])
    return plan


# ----- Windows: a version folder, the plugins folder, the launcher and current ----------------------------------

def windows_steps(ctx, survey, plan, named):
    """Build a version folder for the checkout, then put the plugins folder, `current` and the launcher in place, in
    that order, each only when it isn't already. Nothing starts the new version until `current` names it; a first
    launcher goes in only once `current` names a version it can start; and the marketplaces, planned after these, are
    registered only once the launcher their plugins name is in place. So a stop after any change leaves the kaiusap
    that worked before working, or none."""
    from . import versions
    build = survey.checkout
    folder = versions.matching(ctx, build)

    def built():
        found = versions.matching(ctx, build)
        if found is None:
            raise StepFailed(f"the version built for kaiusap {named} isn't in "
                             f"{system.short(versions.root(ctx), ctx.home, ctx.windows)}")
        return found

    def make(ctx):
        made = versions.build(ctx, ctx.repo, ctx.install_python, build)
        return "version", {"folder": str(made)}, [system.short(made, ctx.home, ctx.windows)]

    if folder is None:
        plan.steps.append(Step("version", f"Build kaiusap {named}", f"kaiusap {named} built", make,
                               [f"into a new folder in {system.short(versions.root(ctx), ctx.home, ctx.windows)}"],
                               name="kaiusap's version folder"))
    else:
        plan.present.add("version")
    steps, present = placement_steps(ctx, folder, built, named)
    plan.steps += steps
    plan.present |= present
    if not plan.steps:
        plan.unchanged.append("kaiusap")
    windows_removal(ctx, plan, folder)


def placement_steps(ctx, folder, built, named, skip=()):
    """Windows: the steps that put a version folder in place, in order: its plugins in the plugins folder, then
    `current`, then the launcher, each only when it isn't in place already. `folder` is the version folder as it is
    now (None while it is still to be built), `built()` the folder once the changes run. An install and a rollback both
    use them; a rollback passes the steps it has done as `skip`. Returns (steps, the pieces already in place)."""
    from . import plugin_folder, versions
    root = plugin_folder.root(ctx)
    steps, present = [], set()

    def place_plugins(ctx):
        done = plugin_folder.place(ctx, built() / "plugins", root)
        changed = len(done["added"]) + len(done["replaced"]) + len(done["removed"])
        return "plugins", {"target": str(root), "from": built().name, **done}, (
            [] if done["made"] else [f"{changed} file{'s' if changed != 1 else ''} changed"])

    def place_launcher(ctx):
        aside = versions.place_launcher(ctx, built())
        return "launcher", {"path": str(ctx.kaiusap_bin), "from": built().name,
                            "aside": str(aside) if aside else None}, []

    def name_current(ctx):
        previous = versions.current(ctx)
        versions.set_current(ctx, built())
        return "current", {"name": built().name, "previous": previous.name if previous else None}, []

    in_place = folder is not None and (root / plugin_folder.MADE).is_file() and (
        plugin_folder.files(root) == plugin_folder.files(folder / "plugins"))
    if in_place:
        present.add("plugins")
    elif "plugins" not in skip:
        steps.append(Step("plugins", f"Put kaiusap's plugins in {system.short(root, ctx.home, ctx.windows)}",
                          "plugins folder in place",
                          place_plugins, ["only the files that differ are replaced"] if root.exists() else [],
                          name="kaiusap's plugins folder"))
    if folder is not None and versions.current(ctx) == folder:
        present.add("current")
    elif "current" not in skip:
        steps.append(Step("current", f"Make kaiusap {named} the version that starts", f"kaiusap {named} is current",
                          name_current, name="current version"))
    try:
        same_launcher = folder is not None and ctx.kaiusap_bin.read_bytes() == versions.launcher(folder).read_bytes()
    except OSError:
        same_launcher = False
    if same_launcher:
        present.add("launcher")
    elif "launcher" not in skip:
        steps.append(Step("launcher",
                          f"Put the kaiusap launcher at {system.short(ctx.kaiusap_bin, ctx.home, ctx.windows)}",
                          "launcher in place", place_launcher,
                          ["one that is running is set aside first"] if ctx.kaiusap_bin.exists() else [],
                          name="kaiusap launcher"))
    return steps, present


def codex_refresh_step(named, action=None, notes=()):
    """The step that refreshes Codex's own copy of the plugin to the version `named`: `codex plugin add` from the
    marketplace, or `action` where the plugin source has to be put in place around it."""
    return Step("codex-plugin", f"Refresh the Codex plugin to {named}", f"Codex plugin refreshed to {named}",
                action or commands_action(["codex", "plugin", "add", PLUGIN_ID]), notes=list(notes),
                name="Codex plugin")


def windows_removal(ctx, plan, folder):
    """Remove old version folders: every one the records list but the folder `current` will name and the one the last
    upgrade replaced, and the leftovers of stopped builds and removals. Planned whenever there is any."""
    from . import versions
    rec = records.load(ctx) or {}
    now = versions.current(ctx)
    keep = {now.name} if now else set()
    if folder is not None:
        keep.add(folder.name)
    if now is None or folder == now:
        # current stays as it is, so the folder the last upgrade replaced is kept; a run that makes another folder
        # current replaces the one current now, kept above
        keep.add(replaced_folder(rec))
    keep.discard(None)
    listed = {Path(change["record"]["folder"]).name for change in rec.get("changes", ())
              if change.get("step") == "version" and isinstance(change.get("record"), dict)
              and isinstance(change["record"].get("folder"), str)}
    asides = [change["record"]["aside"] for change in rec.get("changes", ())
              if change.get("step") == "launcher" and isinstance(change.get("record"), dict)
              and isinstance(change["record"].get("aside"), str)]
    found = versions.removable(ctx, keep, listed)
    files = [path for path, _ in versions.leftover_files(ctx, asides)]
    if not found and not files:
        return
    old = sum(1 for f in found if f.name in listed)
    left = len(found) - old + len(files)
    parts = [f"{old} old version{'s' if old != 1 else ''}" if old else "",
             f"{left} leftover{'s' if left != 1 else ''} of earlier installs" if left else ""]
    what = " and ".join(part for part in parts if part)
    places = sorted(({versions.root(ctx)} if found else set()) | {path.parent for path in files})
    beside = " and ".join(system.short(where, ctx.home, ctx.windows) for where in places)
    plan.steps.append(removal_step(ctx, "removal", f"Remove {what} ({size_text([*found, *files])})", "old versions",
                                   [f"from {beside}; one still in use is kept for a later install"], keep, listed,
                                   asides))


def size_text(paths):
    """What a removal frees, for its title: everything in `paths`, files and folders, "under 1 MB" or in MB."""
    megabytes = sum(file_size(path) for path in paths) / 2**20
    return "under 1 MB" if megabytes < 1 else f"{round(megabytes)} MB"


def windows_kaiusap_removal(ctx):
    """Windows, at uninstall: the step that removes all of kaiusap's own files still on disk (versions.remove with
    `everything`), or None when there are none."""
    from . import plugin_folder, versions
    items = versions.everything_items(ctx)  # the list remove() itself takes
    if not items:
        return None
    plugins = plugin_folder.root(ctx)
    what = everything_named(ctx, items)
    details = [f"from {system.short(ctx.kaiusap_bin.parent, ctx.home, ctx.windows)} and "
               f"{system.short(plugins.parent, ctx.home, ctx.windows)}; one still in use is kept, "
               f"and {ctx.again} run again removes it"]
    if os.path.lexists(plugins) and not (plugins / plugin_folder.MADE).is_file():
        details.append(f"{system.short(plugins, ctx.home, ctx.windows)} isn't the installer's, so it is left")
    return removal_step(ctx, "undo-kaiusap", f"Remove kaiusap's {what} ({size_text([p for p, _ in items])})",
                        "kaiusap", details, what=what)


def everything_named(ctx, items):
    """What an uninstall's items are, named for its title and done line: only what is there."""
    from . import plugin_folder, versions
    plugins, root = plugin_folder.root(ctx), versions.root(ctx)
    version = [path for path, kind in items if kind == "folder" and versions.NAME.fullmatch(path.name)]
    named = {plugins, ctx.kaiusap_bin, root / versions.CURRENT, root / versions.LOCK, *version}  # current and the
    # lock go with the version folders; any other folder in versions/, or anything else, is a leftover
    names = [f"version folder{'s' if len(version) != 1 else ''}"] if version else []
    names += ["plugins folder"] if any(path == plugins for path, _ in items) else []
    names += ["launcher"] if any(path == ctx.kaiusap_bin for path, _ in items) else []
    names += ["leftovers"] if any(path not in named for path, _ in items) else []
    names = names or ["leftovers"]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def removal_step(ctx, step_id, title, name, details, keep=(), listed=(), asides=(), what=None):
    """The one step that runs versions.remove: the install's removal of old versions, or with `what` (what
    everything_named calls the items) the uninstall's removal of all of kaiusap's own files. Whatever it keeps, as a
    running kaiusap uses it, is named with the command that removes it once that has stopped (ctx.again); a busy
    build lock leaves everything as it was."""
    from . import versions

    def remove(ctx):
        done = versions.remove(ctx, keep, listed, asides, everything=what is not None)
        step.done = removal_done(done, what)  # what happened, printed once this returns
        lines = [f"kept {shown(ctx, item)}: a running kaiusap still uses it; run {ctx.again} again once it has "
                 "stopped to remove it" for item in done["in_use"]]
        if done["busy"]:
            lines.append(versions.busy(ctx))
        return "removal", done, lines

    step = Step(step_id, title, "removed", remove, details, name=name)
    return step


def removal_done(done, what=None):
    """The removal's done line: what it removed, and what it kept. Folders are named by name and files by path, so
    the old versions and the leftovers are counted apart. An uninstall's names kaiusap's own files as `what` does
    (everything_named)."""
    removed, kept = done["removed"] + done["left"], len(done["in_use"])
    if what is not None:
        if done["busy"]:
            return f"kaiusap's {what}: left in place"
        if kept:
            return f"kaiusap removed, all but {kept} item{'s' if kept != 1 else ''} still in use"
        return f"kaiusap's {what} removed"
    if done["busy"]:
        return "old versions and leftovers: left in place"
    if kept:
        return f"old versions and leftovers: {len(removed)} removed, {kept} kept"
    old = sum(1 for item in removed if not is_path(item))
    left = len(removed) - old
    parts = [f"{old} old version{'s' if old != 1 else ''}" if old else "",
             f"{left} leftover{'s' if left != 1 else ''}" if left else ""]
    return " and ".join(part for part in parts if part) + " removed" if removed else "nothing was left to remove"


def is_path(item):
    """A removed or kept file, as a full path; a version folder is named by its name alone."""
    return "\\" in item or "/" in item


def shown(ctx, item):
    return system.short(Path(item), ctx.home, ctx.windows) if is_path(item) else item


def file_size(path):
    """A leftover's size: a file's own, or everything in a leftover folder (.incomplete-<pid>-<ms>)."""
    from . import versions
    try:
        return versions.size(path) if path.is_dir() else path.stat().st_size
    except OSError:
        return 0


def replaced_folder(rec):
    """The folder the last upgrade replaced: as the upgrade recorded it, or else as its switch of `current` did."""
    previous = rec.get("previous") or {}
    if previous.get("folder"):
        return previous["folder"]
    switches = [change["record"].get("previous") for change in rec.get("changes", ())
                if change.get("step") == "current" and isinstance(change.get("record"), dict)]
    return switches[-1] if switches else None


@contextmanager
def windows_codex_files(ctx, survey):
    """Windows: the Codex plugin files this install puts in the plugins folder, for comparing with Codex's copy. They
    are the built version's; for a version still to be built they are generated now into a temporary folder, removed
    after, which also checks before any change that the checkout's plugin files can be generated. None elsewhere."""
    if not ctx.windows:
        yield None
        return
    from . import plugins, versions
    folder = versions.matching(ctx, survey.checkout)
    if folder is not None:
        yield folder / "plugins" / "plugins" / "codex"
        return
    made = Path(tempfile.mkdtemp(prefix="kaiusap-plugins-", dir=ctx.environ.get("TMP") or None))
    try:
        plugins.generate(ctx.repo, str(ctx.kaiusap_bin), made / "plugins")
        yield made / "plugins" / "plugins" / "codex"
    finally:
        shutil.rmtree(made, ignore_errors=True)


# A Claude session's inbox token on Windows, and its lock, as kaiusap.adapters.claude_tokens keeps them: in one file
# whose access list names the user alone. A copy would sit outside that protection, so no backup holds them; a
# restore keeps today's file, the one the running sessions' tokens are in.
TOKEN_FILES = ("sessions/claude/inbox-tokens", TOKEN_LOCK)


def without_tokens(home):
    """A copytree `ignore` that leaves TOKEN_FILES out of a copy of the store at `home`."""
    where = {}
    for name in TOKEN_FILES:
        folder, _, leaf = name.rpartition("/")
        where.setdefault(os.path.normcase(os.path.join(home, *folder.split("/"))), set()).add(leaf)

    def ignore(folder, names):
        return where.get(os.path.normcase(os.fspath(folder)), set()) & set(names)
    return ignore


def store_steps(ctx, survey, plan, version):
    """A store in an older format is copied first, then updated."""
    if not survey.store:
        return
    on_disk, current, _ = survey.store
    if on_disk >= current:
        return
    backup = ctx.kaiusap_home.with_name(f"{ctx.kaiusap_home.name}.backup-{ctx.stamp}")

    def back_up(ctx):
        shutil.copytree(ctx.kaiusap_home, backup, symlinks=True, ignore=without_tokens(ctx.kaiusap_home))
        return "store", {"backup": str(backup)}, []

    def migrate(ctx):
        storeformat().migrate(ctx.kaiusap_home, to=current)
        return "store", {"from": on_disk, "to": current}, []

    plan.steps.append(Step("store-backup", "Back up your mail and records",
                           f"backed up to {system.short(backup, ctx.home, ctx.windows)}",
                           back_up,
                           [f"{system.short(ctx.kaiusap_home, ctx.home, ctx.windows)} → "
                            f"{system.short(backup, ctx.home, ctx.windows)}"], name="store backup"))
    plan.steps.append(Step("store-migrate", f"Update the store's format from {on_disk} to {current}",
                           f"store updated to format {current}", migrate,
                           [f"{version} reads only format {current}; you can roll back with the backup"],
                           name="store format"))


# ----- where a registered marketplace points ---------------------------------------------------------------------

def marketplace_source(ctx):
    """The folder the marketplaces are registered at: on Windows kaiusap's plugins folder, which names the installed
    launcher, so the checkout can be moved or deleted; elsewhere the checkout."""
    if ctx.windows:
        from . import plugin_folder
        return plugin_folder.root(ctx)
    return ctx.repo


def marketplace_place(ctx):
    return "kaiusap's plugins folder" if ctx.windows else "this checkout"


def same_folder(source, repo, windows=False):
    try:
        if windows:
            return windows_path(source) == windows_path(repo)
        return os.path.realpath(source) == os.path.realpath(repo)
    except (OSError, TypeError, ValueError):
        return False


LONG_PATH, LONG_UNC_PATH = "\\\\?\\", "\\\\?\\UNC\\"


def windows_path(path):
    """A Windows path as compared: without the long-path prefix, resolved, and in one case, as Windows names don't
    differ by case."""
    return ntpath.normcase(os.path.realpath(without_long_prefix(path)))


def without_long_prefix(path):
    r"""A Windows path without the long-path prefix that Codex stores its marketplace with: \\?\C:\... is C:\...,
    \\?\UNC\server\share\... is \\server\share\...."""
    path = str(path)
    if path[:len(LONG_UNC_PATH)].upper() == LONG_UNC_PATH.upper():
        return "\\\\" + path[len(LONG_UNC_PATH):]
    return path[len(LONG_PATH):] if path.startswith(LONG_PATH) else path


PLUGIN_LINK_ENDS = {1: ("plugins", "opencode", "kaiusap.ts"), 2: ("plugins", "opencode2")}


def kaiusap_plugin_link(target, provider):
    """Whether a link's target is some checkout's kaiusap OpenCode plugin, by its path's end, whether it's there or
    not: `<checkout>/plugins/opencode/kaiusap.ts` for 1.x, `<checkout>/plugins/opencode2` for 2."""
    ends = PLUGIN_LINK_ENDS[provider]
    return Path(str(target).rstrip("/")).parts[-len(ends):] == ends


def claude_marketplace_source(ctx):
    """Where Claude Code's `kaiusap` marketplace points: a folder path, another source's text, or None when none is
    registered (`known_marketplaces.json`, as `claude plugin marketplace add` writes it)."""
    from kaiusap.setup import read_json
    claude_dir = Path(ctx.environ.get("CLAUDE_CONFIG_DIR") or ctx.home / ".claude")
    plugins_dir = Path(ctx.environ.get("CLAUDE_CODE_PLUGIN_CACHE_DIR") or claude_dir / "plugins")
    known = read_json(plugins_dir / "known_marketplaces.json")
    entry = known.get(MARKETPLACE) if isinstance(known, dict) else None
    source = entry.get("source") if isinstance(entry, dict) else None
    if not isinstance(source, dict):
        return None
    if source.get("source") == "directory" and isinstance(source.get("path"), str):
        return source["path"]
    return " ".join(str(v) for k, v in source.items() if k != "source") or str(source.get("source"))


def codex_marketplace_source(ctx):
    """Where Codex's `kaiusap` marketplace points (`[marketplaces.kaiusap]` in config.toml), or None."""
    from kaiusap.setup import read_toml
    config = read_toml(ctx.home / ".codex" / "config.toml") or {}
    entry = (config.get("marketplaces") or {}).get(MARKETPLACE)
    source = entry.get("source") if isinstance(entry, dict) else None
    return source if isinstance(source, str) else None


def elsewhere(ctx, source):
    """A registered marketplace that points somewhere other than where this install registers it."""
    return source is not None and not same_folder(source, marketplace_source(ctx), ctx.windows)


def move_note(ctx, source):
    source = without_long_prefix(source) if ctx.windows else source
    shown = system.short(Path(source), ctx.home, ctx.windows) if os.path.isabs(str(source)) else source
    return (f"it reads kaiusap's plugin from {shown} now; this points it at "
            f"{system.short(marketplace_source(ctx), ctx.home, ctx.windows)}")


def claude_steps(ctx, survey, plan):
    from kaiusap.adapters.claude import ClaudeAdapter
    item = ClaudeAdapter.setup_plugin(survey.claude["setup"])
    source = claude_marketplace_source(ctx)
    if elsewhere(ctx, source):
        # No command changes a marketplace's source, so it is removed and added again, and the plugin installed.
        plan.steps.append(Step("claude-marketplace", f"Point Claude Code's kaiusap marketplace at {marketplace_place(ctx)}",
                               "Claude Code's kaiusap marketplace moved",
                               commands_action(["claude", "plugin", "marketplace", "remove", MARKETPLACE],
                                               ["claude", "plugin", "marketplace", "add", marketplace_source(ctx)],
                                               ["claude", "plugin", "install", PLUGIN_ID]),
                               details=[move_note(ctx, source)], name=CLAUDE_MARKETPLACE))
        plan.present.add("claude-plugin")
        return
    if item["done"]:
        plan.unchanged.append("Claude Code plugin")
        plan.present.update({"claude-marketplace", "claude-plugin"})
        return
    lines = item["command"].splitlines()
    if any("marketplace add" in line for line in lines):
        plan.steps.append(Step("claude-marketplace", "Add the kaiusap marketplace to Claude Code",
                               "marketplace added to Claude Code",
                               commands_action(["claude", "plugin", "marketplace", "add", marketplace_source(ctx)]),
                               name=CLAUDE_MARKETPLACE))
    else:
        plan.present.add("claude-marketplace")
    if any("plugin install" in line for line in lines):
        plan.steps.append(Step("claude-plugin", "Install the Claude Code plugin", f"{PLUGIN_ID} installed in Claude Code",
                               commands_action(["claude", "plugin", "install", PLUGIN_ID]),
                               name=f"{PLUGIN_ID} in Claude Code"))
    elif any("plugin enable" in line for line in lines):
        plan.present.add("claude-plugin")
        plan.steps.append(Step("claude-enable", "Enable the Claude Code plugin", f"{PLUGIN_ID} enabled in Claude Code",
                               commands_action(["claude", "plugin", "enable", PLUGIN_ID]),
                               name=f"{PLUGIN_ID} enabled in Claude Code"))


def codex_steps(ctx, survey, plan, named, reinstalling, compared=None):
    from kaiusap.adapters.codex import CodexAdapter
    from kaiusap.setup import read_toml
    codex_home = ctx.home / ".codex"
    setup = survey.codex["setup"]
    item = CodexAdapter.setup_plugin(setup, codex_home, read_toml(codex_home / "config.toml"))
    lines = (item["command"] or "").splitlines() if not item["done"] else []
    # Codex copies the plugin; compared with what this install will put in the marketplace's folder.
    differs = codex_cache_differs(ctx, compared or marketplace_source(ctx) / "plugins" / "codex")
    notes = [HOOKS_AGAIN] if differs else []
    moved = False
    source = codex_marketplace_source(ctx)
    if elsewhere(ctx, source):
        # As for Claude: removed, added from this checkout, and the plugin added again from it.
        plan.steps.append(Step("codex-marketplace", f"Point Codex's kaiusap marketplace at {marketplace_place(ctx)}",
                               "Codex's kaiusap marketplace moved",
                               commands_action(["codex", "plugin", "marketplace", "remove", MARKETPLACE],
                                               ["codex", "plugin", "marketplace", "add", marketplace_source(ctx)],
                                               ["codex", "plugin", "add", PLUGIN_ID]),
                               details=[move_note(ctx, source)], notes=notes, name="kaiusap marketplace in Codex"))
        moved = True
    elif any("marketplace add" in line for line in lines):
        plan.steps.append(Step("codex-marketplace", "Add the kaiusap marketplace to Codex", "marketplace added to Codex",
                               commands_action(["codex", "plugin", "marketplace", "add", marketplace_source(ctx)]),
                               name="kaiusap marketplace in Codex"))
    else:
        plan.present.add("codex-marketplace")
    if moved:
        plan.present.add("codex-plugin")  # added again by the move
    elif any("plugin add" in line for line in lines):
        plan.steps.append(Step("codex-plugin", "Install the Codex plugin", f"{PLUGIN_ID} installed in Codex",
                               commands_action(["codex", "plugin", "add", PLUGIN_ID]), notes=notes,
                               name=f"{PLUGIN_ID} in Codex"))
    elif (reinstalling and not ctx.windows) or differs:
        # Codex keeps its own copy and doesn't refresh it by itself. On Windows that copy names only the launcher, so
        # a new version alone needs no refresh: the daemon's restart loads it.
        plan.present.add("codex-plugin")
        plan.steps.append(codex_refresh_step(named, notes=notes))
    else:
        plan.present.add("codex-plugin")
        plan.unchanged.append("Codex plugin")
    if not item["done"] and "is disabled" in (item["detail"] or ""):
        # `enabled = false` is the user's own setting: printed, not edited.
        plan.closing.append(["Enable the Codex plugin: in "
                             f"{system.short(codex_home / 'config.toml', ctx.home, ctx.windows)} set",
                             f'[plugins."{PLUGIN_ID}"]', "enabled = true"])
    title = CodexAdapter.setup_title(setup, codex_home, read_toml(codex_home / "config.toml"))
    spec = title_spec(ctx)
    # A title `setup` already accepts is in place, whatever the edit's own check makes of it: no note.
    state = "present" if title["done"] else edit_state(
        ctx, spec, plan, "Codex's terminal title",
        f"add under [tui] in {system.short(spec.file, ctx.home, ctx.windows)}: {title['command'] or ''}".rstrip(": "),
        title["item"])
    if state == "missing":
        plan.steps.append(Step("codex-title", "Add thread-id to Codex's terminal title", "terminal_title updated",
                               edit_action(spec),
                               [f"in {system.short(spec.file, ctx.home, ctx.windows)}, under [tui]; the file is backed "
                                "up first"],
                               name="Codex's terminal title", meta={"file": spec.file, "key": "terminal_title"}))
    elif state is not None:
        plan.present.add("codex-title")
        plan.unchanged.append("Codex's terminal title")


def opencode_steps(ctx, survey, plan):
    found = survey.opencode
    provider, directory, setup, adapter = found["provider"], found["dir"], found["setup"], found["adapter"]
    # The plugin: linked into the config directory, as `setup`'s command does.
    item = adapter.setup_plugin(setup, directory)
    if provider == 1:
        link, target = directory / "plugin" / "kaiusap.ts", ctx.repo / "plugins" / "opencode" / "kaiusap.ts"
    else:
        link, target = directory / "plugins" / "kaiusap", ctx.repo / "plugins" / "opencode2"
    old = os.readlink(link) if os.path.islink(link) else None
    if old is not None and kaiusap_plugin_link(old, provider) and not same_folder(old, target):
        # A link to another checkout's plugin, there or not (a moved or renamed checkout): pointed here, as a
        # marketplace registered elsewhere is.
        plan.steps.append(Step("opencode-link", "Point OpenCode's plugin at this checkout", "plugin link moved",
                               relink_action(link, target, old), [move_note(ctx, old)], name="OpenCode plugin"))
    elif item["done"]:
        plan.present.add("opencode-link")
        plan.unchanged.append("OpenCode plugin")
    elif os.path.lexists(link) or "isn't this kaiusap's" in (item["detail"] or ""):
        plan.closing.append([f"OpenCode's plugin: {system.short(link, ctx.home, ctx.windows)} isn't kaiusap's plugin, "
                             "so I left it. "
                             f"Move it aside and run {ctx.again} again, or link it yourself:", item["command"]])
        plan.left.add(item["item"])
    else:
        plan.steps.append(Step("opencode-link", "Link kaiusap's plugin into OpenCode", "plugin linked",
                               link_action(link, target), [system.short(link, ctx.home, ctx.windows)],
                               name="OpenCode plugin"))
    # The MCP entry, naming the installed program by its full path.
    key = ".".join(mcp_path(provider))
    files = opencode_files(directory)
    module = edits()
    specs = [module.JsonKey(file=str(f), path=mcp_path(provider), value=mcp_value(ctx, provider))
             for f in (files or [directory / "opencode.json"])]
    by_hand = (f"add under \"mcp\" in {system.short(specs[0].file, ctx.home, ctx.windows)}: "
               f"{adapter_entry(ctx, provider)}")
    mcp_item = adapter.setup_mcp(setup, directory)
    # An entry `setup` accepts (by name: `kaiusap`, not the full path) is in place too, and gets no note.
    states = [] if mcp_item["done"] else [
        edit_state(ctx, spec, plan, f"kaiusap's MCP server in OpenCode ({key})", by_hand, mcp_item["item"])
        for spec in specs]
    if "present" in states or mcp_item["done"]:
        plan.present.add("opencode-mcp")
        plan.unchanged.append(MCP_ITEM)
    elif states[0] == "missing":
        where = f"as {key}" if provider == 1 else "under mcp.servers"
        plan.steps.append(Step("opencode-mcp", "Add kaiusap's MCP server to OpenCode's config", f"{key} added",
                               edit_action(specs[0]),
                               [f"in {system.short(specs[0].file, ctx.home, ctx.windows)}, {where}; backed up first"],
                               name=MCP_ITEM,
                               meta={"file": specs[0].file, "key": key}))
    # OpenCode 2 under another command: `sessions` prints commands that open it.
    given = found.get("given_command")
    if provider == 2 and given and given != "opencode":
        spec = module.JsonKey(file=str(ctx.kaiusap_home / "settings.json"), path=("opencode2_command",), value=given)
        state = edit_state(ctx, spec, plan, "kaiusap's opencode2_command setting",
                           f'set "opencode2_command": "{given}" in {system.short(spec.file, ctx.home, ctx.windows)}')
        if state == "missing":
            plan.steps.append(Step("opencode2-command", f"Set opencode2_command to {given} in kaiusap's settings",
                                   "opencode2_command set", edit_action(spec),
                                   [f"in {system.short(spec.file, ctx.home, ctx.windows)}, so kaiusap sessions prints "
                                    "commands that open it"],
                                   name="opencode2_command", meta={"file": spec.file, "key": "opencode2_command"}))
        elif state == "present":
            plan.present.add("opencode2-command")
            plan.unchanged.append("opencode2_command")


def adapter_entry(ctx, provider):
    import json
    value = json.dumps(mcp_value(ctx, provider))
    return f'"kaiusap": {value}' if provider == 1 else f'"servers": {{"kaiusap": {value}}}'


def restart_steps(ctx, survey, plan, stopped):
    planned = {s.id for s in plan.steps}
    if survey.codex:
        if not survey.codex["daemon"]:
            plan.steps.append(Step("codex-daemon", "Start the Codex daemon", "Codex daemon started",
                                   commands_action(["codex", "app-server", "daemon", "start"]),
                                   [f"runs: codex app-server daemon start"], name="Codex daemon"))
        elif planned & DAEMON_TRIGGERS or owed(stopped, DAEMON_TRIGGERS, "codex-daemon"):
            plan.steps.append(codex_daemon_step())
    if survey.opencode and survey.opencode["provider"] == 2:
        if planned & SERVICE_TRIGGERS or owed(stopped, SERVICE_TRIGGERS, "opencode-service"):
            plan.steps.append(opencode_service_step(survey))


def codex_daemon_step(effects=DAEMON_EFFECTS):
    """The step that restarts the Codex daemon, for an install, a rollback and an uninstall alike: what it does to
    open terminals is `effects`."""
    return Step("codex-daemon", "Restart the Codex daemon", "Codex daemon restarted",
                commands_action(["codex", "app-server", "daemon", "restart"]),
                runs="codex app-server daemon restart", effects=list(effects), name="Codex daemon")


def opencode_service_step(survey):
    """The step that restarts OpenCode 2's service, with the OpenCode command the survey found, for an install and
    a rollback alike."""
    command = survey.opencode["command"]
    pasted = system.shell_path(command, survey.ctx.home, survey.ctx.windows)
    return Step("opencode-service", "Restart OpenCode's service", "OpenCode's service restarted",
                commands_action([command, "service", "restart"]), runs=f"{pasted} service restart",
                effects=list(SERVICE_EFFECTS), name="OpenCode's service")


# ----- uninstall ----------------------------------------------------------------------------------------------

EDIT_UNDO = {
    "codex-title": ('Remove "thread-id" from [tui] terminal_title in {file}', "terminal_title",
                    '"thread-id" removed from terminal_title; the rest of the list kept'),
    "opencode-mcp": ("Remove {key} from {file}", "{key}", "{key} removed"),
    "opencode2-command": ("Remove opencode2_command from {file}", "opencode2_command", "opencode2_command removed"),
}


def uninstall(ctx, survey, rec):
    """What the record says the installer added, still in place, removed in the mock's order."""
    plan = Plan()
    live = records.live_changes(rec)
    by_step = {}
    for change in live:
        by_step.setdefault(change["step"], []).append(change)
    claude_removal(ctx, survey, plan, by_step)
    codex_removal(ctx, survey, plan, by_step)
    for step_id in ("codex-title", "opencode-mcp", "opencode2-command"):
        for change in by_step.get(step_id, []):
            plan.steps.append(undo_edit_step(ctx, change))
    links = set()  # a repair run records the same link again: remove it once
    for change in by_step.get("opencode-link", []):
        link, target = Path(change["record"]["link"]), change["record"]["target"]
        if (link, target) in links:
            continue
        links.add((link, target))
        if os.path.islink(link) and os.readlink(link) == target:
            plan.steps.append(Step("undo-opencode-link", "Remove kaiusap's plugin link from OpenCode",
                                   "OpenCode plugin link removed", unlink_action(link),
                                   [system.short(link, ctx.home, ctx.windows)]))
    removing_codex = any(s.id == "undo-codex" for s in plan.steps)
    # Windows: kaiusap's own files, whatever is still on disk, so that a rerun takes what an earlier one kept
    windows_kaiusap = windows_kaiusap_removal(ctx) if ctx.windows else None
    if survey.codex and survey.codex["daemon"] and (removing_codex or "kaiusap" in by_step or windows_kaiusap):
        # before kaiusap's files go: the restart stops kaiusap's server, which runs from a version folder
        plan.steps.append(codex_daemon_step(UNINSTALL_DAEMON_EFFECTS))
    if windows_kaiusap:
        plan.steps.append(windows_kaiusap)
    elif "kaiusap" in by_step and ctx.kaiusap_bin.exists():
        plan.steps.append(Step("undo-kaiusap",
                               f"Uninstall kaiusap from {system.short(ctx.bin_dir, ctx.home, ctx.windows)}",
                               "kaiusap uninstalled",
                               commands_action(["uv", "tool", "uninstall", "kaiusap"])))
    return plan


def claude_removal(ctx, survey, plan, by_step):
    recorded = {s for s in ("claude-plugin", "claude-marketplace", "claude-enable") if s in by_step}
    if not recorded or not survey.claude:
        return
    from kaiusap.adapters.claude import ClaudeAdapter
    item = ClaudeAdapter.setup_plugin(survey.claude["setup"])
    lines = (item["command"] or "").splitlines() if not item["done"] else []
    installed = not any("plugin install" in line for line in lines)
    known = not any("marketplace add" in line for line in lines)
    argvs = []
    if "claude-plugin" in recorded and installed:
        argvs.append(["claude", "plugin", "uninstall", PLUGIN_ID])
    elif "claude-enable" in recorded and installed:
        argvs.append(["claude", "plugin", "disable", PLUGIN_ID])
    if "claude-marketplace" in recorded and known:
        argvs.append(["claude", "plugin", "marketplace", "remove", MARKETPLACE])
    if argvs:
        both = len(argvs) == 2 and argvs[-1][2] == "marketplace"
        title = ("Remove the Claude Code plugin and its marketplace" if both else
                 "Remove the kaiusap marketplace from Claude Code" if argvs[0][2] == "marketplace" else
                 "Disable the Claude Code plugin" if argvs[0][2] == "disable" else "Remove the Claude Code plugin")
        done = ("Claude Code plugin and marketplace removed" if both else
                "marketplace removed from Claude Code" if argvs[0][2] == "marketplace" else
                "Claude Code plugin disabled" if argvs[0][2] == "disable" else "Claude Code plugin removed")
        plan.steps.append(Step("undo-claude", title, done, commands_action(*argvs)))


def codex_plugin_in_use(ctx):
    """What a failed `codex plugin remove` says: an open Codex session or Codex's daemon keeps the plugin's copy in
    use (kaiusap's server, which the daemon starts, runs in it, and Windows won't delete a folder a running process
    is in)."""
    return ("Codex couldn't remove kaiusap's plugin. A Codex session that is still open, or Codex's background "
            "server, keeps it in use: close Codex (every window and session), run codex app-server daemon restart, "
            f"then run {ctx.again} again.")


def codex_removal(ctx, survey, plan, by_step):
    """Codex's kaiusap plugin goes whenever Codex has it (its config.toml entry or its copy), whatever the record
    lists: an install that moved the marketplace records only the marketplace, and Codex would go on starting the
    plugin's server and hooks. The marketplace goes when the record lists it and Codex still has it, and only after
    the plugin's removal worked: a failed one stops the run with `codex_plugin_in_use`'s text."""
    if not survey.codex:
        return
    from kaiusap.adapters.codex import CodexAdapter, plugin_entry, plugin_versions
    from kaiusap.setup import read_toml
    codex_home = ctx.home / ".codex"
    config = read_toml(codex_home / "config.toml")
    item = CodexAdapter.setup_plugin(survey.codex["setup"], codex_home, config)
    lines = (item["command"] or "").splitlines() if not item["done"] else []
    known = not any("marketplace add" in line for line in lines)
    argvs = []
    # `codex plugin marketplace remove` leaves plugins alone, so the plugin goes first.
    if plugin_entry(config) is not None or plugin_versions(codex_home):
        argvs.append(["codex", "plugin", "remove", PLUGIN_ID])
    if "codex-marketplace" in by_step and known:
        argvs.append(["codex", "plugin", "marketplace", "remove", MARKETPLACE])
    if argvs:
        both = len(argvs) == 2
        title = ("Remove the Codex plugin and its marketplace" if both else
                 "Remove the kaiusap marketplace from Codex" if argvs[0][2] == "marketplace" else "Remove the Codex plugin")
        done = ("Codex plugin and marketplace removed" if both else
                "marketplace removed from Codex" if argvs[0][2] == "marketplace" else "Codex plugin removed")
        in_use = {tuple(argvs[0]): codex_plugin_in_use} if argvs[0][2] == "remove" else None
        plan.steps.append(Step("undo-codex", title, done, commands_action(*argvs, failed=in_use)))


def undo_edit_step(ctx, change):
    """The uninstaller's rule: removed only while the value is still the one written."""
    rec = change["record"]
    path = change.get("file") or ""
    file, key = system.short(path, ctx.home, ctx.windows), change.get("key") or "the entry"
    title, key_name, done = (part.format(file=file, key=key) for part in EDIT_UNDO[change["step"]])

    def action(ctx):
        state = edits().undo(rec, ctx.stamp)
        backup = Path(f"{path}.kaiusap-backup-{ctx.stamp}")
        if state == "changed":
            return "edit", {"undo": state}, [f"! {key_name} in {file} was changed after install, so I left it."]
        if state == "absent":
            return "edit", {"undo": state}, ["it was already gone"]
        noted = [f"backup: {system.short(backup, ctx.home, ctx.windows)}"] if path and backup.exists() else []
        return "edit", {"undo": state}, noted

    return Step(f"undo-{change['step']}", title, done, action, ["the file is backed up first; earlier backups are kept"])


def unlink_action(link):
    def action(ctx):
        try:
            system.delete(link)
        except FileNotFoundError:  # already gone: nothing left to remove
            pass
        return "link", {"removed": str(link)}, []
    return action
