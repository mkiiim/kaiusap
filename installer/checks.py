"""Check everything first, change nothing. One pass, every problem in one list.

The provider checks are kaiusap's own `setup` items, called from the checkout (`kaiusap.setup.Setup` and each
adapter's `setup_*` functions), with the installer's runner and environment: the installer and `setup` look at
the same files and run the same probes.
"""
from dataclasses import dataclass, field
import json
import re
import subprocess
import tomllib

from kaiusap import system

from . import record as records
from .context import Stop

MIN_PYTHON = (3, 12)
PYTHON_FIX = "install Python 3.12 or later (https://www.python.org/downloads/, or: uv python install 3.12)"
UV_FIX = "install uv: curl -LsSf https://astral.sh/uv/install.sh | sh, then open a new terminal"
RUSTC_FIX = "install Rust from https://rustup.rs, then open a new terminal"
RUSTUP_FIX = "rustup default stable (or install Rust from https://rustup.rs), then open a new terminal"
VERSION_LIMIT = 10
RUST_NEEDED = "kaiusap's hook program is built with Rust."  # why rustc is needed
GIT_LIMIT = 10
# The paths the package is built from, as setup.py's build record reads them for `version`.
BUILT_FROM = ("src", "native", "scripts", "setup.py", "pyproject.toml", "MANIFEST.in")


@dataclass
class Line:
    mark: str  # "ok", "bad", "skip", "warn"
    label: str
    detail: str = ""
    notes: list = field(default_factory=list)
    fix: str | None = None

    def render(self):
        mark = {"ok": "✓", "bad": "✗", "skip": "–", "warn": "!"}[self.mark]
        head = f"  {mark} {self.label:<22} {self.detail}".rstrip() if self.detail else f"  {mark} {self.label}"
        lines = [head]
        lines.extend(f"       {note}" for note in self.notes)
        if self.fix:
            fix = self.fix.splitlines()
            lines.append(f"       fix: {fix[0]}")
            lines.extend(f"            {more}" for more in fix[1:])
        return lines


def make_setup(ctx, options=None, repo=None):
    """kaiusap's own `setup` context, over the installer's runner, environment and home (read-only)."""
    from kaiusap.setup import Setup
    from kaiusap.store import Store
    return Setup(Store(ctx.kaiusap_home), ctx.environ, run=ctx.run, home=ctx.home,
                 repo=str(repo or ctx.repo), options={k: v for k, v in (options or {}).items() if v is not None})


def checkout_build(ctx, repo=None):
    """{version, commit, commit_date, dirty} of the checkout the installer runs from: pyproject's version, git's
    commit and its committer date."""
    repo = repo or ctx.repo
    try:
        with open(repo / "pyproject.toml", "rb") as stream:
            version = tomllib.load(stream)["project"]["version"]
    except (OSError, KeyError, ValueError):
        version = "unknown"
    commit = dirty = date = None
    if system.which("git", ctx.environ.get("PATH", ""), ctx.windows) and (repo / ".git").exists():
        try:
            code, out = ctx.run(["git", "-C", repo, "rev-parse", "HEAD"], GIT_LIMIT)
            commit = out.strip() if code == 0 and out.strip() else None
            if commit:
                code, out = ctx.run(["git", "-C", repo, "status", "--porcelain", "--untracked-files=all", "--",
                                     *BUILT_FROM], GIT_LIMIT)
                dirty = bool(out.strip()) if code == 0 else None
                code, out = ctx.run(["git", "-C", repo, "log", "-1", "--format=%cI", commit], GIT_LIMIT)
                date = out.strip() if code == 0 and out.strip() else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            commit = dirty = date = None
    return {"version": version, "commit": commit, "commit_date": date, "dirty": dirty}


def installed_build(ctx):
    """{version, commit, commit_date, dirty} of the installed `kaiusap` (`kaiusap version --json`), or None when
    there is none."""
    path = ctx.kaiusap_bin
    if not path.exists():
        return None
    try:
        code, out = ctx.run([path, "version", "--json"], VERSION_LIMIT)
        data = json.loads(out) if code == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("version"), str):
        return records.build({"version": "unknown"})
    return records.build(data)


def same_build(a, b):
    """Whether two builds are the same: version and commit (a short commit matches its long form) and dirtiness.
    Two dirty builds of one commit can't be told apart, so they count as the same."""
    if not a or not b or a.get("version") != b.get("version"):
        return False
    ca, cb = a.get("commit"), b.get("commit")
    if ca and cb:
        if not (ca.startswith(cb) or cb.startswith(ca)):
            return False
    elif ca or cb:
        return False
    return bool(a.get("dirty")) == bool(b.get("dirty"))


