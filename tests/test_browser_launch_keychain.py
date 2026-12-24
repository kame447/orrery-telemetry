"""Every browser a test starts is keychain-free and uses a temporary profile.

Static: nothing here launches a browser. Without --use-mock-keychain and
--password-store=basic, Chrome asks macOS for the "Chrome Safe Storage" keychain
password and the dialog blocks the operator (kame447/orrery#69).

tests/browser_startup.py::throwaway_chrome_argv builds every browser argv the
tests start. It carries KEYCHAIN_FREE_FLAGS and refuses a profile outside a
temporary directory.
"""
import ast
from pathlib import Path
import re
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
from browser_startup import KEYCHAIN_FREE_FLAGS, throwaway_chrome_argv  # noqa: E402

# The helper itself and the shell-launcher test (it runs scripts/test-browser.sh
# against a fake browser) spell flags out on purpose. The last two only name a
# browser path: a fake process and a saved setting.
EXEMPT = {
    "tests/browser_startup.py",
    "tests/test_browser_launch_keychain.py",
    "tests/test_chromium_startup.py",
    "tests/test_setting_precedence.py",
    "tests/test_test_browser_script.py",
}
LAUNCH_FLAGS = ("--headless", "--remote-debugging", "--dump-dom", "--user-data-dir")
STATIC_NAMES = {"CHROME", "CHROMIUM", "chrome", "chromium"}
BROWSER_WORD = re.compile(r"(?i)chrom|brave")
BROWSER_PATH = re.compile(r"(?i)(.*/)?(google-chrome(-stable)?|chrome|chromium(-browser)?|brave.*|google chrome.*)")
EXECUTABLE_VALUE = re.compile(r"ORRERY_CHROME|find_chrome|which\(.*(?i:chrom|brave)|Path\(.*(?i:chrom|brave)")
SPAWN = {"run", "Popen", "call", "check_call", "check_output", "system", "create_subprocess_exec",
         "create_subprocess_shell", "execv", "execvp", "spawn"}


