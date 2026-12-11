"""Parent/child lineage survives a spawn that sends no delegation mail."""

from __future__ import annotations

import pathlib
import sqlite3
from types import SimpleNamespace

import pytest

from dashboard import graph_data
from test_dashboard_tmux_consumer_reuse import TMUX, endpoint


PROJECT = "/lineage-fixture"
BASE = 1_786_000_000


def _make_db(path: pathlib.Path) -> pathlib.Path:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(f"""
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY,
                project_id INTEGER,
                name TEXT,
                model TEXT,
                program TEXT,
                task_description TEXT,
                last_active_ts INTEGER,
                inception_ts INTEGER,
                retired_at TEXT
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY,
                project_id INTEGER,
                sender_id INTEGER,
                created_ts INTEGER,
                importance TEXT
            );
            CREATE TABLE message_recipients (
                message_id INTEGER,
                agent_id INTEGER,
                kind TEXT
            );
            INSERT INTO projects VALUES (1, '{PROJECT}');
        """)
        # Quiet child: registered, never sent or received anything. This is what
        # an --embed-task spawn looks like until it reports back.
        for agent_id, name, inception in (
            (1, "Parent", BASE),
            (2, "QuietChild", BASE + 60),
        ):
            connection.execute(
                "INSERT INTO agents VALUES (?, 1, ?, 'model', 'codex', 'task',"
                " ?, ?, NULL)",
                (agent_id, name, (inception + 600) * 1_000_000,
                 inception * 1_000_000),
            )
        connection.commit()
    finally:
        connection.close()
    return path


def _fake_tmux(directory: pathlib.Path, show_environment_case: str) -> pathlib.Path:
    fake = directory / "tmux"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  list-sessions) printf "child\\n" ;;\n'
        f"{show_environment_case}"
        "esac\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return fake


def _build(monkeypatch, database: pathlib.Path, live: dict[str, str]) -> dict:
    monkeypatch.setattr(graph_data, "DB_PATH", str(database))
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", PROJECT)
    monkeypatch.setattr(graph_data, "PROJECT_ID", 1)
    monkeypatch.setattr(graph_data, "_live_parents", lambda: dict(live))
    return graph_data.build_graph()


def test_spawn_edge_without_any_message(tmp_path, monkeypatch):
    database = _make_db(tmp_path / "mail.sqlite3")

    graph = _build(monkeypatch, database, {"QuietChild": "Parent"})

    assert graph["spawn"] == [
        {"source": "Parent", "target": "QuietChild", "type": "spawn"}
    ]


@pytest.mark.parametrize("recorded_child", [False, True], ids=["standalone", "child"])
def test_message_derived_lineage_requires_child_state_without_a_live_session(
    tmp_path, monkeypatch, recorded_child
):
    database = _make_db(tmp_path / "mail.sqlite3")
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(graph_data, "RUNTIME_DIR", str(runtime))
    child_state = runtime / "child-agents" / "QuietChild.json"
    # Standalone Codex launches also have a generated home in this directory.
    child_state.with_suffix(".codex-home").mkdir(parents=True)
    if recorded_child:
        child_state.write_text('{"agent_name": "QuietChild"}', encoding="utf-8")
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "INSERT INTO messages VALUES (1, 1, 1, ?, 'high')",
            ((BASE + 120) * 1_000_000,),
        )
        connection.execute("INSERT INTO message_recipients VALUES (1, 2, 'to')")
        connection.commit()
    finally:
        connection.close()

    graph = _build(monkeypatch, database, {})

    expected = [{"source": "Parent", "target": "QuietChild", "type": "spawn"}]
    assert graph["spawn"] == (expected if recorded_child else [])
    assert graph["edges"][0]["target"] == "QuietChild"


def test_unknown_and_self_referential_sessions_are_ignored(tmp_path, monkeypatch):
    database = _make_db(tmp_path / "mail.sqlite3")

    graph = _build(
        monkeypatch,
        database,
        {
            "QuietChild": "SomeoneNotRegistered",  # parent outside the project
            "Stranger": "Parent",                  # session that is not an agent
            "Parent": "Parent",                    # a session cannot spawn itself
        },
    )

    assert graph["spawn"] == []


@pytest.mark.parametrize(
    "stdout, expected",
    [
        ("PARENT_AGENT=Parent\n", {"child": "Parent"}),
        ("-PARENT_AGENT\n", {}),          # tmux marks a removed variable this way
        ("PARENT_AGENT=\n", {}),
        ("", {}),
    ],
)
def test_live_parents_parses_tmux_environment(tmp_path, monkeypatch, stdout, expected):
    env_output = tmp_path / "env-output"
    env_output.write_text(stdout, encoding="utf-8")
    _fake_tmux(
        tmp_path,
        f'  show-environment) cat "{env_output}" ;;\n',
    )
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(
        graph_data, "_LIVE_PARENT_CACHE", {"ts": 0.0, "value": None}
    )

    assert graph_data._live_parents() == expected


