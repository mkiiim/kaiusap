"""What setup prints about installing kaiusap, by system, and what it says when a program's version text isn't
UTF-8."""
import os
import subprocess

import pytest

from kaiusap import mcp, system
from kaiusap.adapters import claude, opencode_choice
from kaiusap.setup import Setup
from kaiusap.store import Store
from fake_program import fake_program  # noqa: E402

ON_WINDOWS = system.WINDOWS  # the system the tests run on, read before any test sets system.WINDOWS


def setup_on(tmp_path, monkeypatch, windows, environ=None, run=None):
    monkeypatch.setattr(system, "WINDOWS", windows)
    return Setup(Store(tmp_path / "store"), environ or {"PATH": ""}, run=run, home=tmp_path / "home", repo="/repo/kaiusap")


def program(path, data=b""):
    """A file found by its name and place, never run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o755)
    return str(path)


def test_windows_finds_only_the_launcher_the_plugins_name(tmp_path, monkeypatch):
    elsewhere = program(tmp_path / "bin" / "kaiusap.exe")
    named = program(tmp_path / "bin" / "named.exe")
    environ = {"PATH": str(tmp_path / "bin"), "KAIUSAP_BIN": named}
    setup = setup_on(tmp_path, monkeypatch, True, environ)
    program(tmp_path / "home" / ".local" / "bin" / "kaiusap")  # the name macOS and Linux use
    item = setup.path()
    assert (item["done"], item["detail"], item["command"]) == (False, "not found", "./install.sh")
    assert elsewhere and named
    launcher = program(tmp_path / "home" / ".local" / "bin" / "kaiusap.exe", b"MZ")
    item = setup.path()
    assert (item["done"], item["detail"], item["command"]) == (True, launcher, None)


def test_macos_and_linux_keep_their_rule_and_text(tmp_path, monkeypatch):
    setup = setup_on(tmp_path, monkeypatch, False, {"PATH": ""})
    program(tmp_path / "home" / ".local" / "bin" / "kaiusap.exe")  # Windows's name means nothing here
    item = setup.path()
    assert (item["done"], item["detail"], item["command"]) == (False, "not found", "uv tool install /repo/kaiusap")
    local = program(tmp_path / "home" / ".local" / "bin" / "kaiusap")
    if os.access(local, os.X_OK):
        assert setup.path()["detail"] == local


@pytest.mark.parametrize("windows", [True, False])
def test_the_marketplace_lines_name_the_plugins_folder_on_windows_and_the_checkout_elsewhere(tmp_path, monkeypatch, windows):
    setup = setup_on(tmp_path, monkeypatch, windows)
    folder = str(tmp_path / "home" / ".local" / "share" / "kaiusap" / "plugins") if windows else "/repo/kaiusap"
    if windows:  # on a real Windows quoted for its backslashes, elsewhere under the home folder as ~/...
        folder = f"'{folder}'" if ON_WINDOWS else "~/.local/share/kaiusap/plugins"
    claude.ClaudeAdapter.setup_plugin(setup)
    assert setup.command(claude.INSTALL_MARKETPLACE) == f"claude plugin marketplace add {folder}"
    from kaiusap.adapters import codex
    assert setup.command(codex.INSTALL_MARKETPLACE) == f"codex plugin marketplace add {folder}"
    assert claude.ClaudeAdapter.setup_plugin(setup)["command"].splitlines()[0] == f"claude plugin marketplace add {folder}"


@pytest.mark.parametrize("windows,text", [(True, "./install.sh"), (False, "uv tool install")])
def test_the_mcp_servers_reinstall_text(monkeypatch, capsys, windows, text):
    monkeypatch.setattr(system, "WINDOWS", windows)

    def serve(provider):
        raise ImportError("no mcp")
    monkeypatch.setattr(mcp, "serve", serve)
    assert mcp.main(["claude"]) == 1
    assert capsys.readouterr().err == f"kaiusap: the MCP SDK isn't installed (no mcp). Reinstall kaiusap with {text}.\n"


def raising(error):
    def run(argv, limit, environ=None):
        raise error
    return run


ERRORS = [UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"), FileNotFoundError("gone"),
          PermissionError("denied"), ValueError("other")]


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
def test_claude_says_what_happened_to_its_version(tmp_path, monkeypatch, error):
    program(tmp_path / "bin" / ("claude.exe" if system.WINDOWS else "claude"))
    setup = setup_on(tmp_path, monkeypatch, system.WINDOWS, {"PATH": str(tmp_path / "bin")}, raising(error))
    item = claude.ClaudeAdapter.setup_version(setup)
    if isinstance(error, UnicodeDecodeError):
        assert (item["detail"], item["command"]) == ("claude --version printed text that isn't UTF-8", "claude update")
    else:
        assert item["detail"] == "claude isn't on the PATH" and item["command"].startswith("Install Claude Code 2.1.224")


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
def test_opencode_says_what_happened_to_its_version(tmp_path, monkeypatch, error):
    program(tmp_path / "bin" / ("opencode.exe" if system.WINDOWS else "opencode"))
    setup = setup_on(tmp_path, monkeypatch, system.WINDOWS, {"PATH": str(tmp_path / "bin")}, raising(error))
    found = opencode_choice.probe(setup)
    if isinstance(error, UnicodeDecodeError):
        assert found == {"version": None, "detail": "opencode --version printed text that isn't UTF-8",
                         "command": "opencode upgrade"}
    else:
        assert found == {"version": None, "detail": "opencode isn't on the PATH", "command": None}


def test_a_real_program_whose_version_text_isnt_utf8(tmp_path, monkeypatch):
    """Through the real runner, which reads a program's output as UTF-8 on Windows and in the locale elsewhere."""
    import sys
    if not system.WINDOWS and sys.getfilesystemencoding().lower() not in {"utf-8", "utf8"}:
        pytest.skip("the locale isn't UTF-8")
    folder = tmp_path / "bin"
    folder.mkdir()
    fake_program(folder, "claude", "sys.stdout.buffer.write(b'2.1.300 Zo\\xeb\\n')")
    monkeypatch.setattr(system, "WINDOWS", system.WINDOWS)
    environ = {**os.environ, "PATH": str(folder) + os.pathsep + os.environ.get("PATH", "")}
    setup = Setup(Store(tmp_path / "store"), environ, home=tmp_path / "home", repo="/repo")
    assert claude.ClaudeAdapter.setup_version(setup)["detail"] == "claude --version printed text that isn't UTF-8"
