"""An agent opened again is told how much Mail came while it was closed, on every CLI and without starting a turn.

Counted: unread Mail that the watcher found no terminal for, since the agent was last open. Each CLI case goes
from the cockpit's resume to what the CLI's own hook gives the model. The Mail and the CLIs are stand-ins.
"""
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

import pytest

from claude_resume_harness import mail  # noqa: F401
from dashboard import agy_history, server
from hooks import child_resume
import test_claude_resume_mail as claude
from test_claude_resume_mail import resume  # noqa: F401
import test_claude_terminal_resume_mail as claude_hook
import test_codex_resume_flags as codex
from test_codex_resume_flags import policy_env  # noqa: F401
import test_codex_session_binding as codex_hook
import test_gemini_interactive as antigravity
from test_gemini_interactive import managed  # noqa: F401
import test_native_child_resume as native

ROOT = Path(__file__).resolve().parents[1]
COUNTED = "{} Mail message(s) arrived while you were closed. Read them with the ORRERY Mail fetch_inbox tool."
LINE = COUNTED.format(2)
NO_TERMINAL = ("watcher", "session_not_found")  # What the watcher records when it has nowhere to type the notice.
MAILS = [("00:59:00", NO_TERMINAL, False), ("01:00:03", NO_TERMINAL, False), ("01:00:05", NO_TERMINAL, False)]
HERMES = """
import json, runpy, sys
from types import SimpleNamespace
hooks = {}
runpy.run_path(sys.argv[1])['register'](SimpleNamespace(register_hook=hooks.__setitem__))
turn = hooks.get('pre_llm_call', lambda **_: None)
print(json.dumps([json.dumps(turn(session_id='fixture', is_first_turn=first)) for first in json.loads(sys.argv[2])]))
"""
DSH = """
const {apply} = await import(process.argv[1]);
const created = [], turns = [];
apply({on: (name, fn) => name === 'agent/created' && created.push(fn)}, {hooks_dir: '/fixture', cwd: '/fixture', env: {}});
for (const [header, source] of [[{parentSession: 'fixture'}, 'resume'], [{}, 'startup'], [{}, 'resume'], [{}, 'resume']]) {
  const queued = [];
  const inject = ({id, role, content}) => queued.push(id && role === 'user' ? content[0].text : 'invalid');
  for (const fn of created) await fn({agent: {session: {id: 'fixture', header}, inject}, source});
  turns.push(JSON.stringify(queued));
}
console.log(JSON.stringify(turns.slice(2).concat(turns.slice(0, 2))));
"""


def at(clock):
    return int(datetime.fromisoformat(f"2026-12-24 {clock}+00:00").timestamp())


def ran(argv, env, text="", cwd=None):
    result = subprocess.run([str(part) for part in argv], input=text, env=env, cwd=cwd, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout


def passed(argv):
    """What the cockpit gives the new pane, on top of a bare environment."""
    return {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
            **dict(pair.split("=", 1) for flag, pair in zip(argv, argv[1:]) if flag == "-e")}


@pytest.fixture
def store(monkeypatch, tmp_path):
    """Write the Mail and the watcher's record as the cockpit reads them: (sent, record, read) for each Mail."""
    database, record = tmp_path / "missed.sqlite3", tmp_path / "notify-state.json"
    monkeypatch.setattr(server, "DB_PATH", str(database))
    monkeypatch.setattr(server, "NOTIFY_STATE_FILE", str(record))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))

    def fill(*mails, agent=73, name="FirstAgent", program="claude-code", last_active="01:00:00"):
        database.unlink(missing_ok=True)
        state = {}
        with sqlite3.connect(database) as db:
            db.executescript("CREATE TABLE agents(id, program, inception_ts, last_active_ts);"
                             "CREATE TABLE messages(id, created_ts);"
                             "CREATE TABLE message_recipients(message_id, agent_id, read_ts);")
            db.execute("INSERT INTO agents VALUES(?, ?, '2026-12-24 00:00:00.000000', ?)",
                       (agent, program, last_active and f"2026-12-24 {last_active}.000000"))
            for number, (sent, result, read) in enumerate(mails, 1):
                db.execute("INSERT INTO messages VALUES(?, ?)", (number, f"2026-12-24 {sent}.000000"))
                db.execute("INSERT INTO message_recipients VALUES(?, ?, ?)", (number, agent, sent if read else None))
                if result:
                    state[f"{name}:{number}"] = {"agent": name, "msg_key": str(number), "source": result[0],
                                                 "last_result": result[1], "last_attempt_epoch": at(sent) + 1}
        record.write_text(json.dumps(state))
        return database, record
    return fill


