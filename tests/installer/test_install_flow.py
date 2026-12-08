"""The installer's flow, driven
end to end through its one runner, one input and its environment, against a fake machine in a temp HOME."""
import json
import os
from pathlib import Path
import shutil
import sys
import tomllib

import pytest

ROOT = Path(__file__).resolve().parents[2]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bash_words import words  # noqa: E402
from installer_fakes import COMMIT, OLD_COMMIT, Machine, dump_toml, install_fake_edits  # noqa: E402
from installer.flow import main  # noqa: E402
from skips import no_bash  # noqa: E402

CLAUDE_CODEX_PLAN = [
    "Install kaiusap into ~/.local/bin",
    "Add the kaiusap marketplace to Claude Code",
    "Install the Claude Code plugin",
    "Add the kaiusap marketplace to Codex",
    "Install the Codex plugin",
    "Add thread-id to Codex's terminal title",
    "⚠ Restart the Codex daemon",
]


@pytest.fixture(autouse=True)
def fake_edits(monkeypatch):
    """`installer.edits` by its contract; KAIUSAP_INSTALLER_REAL_EDITS=1 runs the same tests against the real one."""
    if os.environ.get("KAIUSAP_INSTALLER_REAL_EDITS") == "1":
        import installer.edits
        return installer.edits
    return install_fake_edits(monkeypatch)


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


def plan_lines(text):
    """The numbered plan lines, without their numbers: from the plan's header to the blank line after it."""
    out, inside = [], False
    for line in text.splitlines():
        if line.endswith(("change:", "changes:", "left:")):
            inside, out = True, []
            continue
        if inside and not line.strip():
            break
        parts = line.strip().split("  ", 1)
        if inside and len(parts) == 2 and parts[0].isdigit():
            out.append(parts[1].split("   runs:")[0])
    return out


def go(machine, *argv, answers=("y",), interactive=True):
    ctx = machine.context(interactive=interactive, answers=answers)
    code = main(list(argv), ctx)
    return code, machine.text()


# ----- a fresh install ----------------------------------------------------------------------------------------

def test_fresh_install_with_claude_and_codex(machine):
    code, text = go(machine)
    assert code == 0, text
    assert "kAIusap installer 0.1.0" in text
    assert "✓ Claude Code 2.1.323" in text and "Codex, app-server 0.169.0, daemon running" in text
    assert "– OpenCode               not found, skipped" in text
    assert "This will make 7 changes:" in text
    assert plan_lines(text) == CLAUDE_CODEX_PLAN
    assert "in ~/.codex/config.toml, under [tui]; the file is backed up first" in text
    assert "open Codex terminals reconnect by themselves within a couple of minutes;" in text
    assert machine.commands() == [
        ["uv", "tool", "install", "--reinstall", str(machine.repo)],
        ["claude", "plugin", "marketplace", "add", str(machine.repo)],
        ["claude", "plugin", "install", "kaiusap@kaiusap"],
        ["codex", "plugin", "marketplace", "add", str(machine.repo)],
        ["codex", "plugin", "add", "kaiusap@kaiusap"],
        ["codex", "app-server", "daemon", "restart"],
    ]
    config = machine.codex_config.read_text()
    assert '"activity", "thread-name", "project-name", "thread-id"' in config
    record = machine.record()
    assert record["version"] == "0.1.0" and record["commit"] == COMMIT
    assert record["finished_at"] and record["planned"] == 7
    assert [c["step"] for c in record["changes"]] == ["kaiusap", "claude-marketplace", "claude-plugin",
                                                     "codex-marketplace", "codex-plugin", "codex-title", "codex-daemon"]
    title = record["changes"][5]
    assert title["kind"] == "edit" and title["file"] == str(machine.codex_config) and title["key"] == "terminal_title"
    assert record["previous"] is None
    for n, done in enumerate([f"kaiusap 0.1.0 ({COMMIT[:7]}) installed", "marketplace added to Claude Code",
                              "kaiusap@kaiusap installed in Claude Code", "marketplace added to Codex",
                              "kaiusap@kaiusap installed in Codex", "terminal_title updated",
                              "Codex daemon restarted"], 1):
        assert f"✓ {n:<2} {done}" in text
    assert "Verifying: kaiusap setup" in text and "→ Codex hook approval" in text
    # No session was open, so there are none to bring back: two things, not three.
    assert "Installed. Two things only you can do:" in text and "Bring open sessions back" not in text
    assert "Start Codex and choose Review hooks or Trust all" in text
    assert '"you are api-cld", "you are web-cdx"' in text
    assert "Undo with: ./install.sh --uninstall" in text


def test_sessions_open_are_counted_and_waited_for(machine):
    machine.claude_sessions = [101, 102, 103]
    machine.processes = ["/usr/local/bin/codex", "codex resume 019a", "/bin/zsh"]

    def close_claude(argv):
        if argv[:2] == ["claude", "agents"] and machine.output and "Checking again" in machine.output[-1]:
            machine.claude_sessions = []
    machine.on_call = close_claude
    code, text = go(machine, answers=["y", "", "continue"])
    assert code == 0, text
    before = text.index("⚠ BEFORE PROCEEDING, CLOSE ALL SESSIONS (recommended):")
    assert before < text.index("This will make 7 changes:") < text.index("Proceed? [y/N]")
    assert "Open now: 3 Claude Code sessions, 2 Codex terminals" in text
    assert "  • Claude Code: kaiusap loads once you restart it or run /reload-plugins" in text
    assert ("  • Codex: reconnects by itself within a couple of minutes a"
            "fter the daemon restart, with kaiusap loaded; a running turn has up to 60 seconds to finish first") in text
    assert "Still open: 2 Codex terminals" in text
    assert 'Close them, then press Enter to check again, or type "continue" to go ahead with them open: ' in text


def test_no_sessions_open_skips_the_block(machine):
    code, text = go(machine)
    assert code == 0
    assert "Before proceeding" not in text and "Checking again for open sessions" not in text


# ----- OpenCode -----------------------------------------------------------------------------------------------

def test_opencode_1_links_the_module_and_adds_mcp_kaiusap(tmp_path):
    machine = Machine(tmp_path, claude=None, codex=False, opencode="1.19.5")
    code, text = go(machine)
    assert code == 0, text
    assert "✓ OpenCode 1.19.5        kaiusap's OpenCode 1 plugin; config in ~/.config/opencode" in text
    assert plan_lines(text) == ["Install kaiusap into ~/.local/bin", "Link kaiusap's plugin into OpenCode",
                                "Add kaiusap's MCP server to OpenCode's config"]
    assert "in ~/.config/opencode/opencode.json, as mcp.kaiusap; backed up first" in text
    link = machine.home / ".config/opencode/plugin/kaiusap.ts"
    assert link.is_symlink() and Path(link.readlink()) == machine.repo / "plugins/opencode/kaiusap.ts"
    config = json.loads((machine.home / ".config/opencode/opencode.json").read_text())
    assert config["mcp"]["kaiusap"] == {"type": "local", "command": [str(machine.kaiusap_bin), "mcp", "opencode"]}
    assert not any("service" in argv for argv in machine.calls)
    assert "Bring open sessions back" not in text  # none was open


def test_an_opencode_mcp_entry_setup_rejects_is_shown_and_listed(tmp_path):
    """The installer writes the entry, but what `setup` reports about it is what the user sees."""
    machine = Machine(tmp_path, claude=None, codex=False, opencode="1.19.5")
    name = "kaiusap's MCP server in OpenCode's config"
    detail = "mcp.kaiusap is disabled in ~/.config/opencode/opencode.json (enabled: false)"
    machine.setup_items = [{"item": "kaiusap on the PATH", "done": True}, {"item": name, "done": False, "detail": detail}]
    code, text = go(machine)
    assert code == 0, text
    assert f"✗ {name}   {detail}" in text and f"✓ {name}" not in text
    assert f"kaiusap setup still reports {name} missing: {detail}" in text


def test_opencode_2_links_the_directory_adds_mcp_servers_and_restarts_its_service(tmp_path):
    machine = Machine(tmp_path, claude=None, codex=False, opencode="2.2.7")
    code, text = go(machine)
    assert code == 0, text
    assert "kaiusap's OpenCode 2 plugin" in text
    assert plan_lines(text) == ["Install kaiusap into ~/.local/bin", "Link kaiusap's plugin into OpenCode",
                                "Add kaiusap's MCP server to OpenCode's config", "⚠ Restart OpenCode's service"]
    assert "runs: opencode service restart" in text
    assert 'open OpenCode terminals show "Reconnecting" and reattach;' in text
    link = machine.home / ".config/opencode/plugins/kaiusap"
    assert link.is_symlink() and Path(link.readlink()) == machine.repo / "plugins/opencode2"
    config = json.loads((machine.home / ".config/opencode/opencode.json").read_text())
    assert config["mcp"]["servers"]["kaiusap"] == {"type": "local", "codemode": False,
                                                   "command": [str(machine.kaiusap_bin), "mcp", "opencode2"]}
    assert machine.commands()[-1] == ["opencode", "service", "restart"]
    assert not (machine.kaiusap_home / "settings.json").exists()