def _str(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
    return None


def _protected(strings):
    return all(any(s == flag for s in strings) for flag in KEYCHAIN_FREE_FLAGS) and any(
        s.startswith("--user-data-dir=") for s in strings)


def _source_segment(lines, node):
    """Slice preindexed UTF-8 lines using the AST's byte offsets."""
    try:
        if node.end_lineno is None or node.end_col_offset is None:
            return None
        start, end = node.lineno - 1, node.end_lineno - 1
        left, right = node.col_offset, node.end_col_offset
    except AttributeError:
        return None
    if start == end:
        return lines[start][left:right].decode("utf-8")
    return b"".join([lines[start][left:], *lines[start + 1:end], lines[end][:right]]).decode("utf-8")


def find_unprotected(source, label="sample"):
    """Browser launches that bypass throwaway_chrome_argv and
    do not spell out both flags."""
    tree = ast.parse(source)
    # Byte lines preserve AST columns and CR/LF boundaries without treating
    # form feeds or Unicode separators inside strings as extra source lines.
    source_lines = source.encode("utf-8").splitlines(keepends=True)
    names = set(STATIC_NAMES)
    for node in ast.walk(tree):  # executables kept in variables
        if isinstance(node, ast.Assign):
            text = _source_segment(source_lines, node.value) or ""
            if EXECUTABLE_VALUE.search(text):
                names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    # Browser discovery functions list candidate executables, they start none.
    discovery = [(n.lineno, n.end_lineno) for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and n.name.lstrip("_").startswith(("find_", "which_"))]
    found = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if any(start <= line <= end for start, end in discovery):
            continue
        if isinstance(node, (ast.List, ast.Tuple)):
            if isinstance(getattr(node, "ctx", None), ast.Store):
                continue  # `chrome, home = find()` assigns, it is not an argv
            strings = [_str(e) or "" for e in node.elts]
            first = node.elts[0] if node.elts else None
            exe = (isinstance(first, ast.Name) and first.id in names and len(node.elts) > 1) or (
                _str(first) is not None and BROWSER_PATH.fullmatch(_str(first)) is not None
                and (_str(first).startswith("/") or any(x.startswith(("-", "http", "file:")) for x in strings[1:])))
            launches = any(s.startswith(LAUNCH_FLAGS) for s in strings)
            if (exe or launches) and not _protected(strings):
                found.append(f"{label}:{line} argv")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in ("append", "extend", "insert") and any(
                    (_str(a) or "").startswith(LAUNCH_FLAGS) for a in node.args):
                found.append(f"{label}:{line} argv built with .{attr}")
            if attr in ("launch", "launch_persistent_context") and "chromium" in (
                    _source_segment(source_lines, node.func) or ""):
                args = next((k.value for k in node.keywords if k.arg == "args"), None)
                strings = [_str(e) or "" for e in getattr(args, "elts", [])]
                if not all(f in strings for f in KEYCHAIN_FREE_FLAGS):
                    found.append(f"{label}:{line} playwright launch without both flags")
    for node in ast.walk(tree):  # a command in one string (shell / shlex)
        text = _str(node)
        if text and len(text) > 12 and any(flag in text for flag in LAUNCH_FLAGS) and " " in text and not any(
                text.startswith(flag) for flag in LAUNCH_FLAGS) and BROWSER_WORD.search(text):
            if not all(f in text for f in KEYCHAIN_FREE_FLAGS):
                found.append(f"{label}:{node.lineno} shell string")
    return sorted(set(found))


def repo_sources():
    for path in sorted([*(ROOT / "tests").glob("*.py"), *(ROOT / "scripts").glob("*.py")]):
        if path.relative_to(ROOT).as_posix() not in EXEMPT:
            yield path


def test_no_browser_is_started_without_the_helpers_or_both_flags():
    offenders = []
    for path in repo_sources():
        offenders += find_unprotected(path.read_text(encoding="utf-8"), path.relative_to(ROOT).as_posix())
    assert offenders == [], "use throwaway_chrome_argv: " + ", ".join(offenders)


BAD = {
    "list": "subprocess.run([CHROMIUM, '--headless=new', 'about:blank'])",
    "named-executable": "subprocess.Popen([executable, f'--user-data-dir={profile}'])",
    "tuple": "subprocess.run((CHROME, '--dump-dom', url))",
    "starred": "subprocess.run([*base, '--remote-debugging-port=0'])",
    "variable-executable": "browser = find_chrome()\nsubprocess.run([browser, 'about:blank'])",
    "env-executable": "b = os.environ.get('ORRERY_CHROME')\nsubprocess.run([b, url])",
    "path-literal": "subprocess.run(['/Applications/Brave Browser.app/Contents/MacOS/Brave Browser', url])",
    "dict-command": "commands = {42: ['chrome', '--headless=new']}\nsubprocess.Popen(commands[42])",
    "namespace-command": "state = SimpleNamespace(argv={42: ['chrome', '--headless=new']})\nsubprocess.Popen(state.argv[42])",
    "append": "cmd = []\ncmd.append('--headless=new')",
    "extend": "cmd.extend(['--remote-debugging-port=0'])",
    "shell-string": "subprocess.run('chrome --headless=new --dump-dom http://x', shell=True)",
    "shlex": "subprocess.run(shlex.split(f'chromium --headless=new --user-data-dir={p} {u}'))",
    "playwright": "p.chromium.launch(headless=True)",
    "playwright-one-flag": "p.chromium.launch(args=['--use-mock-keychain'])",
    "playwright-persistent": "p.chromium.launch_persistent_context(d)",
}
GOOD = {
    "throwaway": "subprocess.run(throwaway_chrome_argv(CHROME, profile, '--dump-dom', url))",
    "hand-protected": ("subprocess.run([CHROME, '--use-mock-keychain', '--password-store=basic', "
                       "f'--user-data-dir={p}', '--headless=new'])"),
    "playwright-protected": "p.chromium.launch(args=['--use-mock-keychain', '--password-store=basic'])",
    "webkit": "p.webkit.launch()",
    "cdp-attach": "p.chromium.connect_over_cdp(url)",
}


@pytest.mark.parametrize("form", sorted(BAD))
def test_the_scan_catches_each_way_of_starting_a_browser(form):
    assert find_unprotected("import subprocess\n" + BAD[form]), form


@pytest.mark.parametrize("form", sorted(GOOD))
def test_the_scan_accepts_the_helpers_and_fully_protected_launches(form):
    assert find_unprotected("import subprocess\n" + GOOD[form]) == [], form


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize(("source", "expected"), [
    ("caption = '日本語\u2028\f'; browser = (\n    find_chrome()\n)\n"
     "subprocess.run([browser, 'about:blank'])\n", ["sample:4 argv"]),
    ("caption = '日本語\u2028\f'; p.chromium.launch(headless=True)\n",
     ["sample:1 playwright launch without both flags"]),
])
def test_scan_preserves_multibyte_and_multiline_source_positions(newline, source, expected):
    assert find_unprotected(source.replace("\n", newline)) == expected


def test_the_helper_adds_the_keychain_free_flags_and_the_profile(tmp_path, monkeypatch):
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.delenv("RUNNER_TEMP", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    assert list(KEYCHAIN_FREE_FLAGS) == ["--use-mock-keychain", "--password-store=basic"]
    command = throwaway_chrome_argv("fixture-chrome", tmp_path / "p", "--dump-dom", "about:blank")
    assert all(flag in command for flag in KEYCHAIN_FREE_FLAGS)
    assert f"--user-data-dir={tmp_path / 'p'}" in command
    assert command[0] == "fixture-chrome" and command[-2:] == ["--dump-dom", "about:blank"]


@pytest.mark.parametrize("profile", [
    "relative/profile", "/", str(Path.home()), str(Path.home() / "Library/Application Support/Google/Chrome"),
    str(Path.home().parent), "/Users/example/.config/BraveSoftware/Brave-Browser",
])
def test_throwaway_profile_must_be_a_temporary_directory(profile):
    with pytest.raises(ValueError):
        throwaway_chrome_argv("fixture-chrome", profile)


def test_throwaway_helper_owns_the_profile_and_keychain_flags(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    for flag in ("--user-data-dir=/tmp/other", "--password-store=gnome", "--use-mock-keychain"):
        with pytest.raises(ValueError):
            throwaway_chrome_argv("fixture-chrome", tmp_path, flag)


def test_the_shell_launcher_spells_out_both_keychain_free_flags():
    script = (ROOT / "scripts/test-browser.sh").read_text(encoding="utf-8")
    for flag in KEYCHAIN_FREE_FLAGS:
        assert flag in script