@pytest.mark.parametrize("other", [
    ("00:59:00", NO_TERMINAL, False),
    ("01:00:03", NO_TERMINAL, True),
    ("01:00:03", ("watcher-terminal", "success"), False),
    ("01:00:03", ("watcher-terminal", "session_not_found"), False),  # The session ended after Enter was pressed.
    ("01:00:03", ("watcher", "bare_shell"), False),
    ("01:00:03", None, False),
], ids=["before it was last open", "read since", "shown", "maybe shown", "another failure", "no record"])
def test_mail_that_was_not_missed_is_not_counted(store, other):
    store(other)
    assert server._missed_mail(73, "FirstAgent") == ""
    store(other, ("01:00:04", NO_TERMINAL, False))
    assert server._missed_mail(73, "FirstAgent") == COUNTED.format(1)


@pytest.mark.parametrize("sent, expected", [
    ("00:59:59.900000", ""),  # Retried only after the agent had opened again.
    ("01:00:00.500000", ""),  # At the time it was last opened.
    ("01:00:00.600000", COUNTED.format(1)),  # After it, within the same second.
])
def test_count_since_last_open_uses_the_time_of_the_mail_not_a_late_attempt(store, sent, expected):
    database, _ = store(("01:00:04", NO_TERMINAL, False))
    with sqlite3.connect(database) as db:
        db.execute("UPDATE agents SET last_active_ts='2026-12-24 01:00:00.500000'")
        db.execute("UPDATE messages SET created_ts=?", (f"2026-12-24 {sent}",))
    assert server._missed_mail(73, "FirstAgent") == expected


@pytest.mark.parametrize("damage", [
    lambda database, record: record.unlink(),
    lambda database, record: record.write_text("{cut short"),
    lambda database, record: record.write_text("[]"),
    lambda database, record: record.write_text(json.dumps({"row": {"agent": "FirstAgent", "msg_key": "1", "source": []}})),
    lambda database, record: database.unlink(),
    lambda database, record: database.write_bytes(b"not a database"),
], ids=["no record", "cut short", "not an object", "odd values", "no Mail database", "not a database"])
def test_nothing_is_said_when_it_cannot_be_counted(store, damage):
    damage(*store(("01:00:03", NO_TERMINAL, False)))
    assert server._missed_mail(73, "FirstAgent") == ""


def test_nothing_is_said_without_a_time_the_agent_was_last_open(store):
    store(("01:00:03", NO_TERMINAL, False), last_active=None)
    assert server._missed_mail(73, "FirstAgent") == ""


def test_a_new_agents_first_task_is_not_missed_mail(store):
    # It is sent before the agent's terminal exists, so the watcher finds none.
    store(("00:00:05", NO_TERMINAL, False), last_active="00:00:01")
    assert server._missed_mail(73, "FirstAgent") == ""
    store(("00:00:05", NO_TERMINAL, False), ("00:30:00", NO_TERMINAL, False), last_active="00:00:01")
    assert server._missed_mail(73, "FirstAgent") == COUNTED.format(1)


def test_antigravity_counts_from_its_previous_launch(store, tmp_path):
    # Opening it again only authenticates its owner, so Mail keeps an older time for it.
    store(("00:30:00", NO_TERMINAL, False), ("01:00:03", NO_TERMINAL, False), program="antigravity", last_active="00:00:01")
    for identity, counted in ((9, 2), (73, 1)):  # Another identity's launch record says nothing about this one.
        agy_history.prepare(tmp_path, tmp_path, "FirstAgent", identity, "/fixture/project", tmp_path,
                            f"FirstAgent|$1|{at('00:45:00')}|42")
        assert server._missed_mail(73, "FirstAgent") == COUNTED.format(counted)


@pytest.mark.parametrize("turns, said", [([False, False], [{"context": LINE}, None]), ([True, False], [None, None])],
                         ids=["the reopened conversation", "/clear before the first message"])
