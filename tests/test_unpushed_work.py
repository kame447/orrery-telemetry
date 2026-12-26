"""#472: where an agent worked and what is not pushed, for this computer only."""
from __future__ import annotations

import http.client
import json
import os
import sqlite3
import subprocess
import threading
from http.server import ThreadingHTTPServer

import pytest

from dashboard import mobile_relay, server, unpushed_work


def git(folder, *args):
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid",
                           "-C", str(folder), *args], env=env, check=True, capture_output=True, text=True).stdout


def commit(folder, name="file.txt"):
    (folder / name).write_text(name)
    git(folder, "add", name)
    git(folder, "commit", "-qm", "secret subject")


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    root = (tmp_path / "work").resolve()
    root.mkdir()
    git(root, "init", "-q", "--bare", "-b", "main", "origin.git")
    git(root, "clone", "-q", str(root / "origin.git"), "repo")
    repo = root / "repo"
    git(repo, "checkout", "-qb", "main")
    commit(repo)
    git(repo, "push", "-qu", "origin", "main")
    path = tmp_path / "storage.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE projects (id INTEGER PRIMARY KEY, slug TEXT, human_key TEXT);
        CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, last_active_ts TEXT);
        CREATE TABLE file_reservations (id INTEGER PRIMARY KEY, project_id INTEGER, agent_id INTEGER,
          path_pattern TEXT, released_ts TEXT);
        INSERT INTO agents VALUES (1, 1, 'MossyCurie', '2026-12-23'), (2, 1, 'CalmBohr', '2026-12-23'),
          (3, 1, 'IdleNoether', '2026-12-23');
    """)
    monkeypatch.setattr(server, "DB_PATH", str(path))

    def reserve(agent, *paths, released="2026-12-23"):
        for item in paths:
            db.execute("INSERT INTO file_reservations (project_id, agent_id, path_pattern, released_ts) "
                       "VALUES (1, ?, ?, ?)", (agent, str(item), released))
        db.commit()
    yield root, repo, reserve
    db.close()


def collect(agent=1):
    return unpushed_work.collect(server._db, agent)


def tree(repo, name, *args):
    git(repo, "worktree", "add", "-q", *args, f"../{name}")
    return repo.parent / name


def test_released_reservations_lead_to_the_worktree_and_its_unpushed_commits(world):
    root, repo, reserve = world
    work = tree(repo, "feature", "-b", "feature")
    commit(work, "one.txt")
    commit(work, "two.txt")
    (work / "draft.txt").write_text("draft")
    reserve(1, work / "one.txt", work / "new" / "deep.txt", work / "src/**")
    result = collect()
    assert result["known"] is True and result["more"] == 0
    [place] = result["places"]
    assert place == {"folder": "feature", "repository": None, "state": "git", "unpushed": 2,
                     "uncommitted": True, "detached": False, "upstream": False,
                     "shared_with": [], "shared_more": 0}


def test_each_state_is_told_apart(world):
    root, repo, reserve = world
    detached = tree(repo, "detached", "--detach")
    commit(detached, "loose.txt")
    git(root, "init", "-q", "-b", "main", "local")
    commit(root / "local")
    (root / "plain").mkdir()
    reserve(1, repo / "file.txt", detached / "loose.txt", root / "local/file.txt",
            root / "plain/a.txt", root / "gone/src/a.txt")
    rows = {row["folder"]: row for row in collect()["places"]}
    pick = lambda name: tuple(rows[name][key] for key in ("state", "unpushed", "detached", "upstream"))  # noqa: E731
    assert pick("repo") == ("git", 0, False, True)
    assert pick("detached") == ("git", 1, True, False)
    assert pick("local") == ("no_remote", None, False, False)
    assert pick("plain") == ("not_git", None, False, False)
    assert pick("gone") == ("missing", None, False, False)
    # Folders that can hold work come before the others.
    assert {row["folder"] for row in collect()["places"][:3]} == {"repo", "detached", "local"}


def test_no_usable_reservation_is_unknown_not_zero(world):
    root, repo, reserve = world
    reserve(3, "src/relative.py")
    result = collect(3)
    assert result["known"] is False and result["places"] == []


def test_a_shared_worktree_names_the_other_agents(world):
    root, repo, reserve = world
    work, sibling = tree(repo, "shared", "-b", "a"), tree(repo, "shared-two", "-b", "b")
    reserve(1, work / "a.txt")
    reserve(2, sibling / "a.txt")
    assert collect()["places"][0]["shared_with"] == []
    reserve(2, work / "b.txt")
    assert collect()["places"][0]["shared_with"] == ["CalmBohr"]


def test_newest_places_first_and_the_rest_are_counted(world):
    root, repo, reserve = world
    for index in range(7):
        reserve(1, tree(repo, f"w{index}", "-b", f"b{index}") / "a.txt")
    result = collect()
    assert [row["folder"] for row in result["places"]] == ["w6", "w5", "w4", "w3", "w2"]
    assert result["more"] == 2


def test_equal_folder_names_carry_the_repository(world):
    root, repo, reserve = world
    (root / "x").mkdir()
    git(repo, "worktree", "add", "-q", "-b", "same", "../x/same")
    (root / "other").mkdir()
    git(root / "other", "init", "-q", "-b", "main", "same")
    commit(root / "other/same")
    reserve(1, root / "x/same/a.txt", root / "other/same/a.txt")
    assert {row["repository"] for row in collect()["places"]} == {"repo", "same"}


def test_reading_runs_no_filter_and_leaves_the_index_alone(world):
    root, repo, reserve = world
    marker = root / "filter-ran"
    git(repo, "config", "filter.demo.clean", f"touch '{marker}'; cat")
    reserve(1, repo / "file.txt")
    index = repo / ".git/index"
    os.utime(repo / "file.txt", (1, 1))
    before = index.read_bytes()
    # The driver is configured, but no file uses it: the answer is known.
    assert collect()["places"][0]["uncommitted"] is False
    (repo / ".gitattributes").write_text("*.txt filter=demo\n")
    assert collect()["places"][0]["uncommitted"] is None
    assert index.read_bytes() == before and not marker.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="file modes do not restrict root")
def test_a_folder_git_cannot_read_is_unknown_instead_of_clean(world):
    _, repo, reserve = world
    reserve(1, repo / "file.txt")
    hidden = repo / "hidden"
    hidden.mkdir()
    (hidden / "note").write_text("draft")
    hidden.chmod(0)
    try:
        place = collect()["places"][0]
    finally:
        hidden.chmod(0o700)
    assert place["unpushed"] == 0 and place["uncommitted"] is None
    assert collect()["places"][0]["uncommitted"] is True


def test_a_slow_git_is_reported_as_not_checked(world, monkeypatch):
    root, repo, reserve = world
    reserve(1, repo / "file.txt")

    def slow(*args, **kwargs):
        assert kwargs["timeout"] <= 2
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])
    monkeypatch.setattr(unpushed_work.subprocess, "run", slow)
    [place] = collect()["places"]
    assert place["state"] == "unavailable" and place["unpushed"] is None


@pytest.fixture
def ask():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def get(target="/api/unpushed-work?name=MossyCurie", **headers):
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=30)
        try:
            connection.request("GET", target, headers={k.replace("_", "-"): v for k, v in headers.items()})
            response = connection.getresponse()
            return response.status, response.read().decode()
        finally:
            connection.close()
    yield get
    httpd.shutdown()
    httpd.server_close()


def test_the_answer_has_no_path_file_name_or_commit_text(world, ask):
    root, repo, reserve = world
    reserve(1, repo / "file.txt", root / "gone/src/a.txt")
    status, body = ask()
    assert status == 200 and json.loads(body)["name"] == "MossyCurie"
    for secret in (str(root), "/", "file.txt", "a.txt", "secret subject"):
        assert secret not in body, secret


def test_only_a_local_cockpit_page_may_ask(world, ask, monkeypatch):
    monkeypatch.setattr(unpushed_work, "collect", lambda *_a: pytest.fail("must not read"))
    for headers in ({"X_Forwarded_For": "100.64.0.2"}, {"X_Forwarded_Host": "mac.example.ts.net"},
                    {"X_Forwarded_Proto": "https"}, {"Forwarded": "for=100.64.0.2"},
                    {"Host": "mac.example.ts.net"}, {"Origin": "https://example.com"},
                    {"Sec_Fetch_Site": "cross-site"}):
        status, body = ask(**headers)
        assert status in (400, 403), (headers, status, body)
    monkeypatch.setattr(server, "ip_address", lambda _value: server.ipaddress.ip_address("192.0.2.7"))
    assert ask()[0] == 403


def test_other_surfaces_do_not_offer_it(world, ask):
    route = "/api/unpushed-work"
    assert route not in server._PEER_RELAY_ALLOWED_GET_PATHS
    assert route not in mobile_relay.PEER_RELAY_ALLOWED_GET_PATHS
    status, body = ask("/api/peer-relay/other/api/unpushed-work?name=MossyCurie")
    assert status in (400, 403, 404), body
    folder = os.path.dirname(server.__file__)
    for module in ("mobile_relay.py", "mobile_projection.py", "external_mcp.py"):
        with open(os.path.join(folder, module), encoding="utf-8") as source:
            text = source.read()
        assert "unpushed" not in text, module


def test_unknown_agents_are_refused(world, ask):
    for target in ("/api/unpushed-work", "/api/unpushed-work?name=NoSuchAgent",
                   "/api/unpushed-work?name=MossyCurie&name=CalmBohr"):
        assert ask(target)[0] == 404