def test_opencode_2_under_another_command_sets_opencode2_command(tmp_path):
    machine = Machine(tmp_path, claude=None, codex=False, opencode=None)
    machine.opencode_version = "2.2.7"
    machine.tool("opencode2")
    config = tmp_path / "oc2config"
    code, text = go(machine, "--opencode", "2", "--opencode-command", "opencode2", "--opencode-config", str(config))
    assert code == 0, text
    assert "Set opencode2_command to opencode2 in kaiusap's settings" in text
    assert json.loads((machine.kaiusap_home / "settings.json").read_text()) == {"opencode2_command": "opencode2"}
    assert (config / "plugins/kaiusap").is_symlink()
    assert ["opencode2", "service", "restart"] in machine.commands()
    setup = [argv for argv in machine.calls if argv[1:3] == ["setup", "--json"]][0]
    assert setup[3:] == ["--opencode", "2", "--opencode-command", "opencode2", "--opencode-config", str(config)]


# ----- changing nothing -----------------------------------------------------------------------------------------

def test_plan_flag_changes_nothing(machine):
    code, text = go(machine, "--plan", answers=())
    assert code == 0
    assert plan_lines(text) == CLAUDE_CODEX_PLAN
    assert "Nothing was changed (--plan)." in text
    assert machine.commands() == [] and not machine.kaiusap_home.exists()


def test_without_a_terminal_it_changes_nothing(machine):
    code, text = go(machine, interactive=False, answers=())
    assert code == 0
    assert "There's no terminal to ask on, so nothing was changed." in text
    assert machine.commands() == [] and not machine.kaiusap_home.exists()


def test_answering_no_changes_nothing(machine):
    code, text = go(machine, answers=["n"])
    assert machine.commands() == [] and not machine.kaiusap_home.exists()
    assert "Nothing was changed." in text


def test_missing_requirements_stop_with_every_problem_and_nothing_changed(machine):
    (machine.bin / "rustc").unlink()
    machine.claude_version = "2.1.200"
    code, text = go(machine)
    assert code == 1
    assert "✗ rustc                  not found" in text and "fix: install Rust from https://rustup.rs" in text
    assert "✗ Claude Code 2.1.200    needs 2.1.224 or later" in text and "fix: claude update" in text
    assert "2 problems. Nothing was changed." in text
    assert "Proceed?" not in text and machine.commands() == [] and not machine.kaiusap_home.exists()


def test_a_rustc_that_doesnt_run_is_a_problem(machine):
    """A rustup shim with no default toolchain is on the PATH but can't build: caught before any change."""
    machine.rustc_broken = True
    code, text = go(machine)
    assert code == 1
    assert "✗ rustc                  found, but rustc --version fails" in text and "fix: rustup default stable" in text
    assert "Proceed?" not in text and not machine.kaiusap_home.exists()


def test_no_provider_stops(tmp_path):
    machine = Machine(tmp_path, claude=None, codex=False)
    code, text = go(machine)
    assert code == 1 and "No provider found" in text and machine.commands() == []


# ----- stopping and running again ---------------------------------------------------------------------------------

def test_a_failure_stops_and_records_what_was_done(machine):
    machine.fail = {("codex", "plugin", "marketplace", "add"): 1}
    code, text = go(machine)
    assert code == 1
    assert "Stopped at change 4 of 7: it failed, so nothing after it was made." in text
    assert "./install.sh --uninstall to undo the 3 made" in text
    record = machine.record()
    assert record["finished_at"] is None and record["planned"] == 7
    assert [c["step"] for c in record["changes"]] == ["kaiusap", "claude-marketplace", "claude-plugin"]
    assert ["codex", "plugin", "add", "kaiusap@kaiusap"] not in machine.commands()


def test_ctrl_c_mid_step_finishes_the_step_then_stops(machine):
    def interrupt(argv):
        if argv[:3] == ["claude", "plugin", "install"]:
            machine.ctx.stop_requested = True  # what the SIGINT handler does while the command runs
    machine.on_call = interrupt
    code, text = go(machine)
    assert code == 130
    assert "✓ 3  kaiusap@kaiusap installed in Claude Code" in text
    assert "Stopped after change 3 of 7. Each change either finished or wasn't started." in text
    assert "Run ./install.sh again to finish, or ./install.sh --uninstall to undo these 3." in text
    assert [c["step"] for c in machine.record()["changes"]] == ["kaiusap", "claude-marketplace", "claude-plugin"]
    assert machine.commands()[-1] == ["claude", "plugin", "install", "kaiusap@kaiusap"]


def test_stopping_before_the_first_change_writes_no_record(machine):
    code, text = go(machine, answers=[])  # EOF at the question
    assert not machine.kaiusap_home.exists()


def stop_after_three(machine):
    def interrupt(argv):
        if argv[:3] == ["claude", "plugin", "install"]:
            machine.ctx.stop_requested = True
    machine.on_call = interrupt
    assert go(machine)[0] == 130
    machine.on_call = None
    machine.output.clear()
    machine.calls.clear()


def test_resume_plans_only_what_is_left(machine):
    stop_after_three(machine)
    code, text = go(machine)
    assert code == 0, text
    assert "You stopped an install at 16:17 today after 3 of 7 changes. Picking up from there." in text
    assert "Checking this machine again. Nothing is changed yet." in text
    assert text.count("done earlier") == 3
    assert "4 changes left:" in text
    assert plan_lines(text) == CLAUDE_CODEX_PLAN[3:]
    assert " 4  Add the kaiusap marketplace to Codex" in text
    assert machine.commands()[0] == ["codex", "plugin", "marketplace", "add", str(machine.repo)]
    record = machine.record()
    assert record["finished_at"] and record["planned"] == 7 and len(record["changes"]) == 7


def test_resume_reinstalls_what_was_removed_by_hand(machine):
    stop_after_three(machine)
    machine.claude_json("plugins/installed_plugins.json", lambda d: d["plugins"].pop("kaiusap@kaiusap"))
    code, text = go(machine)
    assert code == 0, text
    assert "Install the Claude Code plugin" in plan_lines(text)
    assert text.count("done earlier") == 2
    assert ["claude", "plugin", "install", "kaiusap@kaiusap"] in machine.commands()


def test_everything_in_place_changes_nothing(machine):
    assert go(machine)[0] == 0
    machine.output.clear()
    machine.calls.clear()
    code, text = go(machine)
    assert code == 0
    assert "is installed, the same as this checkout" in text and "Everything is in place. Nothing to change." in text
    assert machine.commands() == []


def test_a_finished_install_with_kaiusap_removed_by_hand_reinstalls_it(machine):
    assert go(machine)[0] == 0
    machine.kaiusap_bin.unlink()
    machine.installed = None
    machine.output.clear()
    machine.calls.clear()
    code, text = go(machine)
    assert code == 0, text
    assert "was installed from this checkout" in text and "upgrades" not in text
    assert plan_lines(text)[0] == "Install kaiusap into ~/.local/bin"
    assert machine.commands()[0] == ["uv", "tool", "install", "--reinstall", str(machine.repo)]
    assert len(machine.record()["changes"]) > 7  # the earlier run's changes are kept, so uninstall still sees them


def test_a_conflicting_key_is_left_and_listed(machine):
    machine.codex_config.parent.mkdir(parents=True)
    machine.codex_config.write_text('[tui]\nterminal_title = "mine"\n')
    code, text = go(machine)
    assert code == 0, text
    assert "Add thread-id to Codex's terminal title" not in plan_lines(text)
    assert "Codex's terminal title: ~/.codex/config.toml already holds something else there, so I left it." in text
    assert machine.codex_config.read_text().count("mine") == 1


# ----- upgrade --------------------------------------------------------------------------------------------------

def upgrade_machine(tmp_path, store_from=1, store_to=1, monkeypatch=None):
    machine = Machine(tmp_path, version="0.2.0")
    machine.commit = OLD_COMMIT
    machine.versions = {OLD_COMMIT: "0.2.0", COMMIT: "0.3.0"}
    assert go(machine)[0] == 0
    machine.output.clear()
    machine.calls.clear()
    machine.commit = COMMIT
    Machine.make_tree(machine.repo, "0.3.0")
    (machine.repo / "plugins/codex/hooks/hooks.json").write_text('{"hooks": {"changed": true}}\n')
    return machine


def test_upgrade_refreshes_the_codex_plugin_and_restarts(tmp_path):
    machine = upgrade_machine(tmp_path)
    code, text = go(machine)
    assert code == 0, text
    assert "kaiusap 0.2.0 (b7c27e1) is installed. This upgrades it to 0.3.0 (e26fa5c)." in text
    assert plan_lines(text) == ["Upgrade kaiusap to 0.3.0 (e26fa5c)", "Refresh the Codex plugin to 0.3.0 (e26fa5c)",
                                "⚠ Restart the Codex daemon"]
    assert "→ Codex will ask you to approve kaiusap's hooks again" in text and "they changed" not in text
    assert "No change needed: Claude Code plugin, Codex's terminal title." in text
    assert machine.commands() == [["uv", "tool", "install", "--reinstall", str(machine.repo)],
                                  ["codex", "plugin", "add", "kaiusap@kaiusap"],
                                  ["codex", "app-server", "daemon", "restart"]]
    record = machine.record()
    assert record["version"] == "0.3.0" and record["previous"]["version"] == "0.2.0"
    assert record["previous"]["commit"] == OLD_COMMIT and record["previous"]["store_backup"] is None
    assert "folder" not in record["previous"]  # version folders are Windows'
    assert len(record["changes"]) == 7 + 3
    assert "Upgraded to 0.3.0." in text and "If something's wrong: ./install.sh --rollback" in text
    assert "old version" not in text and "removal" not in {c["step"] for c in record["changes"]}  # Windows' only
    assert "you are" not in text
    assert not list(tmp_path.glob("home/.kaiusap.backup-*"))