def test_hermes_adds_the_line_to_the_reopened_conversation_only(turns, said):
    environment = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "AGENTSTACK_MISSED_MAIL": LINE}
    output = ran([sys.executable, "-c", HERMES, ROOT / "integrations/hermes/thin_guard.py", json.dumps(turns)], environment)
    assert [json.loads(text) for text in json.loads(output)] == said


def reopen_claude(request, monkeypatch, tmp_path, registered):
    runtime, registration, launches, _ = request.getfixturevalue("resume")
    request.getfixturevalue("mail")
    call = server._mcp_call

    def recorded(method, arguments):
        if method == "register_agent":
            registered()
        return call(method, arguments)
    monkeypatch.setattr(server, "_mcp_call", recorded)
    assert server.do_resume(claude.NAME)["ok"]
    return [claude_hook.session_start(runtime, registration, tmp_path, source, passed(launches[0])).stdout
            for source in ("resume", "clear", "compact")]


def reopen_codex(request, monkeypatch, tmp_path, registered):
    _, project = request.getfixturevalue("policy_env")
    runtime = tmp_path / "reopened"
    codex._seed_child_identity(runtime, project)
    def start(name):
        launch = server._launch_resume_tmux

        def bootstrap(args, **kwargs):
            # The pane runs the bootstrap only after receiving its environment.
            assert "agentstack-codex-bootstrap" in args[-1]
            registered()
            assert server._missed_mail(codex.AGENT_ID, name) == ""
            return launch(args, **kwargs)

        monkeypatch.setattr(server, "_launch_resume_tmux", bootstrap)
        return server._do_resume_codex(name)

    result, launched = codex._invoke_resume_entry(monkeypatch, tmp_path, project, runtime, start=start)
    assert result["ok"], result
    assert len(launched) == 1
    said = []
    for source, kind in (("startup", "startup"), ("resume", "resume"), ("compact", None)):
        if kind:
            binding, launch = codex_hook.prepare_mod.prepare(
                runtime, codex_hook._registration(project), launch_kind=kind, history_mode="enabled", launch_origin="child",
                codex_mcp_profile="orrery-only", resume_session_id=codex.SESSION_ID if kind == "resume" else None)
        environment = {**passed(launched[0]), "AGENTSTACK_PYTHON": sys.executable,
                       "AGENTSTACK_CODEX_LAUNCH_BINDING": str(binding), "AGENTSTACK_CODEX_LAUNCH_ID": launch}
        said.append(ran(["/bin/bash", ROOT / "integrations/codex_app/plugin/scripts/run-hook.sh"], environment,
                        json.dumps(codex_hook._payload(tmp_path / "rollout-session.jsonl", source=source))))
    assert said.pop(0) == ""  # A first launch says nothing.
    assert not any("{" in text for text in said)  # Codex reads one plain line, or JSON, never both.
    return said


def reopen_antigravity(request, monkeypatch, tmp_path, registered):
    runtime, cwd, state = request.getfixturevalue("managed")
    name, sid, launches = antigravity.NAME, antigravity.SID, []
    home = Path(os.path.realpath(tmp_path)) / "home"
    agy_history.prepare(runtime, home, name, 52, antigravity.PROJECT, cwd, f"{name}|$2|{at('01:00:00')}|41")
    child_resume.mark_retired(runtime, name, retention_days=30)
    for key, value in {
            "RUNTIME_DIR": str(runtime), "HOOKS_DIR": str(ROOT / "hooks"), "_child_resume_module": lambda: child_resume,
            "_gemini_resume_material": lambda _name: (antigravity.REGISTRATION, state, Path("/fixture/helper.py"), cwd, sid),
            "_mcp_call": lambda *_: {"ok": True, "data": {"id": 52, "name": name, "program": "antigravity"}},
            "_set_claude_mail_retired": lambda *_a, **_k: None,
            "_launch_claude_resume_tmux": lambda argv, **_: launches.append(argv) or {"ok": True}}.items():
        monkeypatch.setattr(server, key, value)
    assert server._do_resume_gemini(name, open_terminal=False)["ok"]
    transcript = home / f".gemini/antigravity-cli/brain/{sid}/.system_generated/logs/transcript.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n")
    nonce = agy_history.prepare(runtime, home, name, 52, antigravity.PROJECT, cwd, f"{name}|$3|{int(time.time())}|42")
    environment = {**passed(launches[0]), "AGENTSTACK_AGY_HISTORY_LAUNCH": nonce}
    call = dict(hookEventName="PreInvocation", conversationId=sid, transcriptPath=str(transcript), workspacePaths=[str(cwd)])
    # The session start, a subagent and a conversation opened by /clear do not use the line up.
    early = [dict(call, hookEventName="SessionStart"), dict(call, parentConversationId=sid),
             dict(call, conversationId="9f0b6a1c-0000-4000-8000-000000000000")]
    events = [call, call, dict(call, hookEventName="SessionStart")]
    said = [ran([sys.executable, ROOT / "dashboard/agy_history.py", "hook"], environment, json.dumps(event)) for event in early + events]
    assert said[:3] == ["{}\n"] * 3
    return said[3:]


