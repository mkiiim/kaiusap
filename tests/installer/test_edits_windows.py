"""installer/edits.py on Windows: an edit to a settings file another program holds open. JSON only, so it needs no
tomlkit (test_edits.py, which covers TOML too, is skipped without it)."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the repo root: installer/ isn't installed

from installer.edits import JsonKey, apply  # noqa: E402
from kaiusap import system  # noqa: E402

pytestmark = pytest.mark.skipif(not system.WINDOWS, reason="only Windows refuses a replace while a file is held open")
ENTRY = {"type": "local", "command": ["kaiusap", "mcp", "opencode2"], "codemode": False}


def test_an_edit_refused_by_a_held_file_raises_in_use_and_leaves_it_as_it_was(tmp_path):
    f = tmp_path / "opencode.json"
    f.write_text('{"mcp": {}}\n')
    spec = JsonKey(str(f), ("mcp", "servers", "kaiusap"), ENTRY)
    with open(f, "rb"):  # an editor's open: no delete sharing
        with pytest.raises(system.InUse) as refused:
            apply(spec, "261113164000")
    assert refused.value.path == str(f) and f.read_text() == '{"mcp": {}}\n'
    assert not list(tmp_path.glob(".tmp-*"))
    apply(spec, "261113164000")
    assert '"kaiusap"' in f.read_text()
