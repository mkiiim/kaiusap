"""One routine per job, over installer/ and src/: no two functions with the same body (locals renamed), no five or
more identical lines in two places, no text of 30 or more characters written twice, and no function that only
passes its own parameters on to another one. What the provider adapters share today is listed below, by function
or by text; nothing else may be. And one Windows check, system.WINDOWS, over tests/ and setup.py too."""
import ast
import collections
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADAPTERS = {f"src/kaiusap/adapters/{name}.py" for name in ("claude", "codex", "opencode", "opencode2", "terminal",
                                                           "__init__")}
TRIVIAL = {"else:", "try:", "finally:", "return", "return None", "return True", "return False", "pass", "continue",
           "break", "raise", '"""'}
BLOCK = 5  # identical lines in a row
TEXT = 30  # characters
BODY = 20  # syntax nodes in a function's body, at least, to be compared: `return x` has 3, a two-line parser 30

# What the provider adapters share today: a function body, by its places; a run of lines, by the functions it is in;
# a text, by itself. Every place of each is in an adapter. An entry that no longer occurs must go.
def adapters(*places):
    """Places in the provider adapters, as `file:function`."""
    return frozenset("src/kaiusap/adapters/" + place for place in places)


ALLOWED_BODIES = {
    adapters("claude.py:ClaudeAdapter.fresh_named", "opencode.py:OpenCodeAdapter.fresh_named"),
    adapters("claude.py:ClaudeAdapter.hook_output", "opencode.py:OpenCodeAdapter.hook_output"),
    adapters("claude.py:ClaudeAdapter.limit", "opencode.py:OpenCodeAdapter.limit",
             "opencode2.py:OpenCode2Adapter.limit"),
    adapters("claude.py:ClaudeAdapter.outcome", "opencode.py:OpenCodeAdapter.outcome",
             "opencode2.py:OpenCode2Adapter.outcome"),
    adapters("codex.py:CodexAdapter.refuse_before_acting", "opencode.py:OpenCodeAdapter.refuse_before_acting",
             "opencode2.py:OpenCode2Adapter.refuse_before_acting"),
    adapters("codex.py:CodexAdapter.thread_of", "opencode.py:root_of", "opencode2.py:root_of"),
    adapters("codex.py:CodexAdapter.unidentified", "opencode.py:OpenCodeAdapter.unidentified",
             "opencode2.py:OpenCode2Adapter.unidentified"),
    adapters("opencode.py:OpenCodeAdapter.clean_input", "opencode2.py:OpenCode2Adapter.clean_input"),
    adapters("opencode.py:OpenCodeAdapter.hook_record", "opencode2.py:OpenCode2Adapter.hook_record"),
    adapters("opencode.py:OpenCodeAdapter.liveness", "opencode2.py:OpenCode2Adapter.liveness"),
    adapters("opencode.py:OpenCodeAdapter.records", "opencode2.py:OpenCode2Adapter.records"),
    adapters("opencode.py:OpenCodeAdapter.running", "opencode2.py:OpenCode2Adapter.running"),
    adapters("opencode.py:OpenCodeAdapter.screen_timeout", "opencode2.py:OpenCode2Adapter.screen_timeout"),
    adapters("opencode.py:iso_ms", "opencode2.py:iso"),
}
ALLOWED_BLOCKS = {
    adapters("claude.py:ClaudeAdapter.deliver", "opencode.py:OpenCodeAdapter.deliver"),
    adapters("claude.py:ClaudeAdapter.limit", "opencode.py:OpenCodeAdapter.limit"),
    adapters("claude.py:ClaudeAdapter.limit", "opencode2.py:OpenCode2Adapter.limit"),
    adapters("claude.py:ClaudeAdapter.marker_fields", "opencode.py:OpenCodeAdapter.marker_fields"),
    adapters("claude.py:ClaudeAdapter.mirror_output", "opencode.py:OpenCodeAdapter.mirror_output"),
    adapters("claude.py:ClaudeAdapter.named", "opencode.py:OpenCodeAdapter.named"),
    adapters("claude.py:ClaudeAdapter.setup_plugin", "codex.py:CodexAdapter.setup_plugin"),
    adapters("codex.py:CodexAdapter.refuse_before_acting", "opencode.py:OpenCodeAdapter.refuse_before_acting"),
    adapters("codex.py:CodexAdapter.refuse_before_acting", "opencode2.py:OpenCode2Adapter.refuse_before_acting"),
    adapters("opencode.py:OpenCodeAdapter.deliver", "opencode2.py:OpenCode2Adapter.deliver"),
    adapters("opencode.py:OpenCodeAdapter.hook_record", "opencode2.py:OpenCode2Adapter.hook_record"),
    adapters("opencode.py:OpenCodeAdapter.limit", "opencode2.py:OpenCode2Adapter.limit"),
    adapters("opencode.py:OpenCodeAdapter.records", "opencode2.py:OpenCode2Adapter.records"),
    adapters("opencode.py:OpenCodeAdapter.refuse_before_acting",
             "opencode2.py:OpenCode2Adapter.refuse_before_acting"),
    adapters("opencode.py:OpenCodeAdapter.setup_mcp", "opencode2.py:OpenCode2Adapter.setup_mcp"),
    adapters("opencode.py:OpenCodeAdapter.setup_version", "opencode2.py:OpenCode2Adapter.setup_version"),
    adapters("opencode.py:OpenCodeAdapter.where", "opencode2.py:OpenCode2Adapter.where"),
    adapters("opencode2.py:OpenCode2Adapter.moved_into", "opencode2.py:OpenCode2Adapter.new_session"),
}
ALLOWED_TEXTS = {
    '#{pid} #{start_time} #{session_name}',
    '); it will be at the next kaiusap call that reaches the daemon.',
    ', which it replaced in this terminal.',
    (": this conversation replaced its session in this terminal, but kaiusap couldn't follow it in time. Ask "
     'the user.'),
    ': this conversation started as ',
    '; the handle followed this conversation from session ',
    "OpenCode 2's service didn't answer in time.",
    "OpenCode 2's service refused the connection.",
    "Pending Codex names couldn't be applied: ",
    "The Codex session wasn't renamed ",
    'This conversation has no handle; if it is a copy of another one, the original keeps its handle.',
    'This conversation is a copy of another one, which held no handle; you have no handle.',
    'a store failure interrupted the send after the attempt line was written and before the notice was sent',
    'a time limit was reached before the notice was sent',
    'attach it, or set wake_detached true',
    ("kaiusap couldn't check this call in time, so it is refused. You may retry it: a spawned agent may only "
     'look (whoami, who, inbox, read, help, pause), and those calls are allowed when they get through.'),
    'no confirmation after the notice was sent',
    'no time left to read processes',
    'non-default tmux server or failed display-message',
    'the session is in a detached tmux session and wake_detached is off',
    ("the socket connection was refused with a permission error, probably by the session's sandbox; use the "
     'kaiusap tools instead'),
}