def test_an_upgrade_names_the_build_open_sessions_keep_running(tmp_path):
    """Two versions: the sessions left open are told them bare (two builds of one version are named with their
    commits)."""
    machine = upgrade_machine(tmp_path)
    machine.claude_sessions = [101]
    code, text = go(machine, "--plan")
    assert code == 0, text
    assert "  • Claude Code: hooks run 0.3.0 at once; kaiusap's tools stay on 0.2.0 until you restart it" in text


def test_an_upgrade_names_each_build_with_its_commit_time(tmp_path):
    """The commit's time, in local time, beside its hash; a record from before the time was kept shows none,
    and the time this run installs is kept for the next one."""
    from datetime import datetime
    machine = upgrade_machine(tmp_path)
    machine.commit_dates[COMMIT] = "2026-11-16T15:22:00-05:00"
    machine.claude_sessions = [101]
    code, text = go(machine, "--plan")
    assert code == 0, text
    when = datetime.fromisoformat("2026-11-16T15:22:00-05:00").astimezone().strftime("%Y-%m-%d %H:%M")
    assert f"kaiusap 0.2.0 (b7c27e1) is installed. This upgrades it to 0.3.0 (e26fa5c, committed {when})." in text
    assert f"Upgrade kaiusap to 0.3.0 (e26fa5c, committed {when})" in plan_lines(text)
    assert "  • Claude Code: hooks run 0.3.0 at once; kaiusap's tools stay on 0.2.0 until you restart it" in text
    machine.claude_sessions = []
    assert go(machine)[0] == 0
    assert machine.record()["commit_date"] == "2026-11-16T15:22:00-05:00"


def test_a_rollback_leaves_the_earlier_builds_own_commit_time(tmp_path):
    """The record a rollback leaves names the earlier build with that build's commit time, not the time of the build
    it rolled back from, and the next run names it so."""
    from kaiusap.build import committed, label
    old_date, new_date = "2026-12-06T23:32:00-05:00", "2026-12-07T14:48:00-05:00"
    machine = Machine(tmp_path, version="0.2.0")
    machine.commit = OLD_COMMIT
    machine.versions = {OLD_COMMIT: "0.2.0", COMMIT: "0.3.0"}
    machine.commit_dates.update({OLD_COMMIT: old_date, COMMIT: new_date})
    assert go(machine)[0] == 0
    machine.commit = COMMIT
    Machine.make_tree(machine.repo, "0.3.0")
    assert go(machine)[0] == 0 and machine.record()["commit_date"] == new_date
    code, text = go(machine, "--rollback")
    assert code == 0, text
    assert machine.record()["commit_date"] == old_date
    assert label(machine.record()) == f"0.2.0 ({OLD_COMMIT[:7]}, committed {committed(old_date)})"
    machine.output.clear()
    code, text = go(machine, "--plan")
    assert code == 0 and f"kaiusap {label(machine.record())} is installed. This upgrades it to" in text


def test_upgrade_always_refreshes_codex_even_with_unchanged_files(tmp_path):
    machine = upgrade_machine(tmp_path)
    (machine.repo / "plugins/codex/hooks/hooks.json").write_text('{"hooks": {}}\n')
    for cached in (machine.home / ".codex/plugins/cache/kaiusap/kaiusap").iterdir():
        Machine.make_tree(machine.tmp / "same", "0.3.0")
    code, text = go(machine)
    assert "Refresh the Codex plugin to 0.3.0 (e26fa5c)" in plan_lines(text)


class FormatTwo:
    """A store format module, as `kaiusap.storeformat` will give it."""
    STORE_FORMAT = 2

    def __init__(self):
        self.migrated = []

    @staticmethod
    def read_format(root):
        try:
            return json.loads((Path(root) / "store.json").read_text())["format"], None
        except FileNotFoundError:
            return 1, None

    def migrate(self, root, to=2):
        self.migrated.append((root, to))
        (Path(root) / "store.json").write_text(json.dumps({"format": to}))


def test_upgrade_backs_up_and_migrates_the_store_when_its_format_changes(tmp_path, monkeypatch):
    machine = upgrade_machine(tmp_path)
    module = FormatTwo()
    import installer.checks
    monkeypatch.setattr(installer.checks, "storeformat", lambda: module)
    import installer.plan
    monkeypatch.setattr(installer.plan, "storeformat", lambda: module)
    code, text = go(machine)
    assert code == 0, text
    assert plan_lines(text)[:3] == ["Back up your mail and records", "Update the store's format from 1 to 2",
                                    "Upgrade kaiusap to 0.3.0 (e26fa5c)"]
    backup = machine.home / ".kaiusap.backup-261113161700"
    assert backup.is_dir() and (backup / "install.json").exists()
    assert module.migrated == [(machine.kaiusap_home, 2)]
    assert machine.record()["previous"]["store_backup"] == str(backup)
    assert machine.record()["previous"]["store_format"] == 1


def test_upgrade_leaves_the_store_alone_without_a_format_change(tmp_path, monkeypatch):
    machine = upgrade_machine(tmp_path)
    module = FormatTwo()
    module.STORE_FORMAT = 1
    import installer.checks
    import installer.plan
    monkeypatch.setattr(installer.checks, "storeformat", lambda: module)
    monkeypatch.setattr(installer.plan, "storeformat", lambda: module)
    code, text = go(machine)
    assert "Back up your mail" not in text and module.migrated == []


def test_a_store_newer_than_this_kaiusap_stops(tmp_path, monkeypatch):
    machine = upgrade_machine(tmp_path)
    module = FormatTwo()
    module.STORE_FORMAT = 1
    (machine.kaiusap_home / "store.json").write_text(json.dumps({"format": 3}))
    import installer.checks
    monkeypatch.setattr(installer.checks, "storeformat", lambda: module)
    code, text = go(machine)
    assert code == 1 and "format 3, newer than this kaiusap knows (format 1)" in text
    assert machine.commands() == []


# ----- uninstall --------------------------------------------------------------------------------------------------

def test_uninstall_removes_only_what_was_recorded_and_asks_before_deleting_the_store(machine):
    machine.codex_config.parent.mkdir(parents=True)
    machine.codex_config.write_text(dump_toml({"tui": {"terminal_title": ["mine"]}}))
    assert go(machine)[0] == 0
    machine.output.clear()
    machine.calls.clear()
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code == 0, text
    assert "kAIusap uninstaller 0.1.0" in text
    assert plan_lines(text) == ["Remove the Claude Code plugin and its marketplace",
                                "Remove the Codex plugin and its marketplace",
                                'Remove "thread-id" from [tui] terminal_title in ~/.codex/config.toml',
                                "⚠ Restart the Codex daemon", "Uninstall kaiusap from ~/.local/bin",
                                "Ask about your mail in ~/.kaiusap/"]
    assert machine.commands() == [["claude", "plugin", "uninstall", "kaiusap@kaiusap"],
                                  ["claude", "plugin", "marketplace", "remove", "kaiusap"],
                                  ["codex", "plugin", "remove", "kaiusap@kaiusap"],
                                  ["codex", "plugin", "marketplace", "remove", "kaiusap"],
                                  ["codex", "app-server", "daemon", "restart"],
                                  ["uv", "tool", "uninstall", "kaiusap"]]
    assert 'terminal_title = ["mine"]' in machine.codex_config.read_text()
    assert "Delete it? [y/N] " in text and "Kept ~/.kaiusap/" in text
    assert machine.kaiusap_home.is_dir() and not (machine.kaiusap_home / "install.json").exists()
    assert list(machine.kaiusap_home.glob("install.uninstalled-*.json"))
    assert "Uninstalled. One thing only you can do:" in text
    assert "Restart open Claude Code sessions, or run /reload-plugins in each." in text


def test_uninstall_leaves_what_was_there_before_and_what_changed_since(tmp_path):
    machine = Machine(tmp_path, claude="2.1.323", codex=False, opencode="1.19.5")
    machine.install_claude_plugin()  # installed by hand before: never recorded, never removed
    assert go(machine)[0] == 0
    config = machine.home / ".config/opencode/opencode.json"
    data = json.loads(config.read_text())
    data["mcp"]["kaiusap"]["enabled"] = True  # the user changed it since
    config.write_text(json.dumps(data))
    machine.output.clear()
    machine.calls.clear()
    code, text = go(machine, "--uninstall", answers=["y", "y"])
    assert code == 0, text
    assert not any(argv[0] == "claude" and "uninstall" in argv for argv in machine.commands())
    assert "mcp.kaiusap in ~/.config/opencode/opencode.json was changed after install, so I left it." in text
    assert json.loads(config.read_text())["mcp"]["kaiusap"]["enabled"] is True
    assert not (machine.home / ".config/opencode/plugin/kaiusap.ts").exists()
    assert not machine.kaiusap_home.exists() and "Deleted ~/.kaiusap/" in text


