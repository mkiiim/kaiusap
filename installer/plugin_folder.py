"""The plugins folder on Windows: one fixed folder, %USERPROFILE%\\.local\\share\\kaiusap\\plugins, which the Claude
Code and Codex marketplaces are registered at, so an upgrade or a rollback leaves the registrations as they are.

Its files come from a version folder's generated plugins. The first time, they are copied whole into a folder beside
it, which is then renamed into place. After that only the files that differ are replaced, each by a POSIX-style rename
(as the store's files are): new files first, dropped files last. The folder isn't swapped whole: Windows refuses to
rename a folder while any file in it is open, as Claude Code and Codex keep them. A stop partway leaves some files old
and some new, each whole, and all name the same launcher.

A reader that opens a file in the moment it is replaced may, rarely, find no file; it never finds part of one.
"""
import os
from pathlib import Path
import shutil
import time

from kaiusap import system

from .context import Stop, StepFailed
from .plugins import IGNORED, put_in_place

MADE = ".kaiusap-installer"  # in the folder the installer made: a folder without it isn't touched
REPLACE_LIMIT = 5  # seconds a file may be held open by another program before its replace gives up
INCOMPLETE = ".incomplete-"  # + <pid>-<ms>: the folder made whole beside the plugins folder, then renamed into it


def root(ctx):
    return ctx.home / ".local" / "share" / "kaiusap" / "plugins"


def files(folder):
    """{relative path: bytes} of every file in a plugins folder, the installer's own mark left out."""
    folder = Path(folder)
    out = {}
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if path.is_file() and path.name not in IGNORED and relative != MADE:
            out[relative] = path.read_bytes()
    return out


def place(ctx, source, target):
    """Make `target` hold exactly the files of `source`, a version folder's generated plugins. Returns what changed:
    {"made": bool, "added": [...], "replaced": [...], "removed": [...]}. Rollback calls it with the version it goes
    back to, so nothing is generated again. It holds the build lock throughout, so two installs never interleave the
    folder's files; when another install holds it, StepFailed with nothing changed."""
    from . import versions
    with versions.held_lock(ctx) as held:
        if not held:
            raise StepFailed(versions.busy(ctx))
        return _place(ctx, source, target)


def _place(ctx, source, target):
    source, target = Path(source), Path(target)
    wanted = files(source)
    if not wanted:
        raise StepFailed(f"{source} holds no plugin files")
    if not os.path.lexists(target):
        made = target.parent / f"{INCOMPLETE}{os.getpid()}-{int(time.time() * 1000)}"
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(source, made, ignore=shutil.ignore_patterns(*IGNORED))
            (made / MADE).write_bytes(b"made by kaiusap's installer; replaced file by file on upgrade\n")
            put_in_place(made, target)
        except BaseException:
            shutil.rmtree(made, ignore_errors=True)
            raise
        return {"made": True, "added": sorted(wanted), "replaced": [], "removed": []}
    if not (target / MADE).is_file():
        raise Stop(f"{target} exists, and the installer didn't make it, so it was left as it is. Move it aside, then "
                   f"run {ctx.again} again. Nothing was changed.")
    there = files(target)
    added = [name for name in wanted if name not in there]
    replaced = [name for name in wanted if name in there and there[name] != wanted[name]]
    removed = [name for name in there if name not in wanted]
    for name in [*added, *replaced]:  # new files first, so a reader of the old ones finds what they name
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        system.write_file(target / name, wanted[name], time.monotonic() + REPLACE_LIMIT)
    for name in removed:  # dropped files last; InUse while another program holds one: a rerun drops it
        system.delete(target / name, time.monotonic() + REPLACE_LIMIT)
        prune(target, (target / name).parent)
    return {"made": False, "added": added, "replaced": replaced, "removed": removed}



def prune(target, folder):
    """Remove `folder` and the folders above it, up to `target`, while they are empty. An empty folder that can't be
    removed now is left: it holds nothing a plugin reads."""
    while folder != target and folder.is_dir() and not any(folder.iterdir()):
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent
