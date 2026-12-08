"""Version folders on Windows: each install builds kaiusap into a folder of its own under
%USERPROFILE%\\.local\\share\\kaiusap\\versions, named <version>+<commit7>-<UTC time>-<6 hex>. It is built where it
stays, never renamed into place, and counts only once its finished mark, written last, is there. A folder without
the mark is never used.

What a folder holds: a virtual environment with kaiusap built and installed (Scripts\\kaiusap.exe), the launcher
built from the same checkout (launcher.exe), and the plugin files generated for it, kept for rollback (plugins\\).

The file `current` beside the folders names the version the launcher starts, replaced in one rename and only ever
naming a folder that counts. The launcher, %USERPROFILE%\\.local\\bin\\kaiusap.exe, is put in place by two renames:
the one there, which may be running, is set aside first. What is set aside stays until the old versions are
removed.

Old versions are removed by an install, holding the build lock: never the folder `current` names or the one the last
upgrade replaced. A folder a running kaiusap uses is kept for a later install: Windows still renames such a folder,
and deleting it would take every file but the loaded ones, so every process's modules are read first. A folder is then
renamed to .removing-<name>-<hex>, which never counts, and only then deleted; a refused rename keeps it too. A delete
that stops partway leaves the renamed remainder, which the next removal takes.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import shutil

from kaiusap import system
from kaiusap.store import stamp

from . import plugins, record as records
from .context import Stop, StepFailed

MARK = "kaiusap-version.json"  # written last: the folder counts only with it
LOCK = ".building"  # held while a folder is built: one build at a time, as the checkout's build folder is shared
LONGEST = 100  # the launcher reads no longer name
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
BUILD_LIMIT = None  # a build runs to its end, as the other changes do
REMOVING = system.REMOVING  # a folder being removed: moved aside first, so it never counts again


def root(ctx):
    return ctx.home / ".local" / "share" / "kaiusap" / "versions"


def folder_name(build, now, token):
    """<version>+<commit7>-<UTC time>-<token>: unique even for one version number, and a name the launcher reads."""
    commit = (build.get("commit") or "")[:7] or "nocommit"
    name = f"{build['version']}+{commit}-{stamp(now)}-{token}"
    if len(name) > LONGEST or not NAME.fullmatch(name) or name.endswith("."):
        raise Stop(f"The version {build['version']!r} can't name a folder. Nothing was changed.")
    return name


def token():
    return secrets.token_hex(3)


def program(folder):
    return Path(folder) / "Scripts" / "kaiusap.exe"


def launcher(folder):
    return Path(folder) / "launcher.exe"


def mark(folder):
    """What the finished mark says, or None when the folder doesn't count: no mark, one that can't be read, one
    for another folder, or a program that isn't there."""
    folder = Path(folder)
    try:
        data = json.loads((folder / MARK).read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("name") != folder.name or not program(folder).is_file():
        return None
    if not (folder / "plugins").is_dir() or not launcher(folder).is_file():
        return None
    return data


def matching(ctx, build):
    """The newest folder that counts and was built from `build` (same version, commit and dirtiness), or None."""
    from .checks import same_build
    found = [(data.get("built_at") or "", folder) for folder in finished(ctx)
             for data in [mark(folder)] if data and same_build(data, build)]
    return max(found)[1] if found else None


def finished(ctx):
    """Every folder that counts, by name, oldest first."""
    try:
        found = sorted(p for p in root(ctx).iterdir() if p.is_dir() and NAME.fullmatch(p.name))
    except OSError:
        return []
    return [p for p in found if mark(p)]


def build(ctx, repo, python, build_info):
    """Build `repo` into a new version folder with `python`, check that it runs as `build_info`, generate its plugin
    files, and write the finished mark last. Returns the folder. One build at a time; a failure removes the folder it
    made, and a stop by force leaves it without its mark."""
    with held_lock(ctx) as held:
        if not held:
            raise StepFailed(busy(ctx))
        folder = new_folder(root(ctx), build_info, ctx)
        try:
            fill(ctx, folder, Path(repo), python, build_info)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)  # only what this build made
            raise
        return folder


def busy(ctx):
    """What a change says when another install holds the build lock."""
    return f"another install is building a version now; run {ctx.again} again once it has finished"


@contextmanager
def held_lock(ctx):
    """The build lock, taken without waiting: True while it is held here, False when another install holds it. A
    build, the plugins folder's writes, `current`'s rename, the launcher's two renames and a removal each hold it, so
    that none of them sees another's half-done work.

    It isn't re-entrant: taken again while held, even in the same process, it reads as busy. So nothing that holds it
    may call anything else that takes it; each change takes it once, by itself."""
    versions = root(ctx)
    versions.mkdir(parents=True, exist_ok=True)
    fd = system.open(versions / LOCK, os.O_RDWR | os.O_CREAT | system.BINARY, 0o600)
    try:
        try:
            system.lock(fd, wait=False)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        system.close(fd)


def new_folder(versions, build_info, ctx):
    """A folder that didn't exist: made here, never one that was there."""
    for _ in range(10):
        folder = versions / folder_name(build_info, ctx.now(), token())
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue
    raise StepFailed(f"no new folder name was free in {system.short(versions, ctx.home, ctx.windows)}")


def fill(ctx, folder, repo, python, build_info):
    from .plan import run_or_fail
    run_or_fail(ctx, ["uv", "venv", "--quiet", "--python", python, folder], BUILD_LIMIT)
    run_or_fail(ctx, ["uv", "pip", "install", "--quiet", "--python", folder / "Scripts" / "python.exe", repo],
                BUILD_LIMIT)
    out = run_or_fail(ctx, [program(folder), "version", "--json"], BUILD_LIMIT)
    try:
        built = json.loads(out)
    except ValueError:
        built = None
    from .checks import same_build
    if not isinstance(built, dict) or not same_build(built, build_info):
        raise StepFailed(f"the version built in {system.short(folder, ctx.home, ctx.windows)} isn't the checkout's: it "
                         f"reports {out.strip()[:200]!r}")
    run_or_fail(ctx, ["rustc", "--edition=2021", "-C", "opt-level=3", "-C", "strip=symbols", "-o", launcher(folder),
              repo / "native" / "launcher.rs"], BUILD_LIMIT)
    system.discard(launcher(folder).with_suffix(".pdb"))  # the linker's debug file, not needed
    plugins.generate(repo, str(ctx.kaiusap_bin), folder / "plugins")
    data = {"name": folder.name, **records.build(build_info), "python": str(python), "built_at": ctx.iso_now()}
    system.write_file(folder / MARK, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


# ----- removing old versions ------------------------------------------------------------------------------------

def removable(ctx, keep, listed):
    """The folders a removal takes, oldest first: finished ones the records list (`listed`, by name) other than those
    in `keep`; any without their finished mark, from a build that was stopped; and .removing- remainders."""
    try:
        found = sorted(p for p in root(ctx).iterdir() if p.is_dir() and p.name not in keep)
    except OSError:
        return []
    return [p for p in found if p.name.startswith(REMOVING)
            or (NAME.fullmatch(p.name) and (p.name in listed or not mark(p)))]


def size(folder):
    total = 0
    for parent, _, names in os.walk(folder):
        for name in names:
            try:
                total += os.stat(os.path.join(parent, name)).st_size
            except OSError:
                pass
    return total


def running(pid):
    """Whether process `pid` runs now: on Windows from its handle; elsewhere from a signal 0, as one another user
    owns exists too."""
    if system.WINDOWS:
        return system.process_started(pid) is not None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def leftover_files(ctx, asides=()):
    """The files a removal takes, as (path, kind), kind "launcher" or "temp": launchers set aside beside the launcher
    (kaiusap.exe.old-<time>-<hex>, as the records list them or by that name), and the temporary files of an install
    stopped by force, whose process no longer runs: system.write_file's .tmp-<pid>-<hex>-<name> and
    .kaiusap.exe.new-<pid> beside the launcher, system.write_file's and (left by earlier versions)
    .current.<pid>-<hex> beside the version folders, and the folder .incomplete-<pid>-<ms> beside the plugins
    folder, made whole the first time before it is renamed in. Nothing else is named. (A temporary file in the
    plugins folder needs nothing here: an install makes that folder hold exactly a version's files, so any other file
    in it is removed then.)"""
    from . import plugin_folder
    name = re.escape(ctx.kaiusap_bin.name)
    old, new = re.compile(rf"{name}\.old-.+"), re.compile(rf"\.{name}\.new-(\d+)")
    written = re.compile(re.escape(system.TEMP) + r"(\d+)-[0-9a-f]+-.+")
    temps = [(ctx.kaiusap_bin.parent, new), (ctx.kaiusap_bin.parent, written), (root(ctx), written),
             (root(ctx), re.compile(r"\.current\.(\d+)-[0-9a-f]+")),
             (plugin_folder.root(ctx).parent, re.compile(re.escape(plugin_folder.INCOMPLETE) + r"(\d+)-\d+"))]
    found = {Path(p) for p in asides if Path(p).parent == ctx.kaiusap_bin.parent and old.fullmatch(Path(p).name)}
    try:
        found |= {p for p in ctx.kaiusap_bin.parent.iterdir() if old.fullmatch(p.name)}
    except OSError:
        pass
    files = [(p, "launcher") for p in found if p.is_file()]
    for folder, pattern in temps:
        try:
            files += [(p, "temp") for p in folder.iterdir() if (m := pattern.fullmatch(p.name))
                      and not running(int(m.group(1)))]
        except OSError:
            pass
    return sorted(files)


def in_use(folder):
    """Whether a process runs a program in `folder` (or that program, for a file) or has one of its modules loaded,
    from a module snapshot of every process. When that can't be told, it counts as in use: a folder a running kaiusap
    uses still renames on Windows, and deleting it would take every file but the loaded ones."""
    try:
        return bool(system.processes_using([folder])[folder])
    except OSError:
        return True


def remove(ctx, keep, listed, asides=(), everything=False):
    """Remove what `removable` and `leftover_files` name, holding the build lock, and never the folder `current`
    names. Returns what was removed and what was kept as in use (folders by name, files by full path), and what a
    stopped delete left; with the lock busy, nothing is touched.

    With `everything` (an uninstall), what `everything_items` lists goes, in its order; the folders left empty are
    removed after."""
    from . import plugin_folder
    with held_lock(ctx) as held:
        if not held:
            return {"removed": [], "in_use": [], "left": [], "busy": True}
        done = {"removed": [], "in_use": [], "left": [], "busy": False}

        def take_file(path, kind):
            # A launcher, set aside or not, may still run: Windows refuses to delete a running program, so a refused
            # delete keeps it too.
            if kind == "launcher" and in_use(path):
                done["in_use"].append(str(path))
                return
            if path.is_dir() and not path.is_symlink():  # .incomplete-<pid>-<ms>
                shutil.rmtree(path, ignore_errors=True)
                done["left" if path.exists() else "removed"].append(str(path))
                return
            try:
                system.delete(path)
            except FileNotFoundError:
                return
            except OSError:
                done["in_use"].append(str(path))
                return
            done["removed"].append(str(path))

        def take_tree(folder, shown):
            # Moved aside first, then deleted: a refused move (another program holds a file in it) keeps it whole.
            try:
                left = system.delete_tree(folder, aside=True)
            except OSError:
                done["in_use"].append(shown)
                return
            done["left" if left else "removed"].append(shown)

        def take_folder(folder):
            # A process that already runs from this folder could load another of its modules between this check
            # and the rename below; nothing new starts from it meanwhile, as the launcher starts only the folder
            # `current` names. That gap is accepted. The snapshot sees programs and loaded modules, not a file held
            # open without being loaded: for such a file the rename is refused, which keeps the folder, or the
            # delete stops at it and leaves a .removing- remainder that the next removal takes.
            if in_use(folder):
                done["in_use"].append(folder.name)
                return
            take_tree(folder, folder.name)

        if everything:
            for path, kind in everything_items(ctx):
                if kind == "folder":
                    take_folder(path)
                elif kind == "tree":
                    take_tree(path, str(path))
                else:
                    take_file(path, kind)
        else:
            now = current(ctx)
            for folder in removable(ctx, set(keep) | ({now.name} if now else set()), listed):
                take_folder(folder)
            for path, kind in leftover_files(ctx, asides):
                take_file(path, kind)
    if everything:
        plugin_folder.prune(ctx.home / ".local" / "share", root(ctx))
    return done


def everything_items(ctx):
    """What an uninstall removes, as (path, kind), in the order it goes; only what is there. The launcher and
    `current` first, so nothing new starts from a version folder. Then every other entry in versions/: a folder,
    whether a version's or not, as versions/ is the installer's own (kind "folder", checked for a running kaiusap
    first); a file, such as what a stopped switch of `current` left. The plugins folder, only if the installer made it,
    and what an earlier removal left beside it ("tree"). The leftovers outside versions/: set-aside launchers, a
    stopped install's temporary files. Last, the build lock's own file, deleted while the lock is still held: an
    install that starts after it makes a new one. The plan sizes and names the uninstall from this list, and
    `remove` removes exactly it."""
    from . import plugin_folder
    versions, plugins = root(ctx), plugin_folder.root(ctx)
    items = [(ctx.kaiusap_bin, "launcher")] if os.path.lexists(ctx.kaiusap_bin) else []
    items += [(versions / CURRENT, "file")] if os.path.lexists(versions / CURRENT) else []
    items += [(p, "folder" if p.is_dir() and not p.is_symlink() else "file") for p in entries(versions)
              if p.name not in (CURRENT, LOCK)]
    items += [(plugins, "tree")] if (plugins / plugin_folder.MADE).is_file() else []
    items += [(p, "tree") for p in entries(plugins.parent) if p.name.startswith(REMOVING)]
    items += [(path, kind) for path, kind in leftover_files(ctx) if path.parent != versions]
    items += [(versions / LOCK, "file")] if os.path.lexists(versions / LOCK) else []
    return items


def entries(folder):
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


# ----- the current version and the launcher ---------------------------------------------------------------------

CURRENT = "current"


def current(ctx):
    """The folder `current` names, or None when there is none, or it names no folder that counts."""
    try:
        name = (root(ctx) / CURRENT).read_bytes().decode("utf-8").removesuffix("\n").removesuffix("\r")
    except (OSError, ValueError):
        return None
    folder = root(ctx) / name
    return folder if NAME.fullmatch(name) and mark(folder) else None


def set_current(ctx, folder):
    """Name `folder` in `current`, in one rename: a kaiusap that starts sees the old name or the new, never part of
    one. Sessions already running keep the version they started with. It holds the build lock, so a removal never
    takes its file half written, nor the folder between the check below and the rename; when another install holds
    it, StepFailed with nothing changed."""
    folder = Path(folder)
    with held_lock(ctx) as held:
        if not held:
            raise StepFailed(busy(ctx))
        if folder.parent != root(ctx) or not mark(folder):
            raise StepFailed(f"{system.short(folder, ctx.home, ctx.windows)} isn't a finished version, so it can't be "
                             "made current")
        system.write_file(root(ctx) / CURRENT, (folder.name + "\n").encode("ascii"))


def place_launcher(ctx, folder):
    """Put `folder`'s launcher at ~/.local/bin/kaiusap.exe. The one there may be running, and Windows won't replace a
    running program, but will rename it: so it is renamed aside (kaiusap.exe.old-<time>) and the new one renamed in,
    and if that fails the old one is put back. Returns the path set aside, or None. The same bytes are left alone.
    The build lock is held throughout, so that another install's removal never takes the copy set aside before it
    could be put back."""
    source, target = launcher(folder), ctx.kaiusap_bin
    if not mark(folder):
        raise StepFailed(f"{system.short(folder, ctx.home, ctx.windows)} isn't a finished version, so its launcher "
                         "isn't put in place")
    data = source.read_bytes()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        if target.read_bytes() == data:
            return None
    except FileNotFoundError:
        pass
    with held_lock(ctx) as held:
        if not held:
            raise StepFailed(busy(ctx))
        new = target.with_name(f".{target.name}.new-{os.getpid()}")
        system.write_file(new, data, only_new=True)
        aside = None
        try:
            if os.path.lexists(target):
                aside = target.with_name(f"{target.name}.old-{ctx.stamp}-{token()}")
                system.move_aside(target, aside)  # InUse: nothing changed
            try:
                system.move_aside(new, target)
            except BaseException:
                if aside is not None:
                    system.move_aside(aside, target)
                raise
        finally:
            system.discard(new)  # one left behind is taken by the next install's removal
        return aside