def codex_plugin_commands(machine):
    return [argv for argv in machine.commands() if argv[:2] == ["codex", "plugin"]]


REMOVE_CODEX_PLUGIN = ["codex", "plugin", "remove", "kaiusap@kaiusap"]
REMOVE_CODEX_MARKETPLACE = ["codex", "plugin", "marketplace", "remove", "kaiusap"]


def moved_codex_marketplace(machine, tmp_path):
    """An install that found Codex's kaiusap plugin from another folder: it moved the marketplace and recorded only
    that, though it installed the plugin too."""
    other = tmp_path / "other-clone"
    other.mkdir()
    machine.install_codex_plugin(marketplace=other)
    assert go(machine)[0] == 0
    steps = {change["step"] for change in machine.record()["changes"]}
    assert "codex-marketplace" in steps and "codex-plugin" not in steps
    machine.output.clear()
    machine.calls.clear()


def test_an_uninstall_removes_codexs_plugin_after_an_install_that_moved_its_marketplace(machine, tmp_path):
    moved_codex_marketplace(machine, tmp_path)
    code, text = go(machine, "--uninstall", "--plan")
    assert code == 0 and "Remove the Codex plugin and its marketplace" in plan_lines(text)
    machine.output.clear()
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code == 0, text
    assert codex_plugin_commands(machine) == [REMOVE_CODEX_PLUGIN, REMOVE_CODEX_MARKETPLACE]
    assert not machine.codex_has_plugin()


def test_an_uninstall_run_again_after_a_stop_removes_codexs_plugin(machine, tmp_path):
    moved_codex_marketplace(machine, tmp_path)
    machine.fail[("claude", "plugin", "uninstall")] = 1
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code != 0 and codex_plugin_commands(machine) == []
    machine.fail.clear()
    machine.output.clear()
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code == 0, text
    assert codex_plugin_commands(machine) == [REMOVE_CODEX_PLUGIN, REMOVE_CODEX_MARKETPLACE]
    assert not machine.codex_has_plugin()


def test_an_uninstall_stops_when_codex_cant_remove_its_plugin_and_the_run_again_removes_it(machine):
    """Codex can't remove its plugin while an open session keeps it in use: the uninstall stops there, says to close
    Codex, restart its daemon and run it again, and keeps the marketplace; the run again removes both."""
    assert go(machine)[0] == 0
    machine.output.clear()
    machine.calls.clear()
    machine.fail[tuple(REMOVE_CODEX_PLUGIN)] = 1
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code == 1
    assert ("Codex couldn't remove kaiusap's plugin. A Codex session that is still open, or Codex's background "
            "server, keeps it in use: close Codex (every window and session), run codex app-server daemon restart, "
            "then run ./install.sh --uninstall again.") in text
    assert codex_plugin_commands(machine) == [REMOVE_CODEX_PLUGIN]
    assert machine.codex_has_plugin() and "kaiusap" in tomllib.loads(machine.codex_config.read_text())["marketplaces"]
    machine.fail.clear()
    machine.output.clear()
    machine.calls.clear()
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code == 0, text
    assert codex_plugin_commands(machine) == [REMOVE_CODEX_PLUGIN, REMOVE_CODEX_MARKETPLACE]
    assert not machine.codex_has_plugin()


@pytest.mark.parametrize("left", ["entry and copy", "copy", "entry", "neither"])
def test_an_uninstall_removes_codexs_plugin_when_codex_has_its_entry_or_its_copy(machine, left):
    assert go(machine)[0] == 0
    if "entry" not in left:
        machine.codex_toml(lambda data: data["plugins"].pop("kaiusap@kaiusap"))
    if "copy" not in left:
        shutil.rmtree(machine.home / ".codex/plugins/cache/kaiusap")
    machine.output.clear()
    machine.calls.clear()
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code == 0, text
    removed = [] if left == "neither" else [REMOVE_CODEX_PLUGIN]
    assert codex_plugin_commands(machine) == removed + [REMOVE_CODEX_MARKETPLACE]
    assert not machine.codex_has_plugin()


def test_uninstall_without_a_record_changes_nothing(machine):
    code, text = go(machine, "--uninstall")
    assert code == 1 and "There's no install record" in text and machine.commands() == []
    # The removal commands are printed in full, pointing at nothing the user can't see.
    for line in ("claude plugin uninstall kaiusap@kaiusap", "codex plugin remove kaiusap@kaiusap",
                 "codex app-server daemon restart", "uv tool uninstall kaiusap", "~/.kaiusap/ holds every message"):
        assert line in text
    assert "docs/" not in text


# ----- rollback ---------------------------------------------------------------------------------------------------

def test_rollback_reinstalls_the_previous_commit_and_refreshes_codex(tmp_path):
    machine = upgrade_machine(tmp_path)
    assert go(machine)[0] == 0
    machine.output.clear()
    machine.calls.clear()
    code, text = go(machine, "--rollback")
    assert code == 0, text
    assert ("kaiusap 0.3.0 (e26fa5c) is installed. Rolling back to 0.2.0 (b7c27e1), the version it replaced at "
            "16:17 today.") in text
    assert plan_lines(text) == ["Reinstall kaiusap 0.2.0", "Refresh the Codex plugin to 0.2.0", "⚠ Restart the Codex daemon"]
    commands = machine.commands()
    worktrees = [argv for argv in commands if argv[3:5] == ["worktree", "add"]]
    assert len(worktrees) == 2 and all(argv[-1] == OLD_COMMIT for argv in worktrees)
    tree = worktrees[0][-2]
    assert ["uv", "tool", "install", "--reinstall", tree] in commands
    assert commands[-1] == ["codex", "app-server", "daemon", "restart"]
    assert machine.installed["commit"] == OLD_COMMIT
    cache = machine.home / ".codex/plugins/cache/kaiusap/kaiusap"
    assert [p.name for p in cache.iterdir()] == ["0.2.0"]
    assert tomllib_source(machine) == str(machine.repo)  # Codex's marketplace points at the checkout again
    record = machine.record()
    assert record["version"] == "0.2.0" and record["previous"] is None and "rollback" not in record
    assert len(record["changes"]) == 7
    # the refresh makes Codex ask about the hooks again: the one reminder, the same as an install's
    assert REMIND in text and "approve kaiusap's hooks again, if it asks" not in text
    assert "open Codex terminals reconnect by themselves within a couple of minutes;" in text  # the shared step
    assert not list(tmp_path.glob("kaiusap-rollback-*"))
    assert "Rolled back to 0.2.0." in text


def tomllib_source(machine):
    import tomllib
    return tomllib.loads(machine.codex_config.read_text())["marketplaces"]["kaiusap"]["source"]


def test_rollback_puts_the_store_back_naming_mail_it_loses(tmp_path, monkeypatch):
    machine = upgrade_machine(tmp_path)
    module = FormatTwo()
    import installer.checks
    import installer.plan
    monkeypatch.setattr(installer.checks, "storeformat", lambda: module)
    monkeypatch.setattr(installer.plan, "storeformat", lambda: module)
    (machine.kaiusap_home / "messages").mkdir()
    (machine.kaiusap_home / "messages" / "20261113T201000Z-aaaaaa.json").write_text(json.dumps(
        {"created": "2026-11-13T20:10:00Z", "from": {"handle": "a"}, "to": {"handle": "b"}, "subject": "old"}))
    assert go(machine)[0] == 0
    (machine.kaiusap_home / "messages" / "20261113T213100Z-bbbbbb.json").write_text(json.dumps(
        {"created": "2026-11-13T21:31:00Z", "from": {"handle": "reviewer"}, "to": {"handle": "builder"},
         "subject": "schema check"}))
    machine.output.clear()
    machine.calls.clear()
    code, text = go(machine, "--rollback")
    assert code == 0, text
    assert plan_lines(text)[0] == "⚠ Put back your mail and records from before the upgrade"
    assert "1 message since the upgrade isn't in it and will be lost:" in text
    assert 'reviewer → builder   "schema check"' in text
    kept = machine.home / ".kaiusap.rolled-back-261113161700"
    assert (kept / "messages" / "20261113T213100Z-bbbbbb.json").exists()
    assert not (machine.kaiusap_home / "messages" / "20261113T213100Z-bbbbbb.json").exists()
    assert (machine.kaiusap_home / "messages" / "20261113T201000Z-aaaaaa.json").exists()
    assert machine.record()["version"] == "0.2.0"