def sources(*places):
    """(name, source) of each .py file in `places`, folders or files under the repo; installer/ and src/ by default."""
    for place in places or ("installer", "src"):
        paths = [ROOT / place] if (ROOT / place).is_file() else sorted((ROOT / place).rglob("*.py"))
        for path in paths:
            if "__pycache__" not in path.parts:
                yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")


def has_docstring(node):
    return (isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body
            and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str))


def functions(tree):
    """(qualified name, node) for every function and method, nested ones too."""
    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield prefix + child.name, child
                yield from walk(child, prefix + child.name + ".")
            elif isinstance(child, ast.ClassDef):
                yield from walk(child, prefix + child.name + ".")
            else:
                yield from walk(child, prefix)
    yield from walk(tree, "")


class Renamed(ast.NodeTransformer):
    """Every name and argument numbered in order of appearance, so that renamed locals compare equal."""
    def __init__(self):
        self.names = {}

    def visit_Name(self, node):
        return ast.Name(id=self.names.setdefault(node.id, f"n{len(self.names)}"), ctx=node.ctx)

    def visit_arg(self, node):
        return ast.arg(arg=self.names.setdefault(node.arg, f"n{len(self.names)}"))


def body_of(node):
    return node.body[1:] if has_docstring(node) else node.body


def shape(node):
    """The function's body with its names numbered, or None when it is too small to count (fewer than BODY nodes)."""
    body = body_of(node)
    if sum(1 for statement in body for _ in ast.walk(statement)) < BODY:
        return None
    copy = ast.Module(body=[ast.FunctionDef(name="f", args=node.args, body=body, decorator_list=[], returns=None,
                                            type_params=[], lineno=1)], type_ignores=[])
    source = ast.unparse(copy)
    return ast.dump(Renamed().visit(ast.parse(source)))


