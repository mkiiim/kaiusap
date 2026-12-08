"""Every text file kaiusap and its installer open names its encoding.

Python's default is the locale's code page on Windows, not UTF-8, so a text open without an encoding reads
and writes the store's UTF-8 wrongly there. A binary open (a mode with "b") needs none; a store file opened
through `system.stream` or `system.read_text` is UTF-8 already.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = sorted([*(ROOT / "src" / "kaiusap").rglob("*.py"), *(ROOT / "installer").rglob("*.py")])


def argument(call, index, name):
    """The call's argument by keyword, or at its position; None when not given."""
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return call.args[index] if len(call.args) > index else None


def mode_and_encoding(call):
    """`(mode, encoding)` nodes for an open-like call, or None when the call opens no file in text."""
    func = call.func
    if isinstance(func, ast.Name) and func.id == "open" or (
            isinstance(func, ast.Attribute) and func.attr == "open"
            and isinstance(func.value, ast.Name) and func.value.id == "io"):
        return argument(call, 1, "mode"), argument(call, 3, "encoding")
    if not isinstance(func, ast.Attribute):
        return None
    if func.attr == "fdopen":
        return argument(call, 1, "mode"), argument(call, 3, "encoding")
    if func.attr in {"read_text", "write_text"}:
        # Path.read_text(encoding) and Path.write_text(data, encoding); a positional argument elsewhere
        # (importlib's Distribution.read_text(filename)) is not a file open.
        index = 0 if func.attr == "read_text" else 1
        if func.attr == "read_text" and call.args:
            return None
        return ast.Constant("r"), argument(call, index, "encoding")
    if func.attr == "open" and not isinstance(func.value, ast.Name) or (
            func.attr == "open" and func.value.id not in {"os", "system", "self"}):
        # Path.open(mode, buffering, encoding): only with no arguments or a literal mode.
        if call.args and not isinstance(call.args[0], ast.Constant):
            return None
        return argument(call, 0, "mode"), argument(call, 2, "encoding")
    return None


def text_opens_without_encoding(source):
    found = []
    tree = ast.parse(source.read_text(encoding="utf-8"), str(source))
    # A module with its own `open` (system.open, os.open's counterpart) calls that one by the bare name.
    own_open = any(isinstance(node, ast.FunctionDef) and node.name == "open" for node in tree.body)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if own_open and isinstance(node.func, ast.Name) and node.func.id == "open":
            continue
        opened = mode_and_encoding(node)
        if opened is None:
            continue
        mode, encoding = opened
        binary = isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "b" in mode.value
        if not binary and encoding is None:
            found.append(f"{source.relative_to(ROOT).as_posix()}:{node.lineno}")
    return found


def test_every_text_open_names_its_encoding():
    found = [place for source in SOURCES for place in text_opens_without_encoding(source)]
    assert not found, "text opens without an encoding: " + ", ".join(found)


def test_the_check_sees_a_text_open(tmp_path):
    sample = tmp_path / "sample.py"
    sample.write_text("open(p)\nopen(p, 'w')\nPath(p).read_text()\np.open()\np.write_text(s)\nos.fdopen(fd, 'w')\n"
                      "open(p, 'rb')\nopen(p, encoding='utf-8')\np.read_text(encoding='utf-8')\n"
                      "p.open('rb')\nos.fdopen(fd, 'wb')\ndist.read_text('x.json')\n", encoding="utf-8")
    global ROOT
    saved, ROOT = ROOT, tmp_path
    try:
        assert text_opens_without_encoding(sample) == [f"sample.py:{n}" for n in range(1, 7)]
    finally:
        ROOT = saved