def test_rollback_undoes_settings_edits_the_upgrade_added(tmp_path):
    machine = upgrade_machine(tmp_path)
    machine.codex_toml(lambda d: d["tui"].update(terminal_title=["activity"]))  # thread-id gone by hand
    assert go(machine)[0] == 0  # the upgrade adds it again
    assert "thread-id" in machine.codex_config.read_text()
    machine.output.clear()
    machine.calls.clear()
    code, text = go(machine, "--rollback")
    assert code == 0, text
    assert 'Remove "thread-id" from [tui] terminal_title in ~/.codex/config.toml' in plan_lines(text)
    assert "thread-id" not in machine.codex_config.read_text()


def test_rollback_without_an_upgrade_changes_nothing(machine):
    assert go(machine)[0] == 0
    machine.calls.clear()
    code, text = go(machine, "--rollback")
    assert code == 1 and "nothing to roll back to" in text and machine.commands() == []


def test_commands_get_the_callers_pythonpath_not_the_checkout(tmp_path):
    """install.sh puts the checkout on PYTHONPATH for the installer only; an installed kaiusap run with it would import
    the checkout's code and report no commit, so commands get the caller's PYTHONPATH back (or none)."""
    from installer.context import Context
    ctx = Context(environ={"PYTHONPATH": "/repo:/repo/src", "KAIUSAP_INSTALLER_PYTHONPATH": "", "PATH": "/bin"})
    assert "PYTHONPATH" not in ctx.environ and "KAIUSAP_INSTALLER_PYTHONPATH" not in ctx.environ
    ctx = Context(environ={"PYTHONPATH": "/repo:/repo/src:/mine", "KAIUSAP_INSTALLER_PYTHONPATH": "/mine", "PATH": "/bin"})
    assert ctx.environ["PYTHONPATH"] == "/mine"


def test_uninstall_removes_a_link_recorded_twice_once(tmp_path):
    """A repair run records the OpenCode link again; uninstall removes it once (found in the Linux run)."""
    machine = Machine(tmp_path, claude=None, codex=False, opencode="1.19.5")
    assert go(machine)[0] == 0
    link = machine.home / ".config/opencode/plugin/kaiusap.ts"
    link.unlink()
    machine.output.clear()
    assert go(machine)[0] == 0 and link.is_symlink()  # the repair run relinks it and records it again
    machine.output.clear()
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code == 0, text
    assert plan_lines(text).count("Remove kaiusap's plugin link from OpenCode") == 1
    assert not link.exists() and not link.is_symlink()


def test_only_the_kinds_of_session_that_were_open_are_listed_to_bring_back(machine):
    machine.claude_sessions = [4242]
    code, text = go(machine, answers=["y", "continue"])
    assert code == 0, text
    assert "Bring open sessions back." in text and "Claude Code: restart it, or run /reload-plugins in it" in text
    assert "Codex: open terminals reconnect" not in text


def test_marketplaces_pointing_at_another_checkout_are_moved_to_this_one(machine, tmp_path):
    """Both marketplaces named another clone of the repo while the install ran from this one; Codex's refresh
    would have copied the other clone's plugin. Each is removed, added from this checkout and its plugin installed
    again, named in the plan."""
    other = tmp_path / "other-clone"
    other.mkdir()
    machine.install_claude_plugin(marketplace=other)
    machine.install_codex_plugin(marketplace=other)
    code, text = go(machine, "--plan")
    assert code == 0, text
    lines = plan_lines(text)
    assert "Point Claude Code's kaiusap marketplace at this checkout" in lines
    assert "Point Codex's kaiusap marketplace at this checkout" in lines
    assert "Refresh the Codex plugin to 0.1.0" not in lines and "Install the Codex plugin" not in lines
    assert f"it reads kaiusap's plugin from {other}" in text
    machine.output.clear()
    machine.calls.clear()
    code, text = go(machine, answers=["y"])
    assert code == 0, text
    commands = machine.commands()
    for provider, add in (("claude", "install"), ("codex", "add")):
        start = commands.index([provider, "plugin", "marketplace", "remove", "kaiusap"])
        assert commands[start + 1] == [provider, "plugin", "marketplace", "add", str(machine.repo)]
        assert commands[start + 2] == [provider, "plugin", add, "kaiusap@kaiusap"]
    machine.output.clear()
    assert "Everything is in place" in go(machine, "--plan")[1]  # pointing here now, so nothing moves again


def test_a_marketplace_already_pointing_here_is_left_alone(machine):
    machine.install_claude_plugin()
    code, text = go(machine, "--plan")
    assert code == 0 and "Point Claude Code's kaiusap marketplace" not in text


# ----- a checkout moved or renamed after kaiusap was installed from it ------------------------------------------

def test_an_opencode_plugin_link_to_another_checkout_is_pointed_here_even_when_it_leads_nowhere(tmp_path):
    """The link named the old checkout's plugins/opencode/kaiusap.ts, which no longer existed; the installer left it
    "in the way" and suggested an ln -s that the dead link would refuse. It's kaiusap's link, so it's moved here."""
    machine = Machine(tmp_path, claude=None, codex=False, opencode="1.19.5")
    link = machine.home / ".config/opencode/plugin/kaiusap.ts"
    link.parent.mkdir(parents=True)
    old = tmp_path / "old-checkout" / "plugins" / "opencode" / "kaiusap.ts"
    link.symlink_to(old)  # the old checkout is gone: the link leads nowhere
    code, text = go(machine, "--plan")
    assert code == 0, text
    assert "Point OpenCode's plugin at this checkout" in plan_lines(text)
    assert f"it reads kaiusap's plugin from {old} now; this points it at" in text
    assert "so I left it" not in text
    machine.output.clear()
    code, text = go(machine)
    assert code == 0, text
    assert link.is_symlink() and Path(os.readlink(link)) == machine.repo / "plugins/opencode/kaiusap.ts"
    change = next(c for c in machine.record()["changes"] if c["step"] == "opencode-link")
    assert change["record"]["replaced"] == str(old)
    machine.output.clear()
    assert "Point OpenCode's plugin" not in go(machine, "--plan")[1]  # pointing here now, so nothing moves again


def test_an_opencode_2_plugin_link_to_another_checkout_is_pointed_here(tmp_path):
    machine = Machine(tmp_path, claude=None, codex=False, opencode="2.2.7")
    link = machine.home / ".config/opencode/plugins/kaiusap"
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / "old-checkout" / "plugins" / "opencode2")
    code, text = go(machine)
    assert code == 0, text
    assert "Point OpenCode's plugin at this checkout" in plan_lines(text)
    assert Path(os.readlink(link)) == machine.repo / "plugins/opencode2"


def test_a_file_that_isnt_kaiusaps_plugin_is_still_left_with_one_note(tmp_path):
    machine = Machine(tmp_path, claude=None, codex=False, opencode="1.19.5")
    plugin = machine.home / ".config/opencode/plugin/kaiusap.ts"
    plugin.parent.mkdir(parents=True)
    plugin.write_text("// someone else's kaiusap.ts\n")
    machine.setup_items = [{"item": "OpenCode plugin", "done": False, "detail": "not this kaiusap's",
                            "command": "mkdir -p x && ln -s y z"}]
    code, text = go(machine)
    assert code == 0, text
    assert "OpenCode's plugin: ~/.config/opencode/plugin/kaiusap.ts isn't kaiusap's plugin, so I left it." in text
    assert "kaiusap setup still reports OpenCode plugin missing" not in text  # the note above covers it
    assert plugin.read_text() == "// someone else's kaiusap.ts\n"


def test_an_mcp_entry_naming_kaiusap_without_its_full_path_is_in_place_with_no_note(tmp_path):
    """`setup` accepts {"command": ["kaiusap", "mcp", "opencode"]}; the installer left it, but also listed it as
    holding "something else"."""
    machine = Machine(tmp_path, claude=None, codex=False, opencode="1.19.5")
    config = machine.home / ".config/opencode/opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcp": {"kaiusap": {"type": "local", "command": ["kaiusap", "mcp", "opencode"]}}}))
    code, text = go(machine)
    assert code == 0, text
    assert "Add kaiusap's MCP server to OpenCode's config" not in plan_lines(text)
    assert "already holds something else" not in text
    assert json.loads(config.read_text())["mcp"]["kaiusap"]["command"] == ["kaiusap", "mcp", "opencode"]


def test_plan_flag_shows_what_it_will_leave_for_you(machine):
    machine.codex_config.parent.mkdir(parents=True)
    machine.codex_config.write_text('[tui]\nterminal_title = "mine"\n')
    code, text = go(machine, "--plan")
    assert code == 0, text
    assert "I'll leave these for you (they're in the closing list too):" in text
    assert "Codex's terminal title: ~/.codex/config.toml already holds something else there, so I left it." in text
    assert text.index("I'll leave these for you") < text.index("Nothing was changed (--plan).")


def test_a_left_key_is_listed_once_not_again_from_setups_report(machine):
    machine.codex_config.parent.mkdir(parents=True)
    machine.codex_config.write_text('[tui]\nterminal_title = "mine"\n')
    machine.setup_items = [{"item": "thread-id in Codex's [tui] terminal_title", "done": False,
                            "detail": "terminal_title has no thread-id", "command": "add it"}]
    code, text = go(machine)
    assert code == 0, text
    closing = text[text.index("Installed."):]
    assert closing.count("Codex's terminal title") == 1
    assert "kaiusap setup still reports thread-id" not in closing