def protocol_methods():
    """The provider protocol's method names: generic code calls them on any adapter, so an adapter keeps each even
    when its own is one call."""
    tree = ast.parse((ROOT / "src/kaiusap/adapters/__init__.py").read_text(encoding="utf-8"))
    protocol = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Provider")
    return {n.name for n in protocol.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def passes_through(node):
    """Whether the function's body is one call that gets the function's own parameters unchanged and nothing it
    works out: neither its arguments nor the function it calls."""
    body = body_of(node)
    if len(body) != 1 or not isinstance(body[0], (ast.Return, ast.Expr)):
        return False
    call = body[0].value.value if isinstance(body[0].value, ast.Await) else body[0].value
    if not isinstance(call, ast.Call):
        return False
    callee = call.func
    while isinstance(callee, ast.Attribute):
        callee = callee.value
    if not isinstance(callee, ast.Name):
        return False
    a = node.args
    params = {p.arg for p in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg] if p} - {"self", "cls"}
    values = [v.value if isinstance(v, ast.Starred) else v for v in [*call.args, *(k.value for k in call.keywords)]]
    return all(isinstance(v, ast.Name) and v.id in params for v in values)


def scan():
    """(bodies, blocks, texts, pass-throughs) found: bodies {shape: [place]}, blocks {key: [place]}, texts {text:
    [place]}, pass-throughs [place]; a place is `file:function` (`file:line` for a text)."""
    bodies, windows, texts, through = collections.defaultdict(list), collections.defaultdict(list), \
        collections.defaultdict(list), []
    protocol = protocol_methods()
    for name, source in sources():
        tree = ast.parse(source)
        docstrings = {id(n.body[0].value) for n in ast.walk(tree) if has_docstring(n)}
        owner = {}
        for qualified, node in functions(tree):
            key = shape(node)
            if key:
                bodies[key].append(f"{name}:{qualified}")
            for line in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                owner[line] = qualified  # the innermost function, as nested ones come later
            method = "." in qualified and name.startswith("src/kaiusap/adapters/") and node.name in protocol
            if passes_through(node) and not method:
                through.append(f"{name}:{qualified}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                if len(node.value) >= TEXT:
                    texts[node.value].append(f"{name}:{node.lineno}")
        lines = [line.strip() for line in source.splitlines()]
        counts = [len(line) >= 8 and line not in TRIVIAL and not line.startswith(("#", "import ", "from "))
                  for line in lines]
        for i in range(len(lines) - BLOCK + 1):
            if all(counts[i:i + BLOCK]):
                windows[tuple(lines[i:i + BLOCK])].append((name, i + 1, owner.get(i + 1, "<module>")))
    blocks = collections.defaultdict(set)
    for places in windows.values():
        for x, (fa, la, oa) in enumerate(places):
            for fb, lb, ob in places[x + 1:]:
                if fa != fb or abs(la - lb) >= BLOCK:
                    blocks[frozenset({f"{fa}:{oa}", f"{fb}:{ob}"})].add(f"{fa}:{la} {fb}:{lb}")
    return ({k: v for k, v in bodies.items() if len(v) > 1}, dict(blocks),
            {k: v for k, v in texts.items() if len(v) > 1}, through)


def outside(places):
    return sorted(p for p in places if p.rsplit(":", 1)[0] not in ADAPTERS)


def test_no_two_functions_have_the_same_body():
    bodies, _, _, _ = scan()
    found = {frozenset(places) for places in bodies.values()}
    assert [sorted(f) for f in found if outside(f) or f not in ALLOWED_BODIES] == []
    assert [sorted(f) for f in ALLOWED_BODIES - found] == []  # copies that are gone: drop their entries


def test_no_run_of_lines_is_written_twice():
    _, blocks, _, _ = scan()
    assert [(sorted(k), sorted(v)[:1]) for k, v in blocks.items() if outside(k) or k not in ALLOWED_BLOCKS] == []
    assert [sorted(k) for k in ALLOWED_BLOCKS - set(blocks)] == []


def test_no_long_text_is_written_twice():
    _, _, texts, _ = scan()
    assert [(t, v) for t, v in texts.items() if outside(v) or t not in ALLOWED_TEXTS] == []
    assert sorted(ALLOWED_TEXTS - set(texts)) == []


def test_no_function_only_passes_its_parameters_on():
    _, _, _, through = scan()
    assert through == []


def test_each_check_finds_what_it_is_for(tmp_path, monkeypatch):
    """A copied function (two lines are enough; one too small to matter isn't counted), a copied run of lines, a
    copied text and a pass-through, in a tree of their own."""
    import sys
    (tmp_path / "installer").mkdir()
    (tmp_path / "src/kaiusap/adapters").mkdir(parents=True)
    (tmp_path / "src/kaiusap/adapters/__init__.py").write_text("class Provider:\n    def begin(self): ...\n")
    body = ('    found = PATTERN.search(text or "")\n'
            "    return tuple(int(part) for part in found.groups()) if found else None\n")
    (tmp_path / "installer/a.py").write_text(
        f"def first(text):\n{body}\n\ndef second(words):\n{body.replace('text', 'words')}\n\n"
        "def one(x):\n    return x + 1\n\n\ndef two(y):\n    return y + 1\n\n\n"
        "WORDS = 'a text long enough to count as written once only'\n\n"
        "def plain(x, y):\n    return first(x)\n")
    (tmp_path / "installer/b.py").write_text(
        "WORDS = 'a text long enough to count as written once only'\n\n"
        "def lines():\n    alpha = compute(1)\n    beta = compute(2)\n    gamma = compute(3)\n    delta = compute(4)\n"
        "    omega = compute(5)\n\n\ndef again():\n    alpha = compute(1)\n    beta = compute(2)\n"
        "    gamma = compute(3)\n    delta = compute(4)\n    omega = compute(5)\n")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    bodies, blocks, texts, through = scan()
    assert sorted(sorted(v) for v in bodies.values()) == [["installer/a.py:first", "installer/a.py:second"],
                                                          ["installer/b.py:again", "installer/b.py:lines"]]
    assert set(blocks) == {frozenset({"installer/b.py:lines", "installer/b.py:again"})}
    assert list(texts) == ["a text long enough to count as written once only"]
    assert through == ["installer/a.py:plain"]


# The one Windows check is system.WINDOWS. A direct one is allowed only where kaiusap.system can't be imported:
WINDOWS_CHECKS_ALLOWED = {
    "src/kaiusap/system.py": "it defines system.WINDOWS",
    "setup.py": "the build script runs before kaiusap is installed, with only setuptools to import",
}


def windows_checks(tree):
    """The lines of `tree`'s direct Windows checks: os.name or sys.platform compared with "nt" or "win32", or tested
    `in` a collection holding either; sys.platform.startswith("win..."); platform.system() compared with "Windows"."""
    def named(node, *names):
        return (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and f"{node.value.id}.{node.attr}" in names)

    def strings(node):
        items = node.elts if isinstance(node, (ast.Tuple, ast.List, ast.Set)) else [node]
        return {item.value for item in items if isinstance(item, ast.Constant) and isinstance(item.value, str)}

    def windows(node):
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            texts = set().union(*map(strings, operands))
            system_named = any(named(o, "os.name", "sys.platform") for o in operands)
            platform_called = any(isinstance(o, ast.Call) and named(o.func, "platform.system") for o in operands)
            return system_named and bool(texts & {"nt", "win32"}) or platform_called and "Windows" in texts
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "startswith":
            prefixes = {text for argument in node.args for text in strings(argument)}
            return named(node.func.value, "sys.platform") and any(p.startswith("win") for p in prefixes)
        return False
    return sorted(node.lineno for node in ast.walk(tree) if windows(node))


def test_every_windows_check_is_system_windows():
    found = {name: windows_checks(ast.parse(source))
             for name, source in sources("installer", "src", "tests", "setup.py")}
    assert [f"{name}:{line}" for name, lines in found.items() if name not in WINDOWS_CHECKS_ALLOWED
            for line in lines] == []
    assert [name for name in WINDOWS_CHECKS_ALLOWED if not found.get(name)] == []  # a check that's gone: drop it


def test_the_windows_check_finds_every_form():
    source = ('a = os.name == "nt"\nb = sys.platform != \'win32\'\nc = sys.platform.startswith("win")\n'
              'd = os.name in ("posix", "nt")\ne = platform.system() == "Windows"\nf = "win32" == sys.platform\n'
              'g = os.name == "posix"\nh = sys.platform == "darwin"\ni = sys.platform.startswith("linux")\n')
    assert windows_checks(ast.parse(source)) == [1, 2, 3, 4, 5, 6]
