"""`~/.kaiusap/install.json`: the changes the
installer made, written as each one finishes, atomically. Stopping before the first change writes nothing.

Schema (version 1):

    {"schema": 1,
     "version": "0.1.0", "commit": "<full sha>" | null, "commit_date": "<ISO 8601>" | null,
     "dirty": bool | null,                                                      # what this run installs
     "repo": "<checkout path>",
     "run": "<started_at>/<random>",                                           # this run's id
     "started_at": "<iso>", "finished_at": "<iso>" | null,                     # null while unfinished
     "planned": <changes this run planned, done earlier ones included>,
     "changes": [{"step": "<id>", "description": "<plan line>", "kind": "command" | "edit" | "link" | "store",
                  "record": {...}, "file": "<path>", "key": "<key>"  (edits only),
                  "at": "<iso>", "run": "<id of the run that made it>",
                  "undone_at": "<iso>"  (only once the uninstaller removed it)}],
     "previous": {"version", "commit", "commit_date", "dirty", "store_backup": "<path>" | null, "store_format": int | null,
                  "run", "started_at", "finished_at", "planned": the replaced record's own,
                  "upgraded_at": "<started_at of the upgrade>", "upgrade_run": "<id of the upgrade's run>",
                  "folder": "<name of the version folder it replaced>" | null  (Windows only)}
                 | null,                                                         # set by an upgrade
     "rollback": {"started_at", "done": ["<step id>", ...]} | absent,            # while a rollback runs
     "uninstall": {"started_at", "done": ["<step id>", ...]} | absent}           # while an uninstall runs

A change's `record` is, by kind: `command` {"commands": [[argv...], ...]}; `edit` the record `installer.edits.apply`
returned (with its "backup"); `link` {"link": path, "target": path}; `store` {"backup": path} or {"from": n, "to": m}.
"""
import json
import os

from kaiusap import system

from .context import Stop

NAME = "install.json"
SCHEMA = 1
BUILD = ("version", "commit", "commit_date", "dirty")


def path(ctx):
    return ctx.kaiusap_home / NAME


def load(ctx):
    """The record, or None when there is none."""
    try:
        data = json.loads(path(ctx).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError) as exc:
        raise Stop(f"{system.short(path(ctx), ctx.home, ctx.windows)} can't be read ({type(exc).__name__}). Move it "
                   "aside, then run "
                   f"{ctx.again} again. Nothing was changed.") from None
    if not isinstance(data, dict) or not isinstance(data.get("changes"), list):
        raise Stop(f"{system.short(path(ctx), ctx.home, ctx.windows)} isn't an install record. Move it aside, then run "
                   f"{ctx.again} again. "
                   "Nothing was changed.")
    return data


def save(ctx, record):
    """Write the record whole (system.write_file). InUse when another program holds the record open; the record is
    then as it was."""
    target = path(ctx)
    target.parent.mkdir(parents=True, exist_ok=True)
    system.write_file(target, (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def finished(record):
    return bool(record) and record.get("finished_at") is not None


def run_changes(record, run=None):
    """The changes one run made (by default the record's own run), in order."""
    if not record:
        return []
    run = record.get("run") if run is None else run
    return [c for c in record["changes"] if c.get("run") == run]


def live_changes(record):
    """Every change not yet removed by the uninstaller."""
    return [c for c in (record or {}).get("changes", []) if not c.get("undone_at")]


def build(entry):
    """The build that `entry` names (an install record, its previous entry, a checkout's or a version folder's
    build): {version, commit, commit_date, dirty}, each None when `entry` doesn't carry it."""
    return {key: entry.get(key) for key in BUILD}


def new(ctx, build_info, repo, previous=None, earlier=()):
    started = ctx.iso_now()
    return {"schema": SCHEMA, **build(build_info),
            "repo": str(repo), "run": f"{started}/{os.urandom(3).hex()}", "started_at": started, "finished_at": None,
            "planned": 0, "changes": list(earlier), "previous": previous}