def test_a_kaiusap_installed_before_the_installer_isnt_told_to_name_its_sessions(machine):
    """No install record (kaiusap was installed by hand), but the store already has handles: "say who it is" is
    noise there."""
    machine.kaiusap_home.mkdir(parents=True, exist_ok=True)
    (machine.kaiusap_home / "handles.jsonl").write_text('{"handle": "api-cld"}\n')
    code, text = go(machine)
    assert code == 0, text
    assert "say who it is" not in text


# ----- the inbox token file -----------------------------------------------------------------------------------------

TOKENS = ("sessions/claude/inbox-tokens", "sessions/claude/inbox-tokens.lock")


def put_tokens(home, text):
    for name in TOKENS:
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_text(text)


def test_the_token_files_are_the_ones_kaiusap_keeps():
    from kaiusap.adapters import claude_tokens
    from kaiusap.store import Store
    import installer.plan
    store = Store(Path("/s"))
    assert installer.plan.TOKEN_FILES == (claude_tokens.path(store).relative_to(store.root).as_posix(),
                                          claude_tokens.LOCK)


def test_a_store_backup_holds_no_inbox_tokens(tmp_path, monkeypatch):
    machine = upgrade_machine(tmp_path)
    module = FormatTwo()
    import installer.checks
    import installer.plan
    monkeypatch.setattr(installer.checks, "storeformat", lambda: module)
    monkeypatch.setattr(installer.plan, "storeformat", lambda: module)
    put_tokens(machine.kaiusap_home, "today")
    (machine.kaiusap_home / "sessions" / "claude" / "transcripts.json").write_text("{}")
    assert go(machine)[0] == 0
    backup = machine.home / ".kaiusap.backup-261113161700"
    assert (backup / "sessions" / "claude" / "transcripts.json").exists()
    assert not any((backup / name).exists() for name in TOKENS)
    assert all((machine.kaiusap_home / name).read_text() == "today" for name in TOKENS)


def test_a_rollback_keeps_todays_inbox_tokens_and_leaves_no_copy(tmp_path, monkeypatch):
    machine = upgrade_machine(tmp_path)
    module = FormatTwo()
    import installer.checks
    import installer.plan
    monkeypatch.setattr(installer.checks, "storeformat", lambda: module)
    monkeypatch.setattr(installer.plan, "storeformat", lambda: module)
    assert go(machine)[0] == 0
    backup = machine.home / ".kaiusap.backup-261113161700"
    put_tokens(backup, "from an older backup")  # as a backup made before tokens were left out holds them
    put_tokens(machine.kaiusap_home, "today")
    machine.output.clear()
    code, text = go(machine, "--rollback")
    assert code == 0, text
    kept = machine.home / ".kaiusap.rolled-back-261113161700"
    assert all((machine.kaiusap_home / name).read_text() == "today" for name in TOKENS)
    assert not any((kept / name).exists() for name in TOKENS)


def test_an_uninstall_that_keeps_the_store_deletes_the_inbox_tokens(machine):
    assert go(machine)[0] == 0
    put_tokens(machine.kaiusap_home, "today")
    (machine.kaiusap_home / "sessions" / "claude" / "transcripts.json").write_text("{}")
    machine.output.clear()
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code == 0, text
    assert not any((machine.kaiusap_home / name).exists() for name in TOKENS)
    assert (machine.kaiusap_home / "sessions" / "claude" / "transcripts.json").exists()


# ----- an uninstall that meets a file another program holds open ------------------------------------------------------

def test_an_uninstall_whose_store_cant_be_moved_aside_deletes_nothing_and_keeps_the_record(machine, monkeypatch):
    from kaiusap import system
    assert go(machine)[0] == 0
    machine.output.clear()

    def refused(path, *args, **kwargs):
        raise system.InUse(path, 32)
    monkeypatch.setattr(system, "delete_tree", refused)
    code, text = go(machine, "--uninstall", answers=["y", "y"])
    assert code == 1
    assert ("Kept ~/.kaiusap/: another program holds a file in ~/.kaiusap open: close the program that holds it, then "
            "run ./install.sh --uninstall again") in text
    assert (machine.kaiusap_home / "install.json").exists()


def test_what_an_uninstall_leaves_of_the_store_is_named_and_the_next_uninstall_deletes_it(machine, monkeypatch):
    from kaiusap import system
    assert go(machine)[0] == 0
    machine.output.clear()
    left = machine.kaiusap_home.with_name(".removing-.kaiusap-a1b2c3")

    def partly(path, *args, **kwargs):  # moved aside, and a held file keeps the rest
        os.rename(path, left)
        return left
    real = system.delete_tree
    monkeypatch.setattr(system, "delete_tree", partly)
    code, text = go(machine, "--uninstall", answers=["y", "y"])
    assert code == 0
    assert ("Deleted ~/.kaiusap/, all but ~/.removing-.kaiusap-a1b2c3/: another program holds a file in "
            "~/.removing-.kaiusap-a1b2c3 open: close the program that holds it, then run ./install.sh --uninstall "
            "again") in text
    monkeypatch.setattr(system, "delete_tree", real)
    machine.output.clear()
    code, text = go(machine, "--uninstall")
    assert code == 0 and "Deleted ~/.removing-.kaiusap-a1b2c3/, what an earlier uninstall left of ~/.kaiusap/" in text
    assert not left.exists() and not machine.kaiusap_home.exists()


def test_inbox_tokens_a_session_still_holds_are_named_and_the_next_uninstall_deletes_them(machine, monkeypatch):
    from kaiusap import system
    assert go(machine)[0] == 0
    put_tokens(machine.kaiusap_home, "today")
    machine.output.clear()
    real = system.delete

    def held_token(path, *args, **kwargs):
        if Path(path).name == "inbox-tokens":
            raise system.InUse(path, 32)
        return real(path, *args, **kwargs)
    monkeypatch.setattr(system, "delete", held_token)
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code == 0
    assert ("Kept ~/.kaiusap/; its inbox tokens aren't deleted yet: another program holds "
            "~/.kaiusap/sessions/claude/inbox-tokens open: close the program that holds it, then run "
            "./install.sh --uninstall again") in text
    assert (machine.kaiusap_home / "install.json").exists() and (machine.kaiusap_home / TOKENS[0]).exists()
    monkeypatch.setattr(system, "delete", real)
    machine.output.clear()
    code, text = go(machine, "--uninstall", answers=["y", "n"])  # proceed; keep the store
    assert code == 0, text
    assert not any((machine.kaiusap_home / name).exists() for name in TOKENS)
    assert not (machine.kaiusap_home / "install.json").exists()
    assert list(machine.kaiusap_home.glob("install.uninstalled-*.json"))


def test_every_uninstall_first_deletes_what_an_earlier_one_left_of_the_store_then_goes_on(machine):
    """A reinstall since the earlier uninstall made a new store and record: the remainder still goes first."""
    assert go(machine)[0] == 0
    left = machine.kaiusap_home.with_name(".removing-.kaiusap-d4e5f6")
    (left / "messages").mkdir(parents=True)
    (left / "messages" / "old.json").write_text("{}")
    machine.output.clear()
    code, text = go(machine, "--uninstall", answers=["y", "n"])
    assert code == 0, text
    assert "Deleted ~/.removing-.kaiusap-d4e5f6/, what an earlier uninstall left of ~/.kaiusap/" in text
    assert not left.exists() and "Remove the Claude Code plugin and its marketplace" in text and "Uninstalled" in text
    assert text.index("what an earlier uninstall left") < text.index("Remove the Claude Code plugin")


def test_an_uninstall_with_an_unreadable_record_names_the_uninstall_to_run_again(machine):
    assert go(machine)[0] == 0
    (machine.kaiusap_home / "install.json").write_text("{not json")
    machine.output.clear()
    code, text = go(machine, "--uninstall")
    assert code == 1
    assert ("~/.kaiusap/install.json can't be read (JSONDecodeError). Move it aside, then run ./install.sh --uninstall "
            "again. Nothing was changed.") in text


REMIND = "Start Codex and choose Review hooks or Trust all"  # the closing's reminder, as kaiusap setup words its fix


# ----- the reminder to approve kaiusap's hooks in Codex, and the restart steps ------------------------------------

def test_the_approval_reminder_shows_when_setup_waits_or_the_run_changed_codexs_copy():
    from types import SimpleNamespace
    from installer.flow import approval_entry
    from kaiusap.adapters.codex import APPROVAL_FIX
    codex, none = SimpleNamespace(codex={"daemon": True}), SimpleNamespace(codex=None)
    waiting = [{"item": "Codex hook approval", "done": False}]
    done = [{"item": "Codex hook approval", "done": True}]
    assert approval_entry(codex, False, waiting) == [REMIND] == [APPROVAL_FIX[0].upper() + APPROVAL_FIX[1:]]
    assert approval_entry(codex, True, done) == [REMIND]  # Codex's copy changed: Codex asks again
    assert approval_entry(codex, True, None) == [REMIND]  # a rollback: no setup run
    assert approval_entry(codex, False, done) is None and approval_entry(codex, False, None) is None
    assert approval_entry(none, True, waiting) is None  # no Codex: nothing to approve