def test_live_parents_does_not_cache_a_missing_tmux_server(tmp_path, monkeypatch):
    """A failed listing must not be remembered as "no lineage exists".

    A tmux server that is briefly unreachable would otherwise pin an empty
    lineage for the whole TTL, which looks exactly like the bug being fixed.
    """
    marker = tmp_path / "first-call-done"
    fake = tmp_path / "tmux"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  list-sessions)\n"
        f'    if [ -e "{marker}" ]; then printf "child\\n"\n'
        f'    else : > "{marker}"; exit 1; fi ;;\n'
        '  show-environment) printf "PARENT_AGENT=Parent\\n" ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(
        graph_data, "_LIVE_PARENT_CACHE", {"ts": 0.0, "value": None}
    )

    assert graph_data._live_parents() == {}
    assert graph_data._live_parents() == {"child": "Parent"}


@pytest.mark.skipif(TMUX is None, reason="tmux is not installed")
def test_live_parents_reads_only_the_session_parent_variables_in_one_batch(endpoint, monkeypatch):
    tmux = endpoint["tmux"]
    tmux("new-session", "-d", "-s", "Child", "sleep 600")
    tmux("new-session", "-d", "-s", "Removed", "sleep 600")
    tmux("set-environment", "-t", "=Child", "PARENT_AGENT", "Parent")
    tmux("set-environment", "-r", "-t", "=Removed", "PARENT_AGENT")
    monkeypatch.setattr(graph_data, "_LIVE_PARENT_CACHE", {"ts": 0.0, "value": None})
    monkeypatch.setattr(graph_data, "_PARENT_BY_SESSION", {})
    calls = []
    run = graph_data.subprocess.run

    def record(argv, **kwargs):
        calls.append(argv)
        return run(argv, **kwargs)

    monkeypatch.setattr(graph_data.subprocess, "run", record)
    assert graph_data._live_parents() == {"Child": "Parent"}
    assert [argv[1] for argv in calls] == ["list-sessions", "if-shell", "list-sessions"]
    reads = [part for part in calls[1] if part.startswith("show-environment ")]
    assert len(reads) == 3 and all(part.endswith(" PARENT_AGENT") for part in reads)
    assert graph_data._live_parents() == {"Child": "Parent"}
    assert len(calls) == 3


@pytest.mark.parametrize("fault", ["broken-markers", "replaced-server"])
def test_live_parents_recovers_from_a_bad_batch_without_caching_other_generations(monkeypatch, fault):
    monkeypatch.setattr(graph_data.shutil, "which", lambda _: "/fixture/tmux")
    cache = {"ts": 0.0, "value": None}
    memo = {}
    monkeypatch.setattr(graph_data, "_LIVE_PARENT_CACHE", cache)
    monkeypatch.setattr(graph_data, "_PARENT_BY_SESSION", memo)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv[1])
        if argv[1] == "list-sessions":
            restarted = fault == "replaced-server" and calls.count("list-sessions") > 1
            pid = "456" if restarted else "123"
            stdout = f"ChildA\t$1\t100\t{pid}\nChildB\t$2\t100\t{pid}\n"
        elif argv[1] == "if-shell":
            marker = argv[argv.index("display-message") + 2]
            stdout = f"PARENT_AGENT=Old\n{marker}\nPARENT_AGENT=Old\n{marker}\n"
            if fault == "broken-markers":
                stdout = stdout.replace(marker, "wrong")
        else:
            assert argv[1] == "show-environment"
            stdout = "PARENT_AGENT=Individual\n"
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(graph_data.subprocess, "run", run)
    if fault == "broken-markers":
        assert graph_data._live_parents() == {"ChildA": "Individual", "ChildB": "Individual"}
        assert calls == ["list-sessions", "if-shell", "show-environment", "show-environment",
                         "list-sessions"]
    else:
        assert graph_data._live_parents() == {}
        assert calls == ["list-sessions", "if-shell", "list-sessions"]
        assert cache["value"] is None and not memo