def storeformat():
    """The store-format module (`kaiusap.storeformat`, or `kaiusap.store` once it carries STORE_FORMAT), or None
    while it isn't built: then every store counts as format 1 and nothing is migrated."""
    try:
        from kaiusap import storeformat as module
        return module
    except ImportError:
        pass
    try:
        from kaiusap import store as module
        return module if hasattr(module, "STORE_FORMAT") and hasattr(module, "read_format") else None
    except ImportError:
        return None


def store_format(ctx):
    """(format on disk, format this kaiusap writes, written_by), or None when there is no store yet."""
    if not ctx.kaiusap_home.exists():
        return None
    module = storeformat()
    if module is None:
        return 1, 1, None
    on_disk, written_by = module.read_format(ctx.kaiusap_home)
    return on_disk, module.STORE_FORMAT, written_by


class Survey:
    """Everything the plan is made from: one pass over the machine, read-only."""

    def __init__(self, ctx, opts, requirements=True):
        self.ctx, self.opts = ctx, opts
        self.lines = []
        self.problems = 0
        self.skipped = set()  # the parts skipped: claude, codex, opencode, tmux
        self.claude = self.codex = self.opencode = None
        self.tmux = None  # the pane-titles item when it isn't done
        self.checkout = checkout_build(ctx)
        self.installed = installed_build(ctx)
        self.current = same_build(self.installed, self.checkout)
        self.store = None
        if requirements:
            self.check_requirements()
        self.check_claude()
        self.check_codex()
        self.check_opencode()
        self.check_tmux()
        if requirements:
            self.check_store()

    def skip(self, part, label, detail):
        self.skipped.add(part)
        self.add(Line("skip", label, detail))

    def add(self, line):
        self.lines.append(line)
        if line.mark == "bad":
            self.problems += 1

    @property
    def providers(self):
        return [name for name in ("claude", "codex", "opencode") if getattr(self, name)]

    # ----- requirements ---------------------------------------------------------------------------------

    def check_requirements(self):
        ctx = self.ctx
        version = ".".join(map(str, ctx.python_version[:2]))
        if ctx.python_version[:2] >= MIN_PYTHON:
            self.add(Line("ok", f"Python {version}", "needs 3.12 or later"))
        else:
            self.add(Line("bad", f"Python {version}", "needs 3.12 or later", fix=PYTHON_FIX))
        if system.which("uv", ctx.environ.get("PATH", ""), ctx.windows):
            self.add(Line("ok", "uv", "installs kaiusap"))
        else:
            self.add(Line("bad", "uv", "not found", ["uv installs kaiusap."], UV_FIX))
        if not system.which("rustc", ctx.environ.get("PATH", ""), ctx.windows):
            self.add(Line("bad", "rustc", "not found", [RUST_NEEDED], RUSTC_FIX))
        elif self.rustc_runs():
            self.add(Line("ok", "rustc", "builds kaiusap's hook program"))
        else:
            # Found but unusable, e.g. rustup with no default toolchain: the build would fail at the first change.
            self.add(Line("bad", "rustc", "found, but rustc --version fails",
                          [RUST_NEEDED], RUSTUP_FIX))

    def rustc_runs(self):
        try:
            code, _ = self.ctx.run(["rustc", "--version"], VERSION_LIMIT)
        except Exception:  # a hung or unstartable rustc counts as not working
            return False
        return code == 0

    # ----- providers, by their command on the PATH --------------------------------------------------------

    def check_claude(self):
        if not system.which("claude", self.ctx.environ.get("PATH", ""), self.ctx.windows):
            self.skip("claude", "Claude Code", "not found, skipped")
            return
        from kaiusap.adapters.claude import ClaudeAdapter
        setup = make_setup(self.ctx)
        item = ClaudeAdapter.setup_version(setup)
        self.claude = {"setup": setup}
        found = re.match(r"(\d+\.\d+\.\d+)", item["detail"] or "")
        name = f"Claude Code {found[1]}" if found else "Claude Code"
        if item["done"]:
            self.add(Line("ok", name, "needs 2.1.224 or later"))
        else:
            self.add(Line("bad", name, "needs 2.1.224 or later" if found else item["detail"], fix=item["command"]))

    def check_codex(self):
        if not system.which("codex", self.ctx.environ.get("PATH", ""), self.ctx.windows):
            self.skip("codex", "Codex", "not found, skipped")
            return
        from kaiusap.adapters.daemon import DaemonError, Deadline, find_daemon
        try:
            socket, version = find_daemon(self.ctx.run, Deadline(), self.ctx.environ)
            daemon = {"socket": socket, "version": version}
        except DaemonError:
            daemon = None
        self.codex = {"setup": make_setup(self.ctx), "daemon": daemon}
        if daemon:
            self.add(Line("ok", f"Codex, app-server {daemon['version'] or 'unknown version'}, daemon running"))
        else:
            self.add(Line("ok", "Codex, daemon not running; the install starts it"))

    def check_opencode(self):
        """OpenCode by its command and config directory as `setup` finds them; its version picks kaiusap's OpenCode
        1 or 2 plugin, unless `--opencode` chooses."""
        from kaiusap.adapters import opencode_choice
        opts, ctx = self.opts, self.ctx
        if ctx.windows:
            if opts.opencode or opts.opencode_command or opts.opencode_config:
                self.add(Line("bad", "OpenCode", "isn't supported on Windows yet",
                              fix="leave out --opencode, --opencode-command and --opencode-config on Windows"))
            else:
                self.skip("opencode", "OpenCode", "not supported on Windows yet, skipped")
            return
        command = opts.opencode_command or "opencode"
        flags = {"opencode_command": opts.opencode_command, "opencode_config": opts.opencode_config}
        probe_setup = make_setup(ctx, flags)
        asked = bool(opts.opencode or opts.opencode_command or opts.opencode_config)
        if not system.which(opencode_choice.command(probe_setup), ctx.environ.get("PATH", ""), ctx.windows):
            if asked:
                self.add(Line("bad", "OpenCode", f"{command} isn't on the PATH",
                              fix=f"install OpenCode, or name its command with --opencode-command"))
            else:
                self.skip("opencode", "OpenCode", "not found, skipped")
            return
        found = opencode_choice.probe(probe_setup)
        version = found["version"]
        if version is None and not opts.opencode:
            self.add(Line("bad", "OpenCode", found["detail"], fix=found["command"] or "opencode upgrade"))
            return
        provider = int(opts.opencode) if opts.opencode else (2 if version >= opencode_choice.V2 else 1)
        setup = make_setup(ctx, {**flags, "opencode": str(provider)})
        if provider == 1:
            from kaiusap.adapters.opencode import OpenCodeAdapter as adapter
        else:
            from kaiusap.adapters.opencode2 import OpenCode2Adapter as adapter
        item = adapter.setup_version(setup)
        directory = opencode_choice.config_dir(setup)
        text = ".".join(map(str, version)) if version else "unknown version"
        self.opencode = {"provider": provider, "version": version, "command": opencode_choice.command(setup),
                         "dir": directory, "setup": setup, "adapter": adapter, "given_command": opts.opencode_command}
        if item["done"]:
            self.add(Line("ok", f"OpenCode {text}",
                          f"kaiusap's OpenCode {provider} plugin; config in "
                          f"{system.short(directory, ctx.home, ctx.windows)}"))
        else:
            self.add(Line("bad", f"OpenCode {text}", item["detail"], fix=item["command"]))

    def check_tmux(self):
        """tmux and `allow-set-title`: printed for the user when off, never edited."""
        if not system.which("tmux", self.ctx.environ.get("PATH", ""), self.ctx.windows):
            self.skip("tmux", "tmux", "not found, skipped")
            return
        from kaiusap.setup import NO_TMUX_SERVER
        item = make_setup(self.ctx).pane_titles()
        if item["done"]:
            running = item["detail"] != NO_TMUX_SERVER
            self.add(Line("ok", "tmux, pane titles on" if running else "tmux, no default server running"))
        else:
            self.tmux = item
            self.add(Line("warn", "tmux, pane titles off", "turn them on yourself; the line is at the end"))

    def check_store(self):
        try:
            self.store = store_format(self.ctx)
        except (OSError, ValueError) as exc:
            self.add(Line("bad", "kaiusap's store",
                          f"{system.short(self.ctx.kaiusap_home, self.ctx.home, self.ctx.windows)} can't be read "
                          f"({exc})"))
            return
        if self.store and self.store[0] > self.store[1]:
            on_disk, current, by = self.store
            self.add(Line("bad", "kaiusap's store",
                          f"format {on_disk}, newer than this kaiusap knows (format {current})",
                          fix=f"install the kaiusap that wrote it{f' ({by})' if by else ''}, or a newer one"))


def stop_without_provider(survey):
    if not survey.providers:
        raise Stop("No provider found: none of claude, codex or opencode is on the PATH. Install one, then run "
                   f"{survey.ctx.again} again. Nothing was changed.")