APPROVED = [{"item": "kaiusap on the PATH", "done": True}, {"item": "Claude plugin", "done": True},
            {"item": "Codex plugin", "done": True}, {"item": "Codex hook approval", "done": True}]


def test_a_marketplace_move_that_changes_codexs_copy_notes_it_and_reminds(machine, tmp_path):
    """Codex's marketplace named another folder, and Codex's copy of the plugin differed from this checkout's: the
    move carries the plan's note and the closing reminds, though setup finds an approval recorded."""
    other, changed = tmp_path / "other-clone", tmp_path / "changed-plugin"
    other.mkdir()
    shutil.copytree(machine.repo / "plugins" / "codex", changed)
    (changed / "added.txt").write_text("a file Codex hashes\n")
    machine.install_codex_plugin(source=changed, marketplace=other)
    machine.setup_items = APPROVED
    code, text = go(machine)
    assert code == 0, text
    assert "Point Codex's kaiusap marketplace at this checkout" in plan_lines(text)
    assert "→ Codex will ask you to approve kaiusap's hooks again" in text and REMIND in text


def test_a_marketplace_move_with_codexs_copy_unchanged_neither_notes_nor_reminds(machine, tmp_path):
    other = tmp_path / "other-clone"
    other.mkdir()
    machine.install_codex_plugin(marketplace=other)
    machine.setup_items = APPROVED
    code, text = go(machine)
    assert code == 0, text
    assert "Point Codex's kaiusap marketplace at this checkout" in plan_lines(text)
    assert "approve kaiusap's hooks again" not in text and REMIND not in text


def test_a_rollback_run_again_after_its_codex_refresh_still_reminds(tmp_path):
    """The rollback's refresh carries the plan's note on macOS and Linux too. The first run stops after it; the
    second has no refresh left to make, and its closing still reminds."""
    machine = upgrade_machine(tmp_path)
    assert go(machine)[0] == 0
    machine.output.clear()
    machine.fail[("codex", "app-server", "daemon", "restart")] = 1
    code, text = go(machine, "--rollback")
    assert code != 0 and "Refresh the Codex plugin to 0.2.0" in plan_lines(text)
    assert "→ Codex will ask you to approve kaiusap's hooks again" in text and REMIND not in text
    machine.fail.clear()
    machine.output.clear()
    code, text = go(machine, "--rollback")
    assert code == 0, text
    assert "Refresh the Codex plugin to 0.2.0" not in plan_lines(text) and REMIND in text


def tree(folder, entries):
    """`folder` holding `entries`: {relative path: text, or None for a folder}."""
    for name, text in entries.items():
        path = folder / name
        if text is None:
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    return folder


def copy_differs(tmp_path, source):
    from types import SimpleNamespace
    from installer import plan
    return plan.codex_cache_differs(SimpleNamespace(home=tmp_path / "home"), source)


CACHE = "home/.codex/plugins/cache/kaiusap/kaiusap"


def test_codexs_copy_counts_as_changed_when_a_file_cant_be_read(tmp_path, monkeypatch):
    source = tree(tmp_path / "source", {"hooks.json": "{}"})
    tree(tmp_path / CACHE / "0.1.0", {"hooks.json": "{}"})
    assert copy_differs(tmp_path, source) is False
    real = Path.read_bytes

    def unreadable(path):
        if "cache" in path.parts:
            raise PermissionError(13, "denied", str(path))
        return real(path)
    monkeypatch.setattr(Path, "read_bytes", unreadable)
    assert copy_differs(tmp_path, source) is True


def test_codexs_copy_counts_its_folders_as_codex_does(tmp_path):
    """Codex hashes every entry's name, an empty folder's too, and leaves out __pycache__, .venv, *.pyc and
    *.egg-info."""
    source = tree(tmp_path / "source", {"hooks.json": "{}", "skills": None})
    copy = tree(tmp_path / CACHE / "0.1.0", {"hooks.json": "{}", "skills": None})
    assert copy_differs(tmp_path, source) is False
    (copy / "empty").mkdir()
    assert copy_differs(tmp_path, source) is True
    (copy / "empty").rmdir()
    tree(copy, {"__pycache__/x.pyc": "", ".venv": None, "x.pyc": "", "kaiusap.egg-info/PKG-INFO": ""})
    assert copy_differs(tmp_path, source) is False


def test_codexs_copy_is_the_one_codex_loads(tmp_path):
    """Codex loads the copy named local when there is one, else the highest version; when that can't be told here,
    a copy that differs counts."""
    same, other = {"hooks.json": "{}"}, {"hooks.json": '{"changed": true}'}
    source = tree(tmp_path / "source", same)
    cache = tmp_path / CACHE
    tree(cache / "0.10.0", same)
    tree(cache / "0.9.0", other)
    assert copy_differs(tmp_path, source) is False  # 0.10.0 is the highest
    tree(cache / "0.11.0", other)
    assert copy_differs(tmp_path, source) is True
    tree(cache / "local", same)
    assert copy_differs(tmp_path, source) is False  # local is loaded first
    shutil.rmtree(cache)
    tree(cache / "1.0.0", same)
    tree(cache / "1.0.0-beta", other)
    assert copy_differs(tmp_path, source) is True  # not all major.minor.patch: any copy that differs counts


def test_the_verification_shows_a_skipped_part_as_the_check_did(machine):
    """OpenCode and tmux aren't found, so the check skips them; setup's items for them are done because they were
    skipped, and the verification shows them in the check's form, with setup's own detail."""
    from installer.checks import Line
    skipped = [{"item": "OpenCode", "done": True, "detail": "opencode isn't on the PATH; its items are skipped"},
               {"item": "tmux server", "done": True, "detail": "not in tmux"},
               {"item": "tmux pane titles", "done": True, "detail": "no default tmux server is running"}]
    machine.setup_items = APPROVED + skipped
    code, text = go(machine)
    assert code == 0, text
    checked, verified = text.split("Verifying: kaiusap setup")
    assert Line("skip", "OpenCode", "not found, skipped").render()[0] in checked.splitlines()
    assert Line("skip", "tmux", "not found, skipped").render()[0] in checked.splitlines()
    lines = verified.splitlines()
    assert [Line("skip", i["item"], i["detail"]).render()[0] in lines for i in skipped] == [True, True, True]
    assert "  ✓ Codex plugin" in lines
    assert not [line for line in lines if line.startswith(("  ✓ OpenCode", "  ✓ tmux"))]


def test_each_command_restarts_the_daemon_with_the_one_step():
    from installer import plan
    step = plan.codex_daemon_step()
    assert (step.id, step.title, step.done, step.runs, step.name) == (
        "codex-daemon", "Restart the Codex daemon", "Codex daemon restarted", "codex app-server daemon restart",
        "Codex daemon")
    assert step.effects == plan.DAEMON_EFFECTS and step.effects is not plan.DAEMON_EFFECTS
    assert plan.codex_daemon_step(plan.UNINSTALL_DAEMON_EFFECTS).effects == plan.UNINSTALL_DAEMON_EFFECTS
    service = plan.opencode_service_step(continuing_world()[0])
    assert (service.id, service.runs, service.effects) == ("opencode-service", "opencode2 service restart",
                                                          plan.SERVICE_EFFECTS)


# ----- what keeps running in a session left open, and how to bring sessions back -----------------------------------

CONTINUING = "Continuing without closing them:"
A_MINUTE = "a running turn has up to 60 seconds to finish first"


def continuing_world(windows=False, opencode=2):
    from types import SimpleNamespace
    command = {1: "opencode", 2: "opencode2"}[opencode]
    survey = SimpleNamespace(claude={"found": True}, codex={"daemon": True},
                             opencode={"provider": opencode, "command": command},
                             ctx=SimpleNamespace(windows=windows, home=Path("/home/u")))
    return survey, {"claude": 1, "codex": 2, "opencode": 1}