@pytest.mark.parametrize("replace_cached", [False, True], ids=["unrelated-added", "cached-child-replaced"])
def test_live_parents_keeps_only_confirmed_sessions(monkeypatch, replace_cached):
    cached = "CachedChild\t$3\t100\t42"
    children = "ChildA\t$1\t100\t42\nChildB\t$2\t100\t42\n"
    after = "CachedChild\t$3\t101\t42" if replace_cached else cached
    listings = iter([children + cached, children + after + "\nUnrelated\t$4\t101\t42"])
    cache = {"ts": 0.0, "value": None}
    memo = {"CachedChild": (("$3", "100", "42"), "Boss", graph_data.time.monotonic())}
    monkeypatch.setattr(graph_data, "_LIVE_PARENT_CACHE", cache)
    monkeypatch.setattr(graph_data, "_PARENT_BY_SESSION", memo)
    monkeypatch.setattr(graph_data.shutil, "which", lambda _: "/fixture/tmux")

    def run(argv, **kwargs):
        if argv[1] == "list-sessions":
            stdout = next(listings)
        else:
            assert argv[1] == "if-shell"
            marker = argv[argv.index("display-message") + 2]
            stdout = f"PARENT_AGENT=A\n{marker}\nPARENT_AGENT=B\n{marker}\n"
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(graph_data.subprocess, "run", run)
    expected = {"ChildA": "A", "ChildB": "B"}
    if not replace_cached:
        expected["CachedChild"] = "Boss"
    assert graph_data._live_parents() == expected
    assert {child: entry[1] for child, entry in memo.items()} == expected
    assert cache["value"] is None  # the next poll must include the new session


def test_live_parents_discards_an_individually_read_session_that_was_renamed(monkeypatch):
    listings = iter(["Child\t$1\t100\t42", "Renamed\t$1\t100\t42"])
    monkeypatch.setattr(graph_data.shutil, "which", lambda _: "/fixture/tmux")
    monkeypatch.setattr(graph_data, "_LIVE_PARENT_CACHE", {"ts": 0.0, "value": None})
    memo = {}
    monkeypatch.setattr(graph_data, "_PARENT_BY_SESSION", memo)

    def run(argv, **kwargs):
        if argv[1] == "list-sessions":
            stdout = next(listings)
        else:
            assert argv[1:] == ["show-environment", "-t", "Child", "PARENT_AGENT"]
            stdout = "PARENT_AGENT=Old\n"
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(graph_data.subprocess, "run", run)
    assert graph_data._live_parents() == {}
    assert not memo


@pytest.mark.parametrize('raw', ['qwen3.8-flash-next-iq3_xxs', 'glm-5.3-flash', 'deepseek-v4.1-flash'])
def test_graph_nodes_preserve_raw_model_and_local_backend_metadata(monkeypatch, raw):
    from dashboard import server
    node = {'name': 'FixtureLocal', 'program': 'dsh', 'model': raw, 'last_active': BASE}
    monkeypatch.setattr(server, '_raw_graph', lambda: {'nodes': [node], 'edges': [], 'spawn': []})
    monkeypatch.setattr(server, '_graph_keep', lambda *args: ({node['name']}, BASE, {}, {}, None))
    for name in ('_deliverables_index', '_annotations', '_name_substitutions', '_persistent_profiles'):
        monkeypatch.setattr(server, name, lambda: {})
    monkeypatch.setattr(server.harness_runtime, 'metadata', lambda *args: {'provider': 'strata', 'locality': 'local', 'harness': 'dsh'})
    monkeypatch.setattr(server, '_resume_capability_for_row', lambda *args, **kwargs: 'ready')
    monkeypatch.setattr(server, '_claude_row_mail_fields', lambda *args, **kwargs: {})
    row = server.graph_payload(4, True)['nodes'][0]
    assert row['model_raw'] == raw
    assert row['provider'] == 'strata' and row['locality'] == 'local'
    assert row['harness'] == 'dsh'


@pytest.mark.parametrize('raw,label',[('gpt-6.1-sol','GPT-6.1-Sol'),('gpt-7-nova','GPT-7-Nova')])
def test_graph_registered_gpt_models_keep_complete_display_and_raw(monkeypatch,raw,label):
    from dashboard import server
    node={'name':'FixtureGPT','program':'codex','model':raw,'last_active':BASE}
    monkeypatch.setattr(server,'_raw_graph',lambda:{'nodes':[node],'edges':[],'spawn':[]})
    monkeypatch.setattr(server,'_graph_keep',lambda *args:({node['name']},BASE,{},{},None))
    for name in ('_deliverables_index','_annotations','_name_substitutions','_persistent_profiles'):
        monkeypatch.setattr(server,name,lambda:{})
    monkeypatch.setattr(server.harness_runtime,'metadata',lambda *args:{})
    monkeypatch.setattr(server,'_resume_capability_for_row',lambda *args,**kwargs:'ready')
    monkeypatch.setattr(server,'_claude_row_mail_fields',lambda *args,**kwargs:{})
    payload=server.graph_payload(4,True)
    assert payload['nodes'][0]['model']==label
    assert payload['nodes'][0]['model_raw']==raw
    assert payload['nodes'][0]['provider']=='openai'
    assert len(payload['nodes'])==1 and payload['edges']==[]
