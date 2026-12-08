"""The Windows forms of the Claude Code and Codex plugins and their marketplace files, generated from the
repository's. Only the hook commands and the MCP servers' commands differ: each names the installed kaiusap.exe by
its absolute path, where the repository's run the plugin's own bin/kaiusap, a shell script. Each provider's command
form is in its own function; `FORMS` lists them.

Every command is compared with the form the repository has today, and everything that runs something is checked
for a field or a file this module doesn't know, so that a hook added later stops the generation instead of being
written wrongly.
"""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import time

from kaiusap import system

from .context import Stop

PROGRAM = "kaiusap.exe"
LAUNCHER = "${CLAUDE_PLUGIN_ROOT}"  # both providers replace it in a hook's command
IGNORED = {".DS_Store", "Thumbs.db", "desktop.ini"}  # what a file browser leaves in a folder


def claude_hook(program, event):
    """As Git Bash runs it: in single quotes nothing in the path is special but a single quote."""
    path = program.replace("\\", "/").replace("'", "'\\''")
    return f"'{path}' hook claude {event}"


def codex_hook(program, event):
    """As PowerShell runs it. It also takes the typographic single quotes for quotes, each doubled to stand for
    itself. Without the `exit`, PowerShell would end with 1 for every failure."""
    path = re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", program.replace("/", "\\"))
    return f"& '{path}' hook codex {event}; exit $LASTEXITCODE"


# By provider: the marketplace file, the manifest, its hook command's form, and the repository's MCP server. Codex
# takes an MCP server's `cwd` as relative to the plugin's folder, which is there too, so it stays.
FORMS = {
    "claude": {"marketplace": ".claude-plugin/marketplace.json", "manifest": ".claude-plugin/plugin.json",
               "hook": claude_hook, "server": {"command": f"{LAUNCHER}/bin/kaiusap", "args": ["mcp", "claude"]}},
    "codex": {"marketplace": ".agents/plugins/marketplace.json", "manifest": ".codex-plugin/plugin.json",
              "hook": codex_hook, "server": {"command": "./bin/kaiusap", "args": ["mcp", "codex"], "cwd": "."}},
}
HOOKS, MCP, SCRIPT = "hooks/hooks.json", ".mcp.json", "bin/kaiusap"


def generate(repo, program, folder):
    """Write the plugins and marketplace files into `folder`, a new folder in one that exists. `program` is
    kaiusap.exe's absolute path, as text. Everything is written to a folder beside it first, which then gets its
    name, so `folder` is there whole or not at all. Nothing that exists is replaced or deleted."""
    folder = Path(folder)
    must_be_new(folder)
    files = contents(Path(repo), checked_program(program))
    made = folder.parent / f".incomplete-{secrets.token_hex(8)}"
    made.mkdir()  # not mkdtemp, whose folder other accounts can't read
    try:
        for name, data in files.items():
            target = made / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "xb") as out:
                out.write(data)
                out.flush()
                system.sync(out.fileno())
        put_in_place(made, folder)
    except BaseException:
        shutil.rmtree(made, ignore_errors=True)
        raise


def must_be_new(folder):
    """A Stop when `folder` exists: the plugins are written to a new folder, never over one."""
    if os.path.lexists(folder):
        raise Stop(f"{folder} exists already; the plugins are written to a new folder")


def put_in_place(made, folder):
    """Rename the folder `made` to `folder`, which mustn't exist yet. On Windows a virus scanner may hold a file just
    written for a moment: the rename waits up to 2 s for it (system.move_aside), then InUse."""
    must_be_new(folder)  # some systems would replace an empty folder
    system.move_aside(made, folder, time.monotonic() + 2)


def checked_program(program):
    """The program's path, when it can be written safely into every command."""
    def refuse(why):
        raise Stop(f"The plugins can't name {program!a} in their commands: {why}")
    if not re.match(r"[A-Za-z]:[\\/]", program) or re.split(r"[\\/]", program)[-1].lower() != PROGRAM:
        refuse(f"it isn't {PROGRAM}'s full path on a drive")
    if any(part in {".", ".."} for part in re.split(r"[\\/]", program)):
        refuse("it isn't a plain path")
    if "${" in program:
        refuse("Claude Code replaces ${...} in a plugin's commands")
    if re.search(r'[\x00-\x1f\x7f"<>|?*]', program) or ":" in program[2:]:
        refuse("it holds a character a Windows path can't have")
    if re.search("[\ud800-\udfff]", program):
        refuse("it isn't valid Unicode")
    return program