def reopen_native(request, monkeypatch, tmp_path, registered, harness, argv):
    request.getfixturevalue("isolated_native_mcp_sources")
    runtime, state, _, _ = native.child(tmp_path, "FirstAgent", harness)
    launches = []
    for key, value in {
            "RUNTIME_DIR": str(runtime), "_child_resume_module": lambda: child_resume, "_agent_program": lambda _name: harness,
            "_resume_registration": lambda *_: {key: state[key] for key in ("agent_name", "agent_id", "project_key", "program")},
            "_native_resume_launcher_ready": lambda: True,
            "_register_claude_resume": lambda *_a, **_k: registered() or True,
            "_set_claude_mail_retired": lambda *_a, **_k: None,
            "_launch_claude_resume_tmux": lambda command, **_: launches.append(command) or {"ok": True}}.items():
        monkeypatch.setattr(server, key, value)
    monkeypatch.setattr(server._standard_catalog_module().thin_launcher(), "prepare_resume", lambda *_a, **_k: None)
    result = server.do_resume("FirstAgent", open_terminal=False)
    assert result["ok"], result
    return json.loads(ran(argv, passed(launches[0])))


def reopen_hermes(request, monkeypatch, tmp_path, registered):
    return reopen_native(request, monkeypatch, tmp_path, registered, "hermes",
                         [sys.executable, "-c", HERMES, ROOT / "integrations/hermes/thin_guard.py", "[false, false]"])


def reopen_dsh(request, monkeypatch, tmp_path, registered):
    node = shutil.which("node") or pytest.skip("Node is required for the dsh plugin")
    return reopen_native(request, monkeypatch, tmp_path, registered, "dsh",
                         [node, "--input-type=module", "-e", DSH, ROOT / "integrations/dsh/orrery_tools.mjs"])


CLIS = {"claude": (reopen_claude, 73, claude.NAME, "claude-code"), "codex": (reopen_codex, 73, codex.AGENT, "codex"),
        "antigravity": (reopen_antigravity, 52, antigravity.NAME, "antigravity"),
        "dsh": (reopen_dsh, 73, "FirstAgent", "dsh"), "hermes": (reopen_hermes, 73, "FirstAgent", "hermes")}


@pytest.fixture(params=list(CLIS))
def reopen(request, monkeypatch, tmp_path, store):
    """Open the closed agent with this Mail and return what the model gets, first at its next message."""
    run, agent, name, program = CLIS[request.param]

    def opened(*mails):
        # Antigravity's time in Mail stays old: its launch record says when it was last open.
        database, _ = store(*mails, agent=agent, name=name, program=program,
                            last_active="00:00:01" if program == "antigravity" else "01:00:00")

        def registered():  # Mail moves the time an agent was last open when it registers it.
            with sqlite3.connect(database) as db:
                db.execute("UPDATE agents SET last_active_ts='2026-12-24 02:00:00.000000'")
        return run(request, monkeypatch, tmp_path, registered)
    return opened


def test_the_first_message_after_opening_again_says_how_much_mail_came(reopen):
    first, *later = reopen(*MAILS)
    assert first.count(LINE) == 1 and first.count("arrived while") == 1
    assert later and not any("arrived while" in text for text in later)


def test_nothing_is_said_when_nothing_was_missed(reopen):
    assert not any("arrived while" in text for text in reopen(MAILS[0]))