def test_each_open_kind_gets_the_line_for_the_command_that_runs():
    from installer.flow import continuing_lines
    from installer.plan import Plan, Step, codex_daemon_step
    survey, found = continuing_world()
    restart = Plan(steps=[codex_daemon_step()])
    old, new = {"version": "0.2.0", "commit": OLD_COMMIT}, {"version": "0.3.0", "commit": COMMIT}
    assert continuing_lines(survey, restart, found, "install") == [
        CONTINUING, "  • Claude Code: kaiusap loads once you restart it or run /reload-plugins",
        "  • Codex: reconnects by itself within a couple of minutes after the daemon restart, with kaiusap loaded; "
        + A_MINUTE,
        '  • OpenCode: the terminal shows "Reconnecting" and reattaches when the service restarts; kaiusap\'s terminal '
        "part loads once you restart the terminal"]
    assert continuing_lines(survey, restart, found, "upgrade", old, new) == [
        CONTINUING, "  • Claude Code: hooks run 0.3.0 at once; kaiusap's tools stay on 0.2.0 until you restart it",
        "  • Codex: reconnects by itself within a couple of minutes after the daemon restart, then runs 0.3.0; "
        + A_MINUTE,
        "  • OpenCode: the terminal reattaches when the service restarts, and the service runs 0.3.0; kaiusap's "
        "terminal part stays on 0.2.0 until you restart the terminal"]
    assert continuing_lines(survey, restart, found, "uninstall") == [
        CONTINUING, "  • Claude Code: kaiusap's tools keep running until you restart it or run /reload-plugins; its "
        "hooks say kaiusap isn't installed",
        "  • Codex: reconnects by itself within a couple of minutes after the daemon restart, without kaiusap; "
        + A_MINUTE,
        "  • OpenCode: the terminal reattaches when the service restarts, without kaiusap; kaiusap's terminal part "
        "keeps running until you restart the terminal"]
    # no daemon restart (a start isn't one), and OpenCode 1.x
    survey, found = continuing_world(opencode=1)
    start = Plan(steps=[Step("codex-daemon", "Start the Codex daemon", "Codex daemon started", None)])
    assert continuing_lines(survey, start, found, "install")[2:] == [
        "  • Codex: kaiusap loads once you restart it", "  • OpenCode: kaiusap loads once you quit and reopen it"]
    assert continuing_lines(survey, Plan(), found, "upgrade", old, new)[2:] == [
        "  • Codex: hooks run 0.3.0 at once; kaiusap's tools stay on 0.2.0 until you restart it",
        "  • OpenCode: hooks run 0.3.0 at once; kaiusap's tools and plugin stay on 0.2.0 until you quit and reopen it"]
    assert continuing_lines(survey, Plan(), found, "uninstall")[2:] == [
        "  • Codex: kaiusap's tools keep running until you restart it",
        "  • OpenCode: kaiusap's tools and plugin keep running until you quit and reopen it"]


def test_a_rollback_reads_as_an_upgrade_to_the_version_it_goes_back_to():
    from installer.flow import continuing_lines
    from installer.plan import Plan
    survey, found = continuing_world()
    now, back = {"version": "0.3.0", "commit": COMMIT}, {"version": "0.2.0", "commit": OLD_COMMIT}
    assert continuing_lines(survey, Plan(), found, "rollback", now, back) == continuing_lines(
        survey, Plan(), found, "upgrade", now, back)
    assert continuing_lines(survey, Plan(), found, "rollback", now, back)[1] == (
        "  • Claude Code: hooks run 0.2.0 at once; kaiusap's tools stay on 0.3.0 until you restart it")


def test_two_builds_of_one_version_are_named_with_their_commits():
    from installer.flow import continuing_lines
    from installer.plan import Plan
    survey, found = continuing_world()
    old, new = {"version": "0.2.0", "commit": OLD_COMMIT}, {"version": "0.2.0", "commit": COMMIT, "dirty": True}
    assert continuing_lines(survey, Plan(), found, "upgrade", old, new)[1] == (
        "  • Claude Code: hooks run 0.2.0 (e26fa5c+dirty) at once; kaiusap's tools stay on 0.2.0 (b7c27e1) until you "
        "restart it")


def test_nothing_is_said_of_sessions_left_open_when_none_is_and_never_of_opencode_on_windows():
    from installer.flow import continuing_lines
    from installer.plan import Plan
    survey, _ = continuing_world()
    assert continuing_lines(survey, Plan(), {}, "install") == []
    assert continuing_lines(survey, Plan(), {"claude": 0, "codex": 0, "opencode": 0}, "uninstall") == []
    survey, found = continuing_world(windows=True)
    lines = continuing_lines(survey, Plan(), found, "install")
    assert len(lines) == 3 and not any("OpenCode" in line for line in lines)


def test_the_closing_brings_sessions_back_with_each_commands_own_text():
    from installer.flow import reopen_entries
    from installer.plan import Plan, Step
    survey, found = continuing_world()
    old, new = {"version": "0.2.0", "commit": OLD_COMMIT}, {"version": "0.3.0", "commit": COMMIT}
    assert reopen_entries(survey, Plan(), found, None, "install") == [[
        "Bring open sessions back. kaiusap sessions prints the exact command for each.",
        "Claude Code: restart it, or run /reload-plugins in it",
        "Codex: open terminals reconnect by themselves; for any other thread,",
        "       cd <its folder> && codex resume <thread id>",
        "OpenCode: open terminals reconnect by themselves; to reopen one,",
        "          cd <its folder> && opencode2 --session <id>"]]
    assert reopen_entries(survey, Plan(), {"claude": 0, "codex": 0, "opencode": 0}, None, "install") == []
    reopen = "Reopen your sessions. kaiusap sessions prints the exact command for each."
    assert reopen_entries(survey, Plan(), found, {"codex": 2}, "upgrade", old, new) == [
        [reopen, "Still running 0.2.0: 2 Codex terminals; restart each to load 0.3.0."]]
    same = {"version": "0.2.0", "commit": COMMIT}
    assert reopen_entries(survey, Plan(), found, {"claude": 1}, "upgrade", old, same)[0][1] == (
        "Still running 0.2.0 (b7c27e1): 1 Claude Code session; restart each to load 0.2.0 (e26fa5c).")
    assert reopen_entries(survey, Plan(), found, {}, "upgrade", old, new) == [[reopen]]
    assert reopen_entries(survey, Plan(), found, None, "rollback") == [[reopen]]
    removed = Plan(steps=[Step("undo-claude", "", "", None), Step("undo-opencode-link", "", "", None)])
    assert reopen_entries(survey, removed, found, None, "uninstall") == [
        ["Restart open Claude Code sessions, or run /reload-plugins in each."],
        ["Restart OpenCode's service when it suits you (opencode2 service restart): it keeps kaiusap's plugin loaded "
         "until then."]]
    survey, found = continuing_world(opencode=1)
    assert reopen_entries(survey, removed, found, None, "uninstall")[1] == [
        "Quit and reopen open OpenCode sessions: each keeps kaiusap's plugin until it quits."]
    assert reopen_entries(survey, Plan(), found, None, "uninstall") == []


@no_bash
def test_an_opencode_command_whose_path_has_a_space_stays_one_word_in_each_line_that_names_it(tmp_path):
    """`--opencode-command` with a space in its path: the service step's command and the closing's lines name it so
    that bash keeps it whole."""
    from installer.flow import reopen_entries
    from installer.plan import Plan, Step, opencode_service_step
    survey, found = continuing_world()
    program = tmp_path / "my tools" / "opencode2"
    survey.opencode["command"], survey.ctx.home = str(program), tmp_path
    runs = opencode_service_step(survey).runs
    assert words(runs, tmp_path) == [str(program), "service", "restart"]
    pasted = runs.removesuffix(" service restart")
    removed = Plan(steps=[Step("undo-opencode-link", "", "", None)])
    assert f"({pasted} service restart)" in reopen_entries(survey, removed, found, None, "uninstall")[0][0]
    closing = reopen_entries(survey, Plan(), found, None, "install")[0]
    assert closing[-1] == f"          cd <its folder> && {pasted} --session <id>"
    survey, found = continuing_world(opencode=1)
    survey.opencode["command"], survey.ctx.home = str(program.with_name("opencode")), tmp_path
    line = reopen_entries(survey, Plan(), found, None, "install")[0][-1]
    assert words(line.split("&& ")[1].removesuffix(" -s <id>"), tmp_path) == [str(program.with_name("opencode"))]


def test_sessions_left_open_are_described_before_the_plan_and_brought_back_in_the_closing_only(tmp_path):
    machine = upgrade_machine(tmp_path)
    assert go(machine)[0] == 0
    machine.output.clear()
    machine.claude_sessions = [101]
    code, text = go(machine, "--rollback", answers=["y", "continue"])
    assert code == 0, text
    assert text.count(CONTINUING) == 1 and text.index(CONTINUING) < text.index("Proceed? [y/N]")
    assert "  • Claude Code: hooks run 0.2.0 at once; kaiusap's tools stay on 0.3.0 until you restart it" in text
    assert text.index("Rolled back to 0.2.0") < text.index(
        "Reopen your sessions. kaiusap sessions prints the exact command for each.")
    machine.output.clear()
    code, text = go(machine, "--uninstall", answers=["y", "continue", "n"])
    assert code == 0, text
    assert text.count(CONTINUING) == 1 and text.index(CONTINUING) < text.index("Proceed? [y/N]")
    assert ("  • Claude Code: kaiusap's tools keep running until you restart it or run /reload-plugins; its hooks say "
            "kaiusap isn't installed") in text
    assert "Restart open Claude Code sessions, or run /reload-plugins in each." in text


def test_an_upgrade_to_another_build_of_the_same_version_names_both_commits(tmp_path):
    machine = Machine(tmp_path, version="0.2.0")
    machine.commit = OLD_COMMIT
    machine.versions = {OLD_COMMIT: "0.2.0", COMMIT: "0.2.0"}
    assert go(machine)[0] == 0
    machine.output.clear()
    machine.commit = COMMIT
    machine.claude_sessions = [101]
    code, text = go(machine, "--plan")
    assert code == 0, text
    assert ("  • Claude Code: hooks run 0.2.0 (e26fa5c) at once; kaiusap's tools stay on 0.2.0 (b7c27e1) until you "
            "restart it") in text