def contents(repo, program):
    """{path: bytes} of every file to write."""
    files = {}
    for provider, form in FORMS.items():
        source, name = f"plugins/{provider}", form["marketplace"]
        files[name] = marketplace(read(repo, name), provider, name)
        known = {form["manifest"], HOOKS, MCP, SCRIPT}
        found = {path.relative_to(repo / source).as_posix() for path in (repo / source).rglob("*")
                 if not path.is_dir() and path.name not in IGNORED}
        for path in sorted(found ^ known):
            unknown(f"{source}/{path}", "isn't a file the plugin is known to have" if path in found else "is missing")
        name = f"{source}/{form['manifest']}"
        files[name] = manifest(read(repo, name), name)
        name = f"{source}/{HOOKS}"
        files[name] = hooks(read(repo, name), provider, program, name)
        name = f"{source}/{MCP}"
        files[name] = servers(read(repo, name), provider, program, name)
    return {name: (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8") for name, value in files.items()}


def unknown(where, what):
    raise Stop(f"The Windows plugins can't be generated: {where} {what}")


def read(repo, name):
    def once(pairs):
        if len(dict(pairs)) != len(pairs):
            unknown(name, "names a field twice")
        return dict(pairs)
    try:
        return json.loads((repo / name).read_bytes().decode("utf-8"), object_pairs_hook=once)
    except (OSError, ValueError) as exc:
        unknown(name, f"can't be read as JSON ({type(exc).__name__})")


def only(value, required, optional, where):
    if not isinstance(value, dict) or not set(required) <= set(value) <= set(required) | set(optional):
        unknown(where, f"isn't an object with the fields {', '.join([*required, *optional])}")


def plain(value, where):
    """A value that is copied: no command in it, at any depth, and no text a provider would replace."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() in {"command", "commandwindows", "command_windows", "args", "shell", "hooks", "mcpservers"}:
                unknown(where, f"has a {key} that isn't known")
            plain(key, where)
            plain(item, where)
    elif isinstance(value, list):
        for item in value:
            plain(item, where)
    elif isinstance(value, str) and ("${" in value or "bin/kaiusap" in value):
        unknown(where, f"holds {value!a}, which isn't a known command")


def marketplace(value, provider, where):
    plain(value, where)
    entries = value.get("plugins") if isinstance(value, dict) else None
    if not isinstance(entries, list) or [isinstance(e, dict) and (e.get("name"), e.get("source")) for e in entries] != [
            ("kaiusap", f"./plugins/{provider}")] or value.get("name") != "kaiusap":
        unknown(where, f"isn't the marketplace kaiusap with the plugin kaiusap in ./plugins/{provider}")
    return value


def manifest(value, where):
    if not isinstance(value, dict) or value.get("name") != "kaiusap":
        unknown(where, "isn't the plugin kaiusap's")
    links = {"mcpServers": f"./{MCP}", "hooks": f"./{HOOKS}"}
    for key, link in links.items():
        if value.get(key, link) != link:
            unknown(where, f"has {key} other than {link}")
    plain({key: item for key, item in value.items() if key not in links}, where)
    return value


def hooks(value, provider, program, where):
    only(value, ["hooks"], ["description"], where)
    plain(value.get("description"), where)
    if not isinstance(value["hooks"], dict):
        unknown(where, "has hooks that aren't an object")
    events = {}
    for event, groups in value["hooks"].items():
        here = f"{where}, {event},"
        if not re.fullmatch("[A-Za-z]+", event) or not isinstance(groups, list):
            unknown(here, "isn't an event with a list of hooks")
        events[event] = []
        for group in groups:
            only(group, ["hooks"], ["matcher"], here)
            plain(group.get("matcher"), here)
            if not isinstance(group["hooks"], list):
                unknown(here, "has hooks that aren't a list")
            events[event].append({**group, "hooks": [hook(item, provider, event, program, here) for item in group["hooks"]]})
    return {**value, "hooks": events}


def hook(value, provider, event, program, where):
    only(value, ["type", "command"], ["timeout"], where)
    if value["type"] != "command" or value["command"] != f'"{LAUNCHER}"/{SCRIPT} hook {provider} {event}':
        unknown(where, f"runs {value['command']!a}, a command that isn't known")
    plain(value.get("timeout"), where)
    return {**value, "command": FORMS[provider]["hook"](program, event)}


def servers(value, provider, program, where):
    """The MCP server's command is a plain path: it is run without a shell."""
    expected = FORMS[provider]["server"]
    if value != {"mcpServers": {"kaiusap": expected}}:
        unknown(where, "isn't the one MCP server that is known")
    return {"mcpServers": {"kaiusap": {**expected, "command": program.replace("/", "\\")}}}
