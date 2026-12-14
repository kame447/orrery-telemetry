"""DECK history range: `?days=` on /api/agents and the 4-way selector.

The DECK used to expose a single `show all` switch that silently meant "the
last 30 days", so a search for an agent retired 6 weeks ago came back empty
and read as a search bug. The range is now explicit (live / 7d / 30d / all).
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from dashboard import server

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "dashboard" / "index.html"


def test_parse_history_days_accepts_all_and_positive_numbers():
    assert server._parse_history_days("all") is None
    assert server._parse_history_days("ALL ") is None
    assert server._parse_history_days("7") == 7.0
    assert server._parse_history_days("0.5") == 0.5


def test_parse_history_days_falls_back_to_default_on_garbage():
    default = server.HISTORY_DAYS_DEFAULT
    for raw in ("", None, "abc", "-3", "0", "inf", "nan"):
        assert server._parse_history_days(raw) == default, raw


def test_history_cutoff_binds_days_as_a_parameter():
    sql, params = server._history_cutoff(7.0)
    assert "datetime('now', ?)" in sql
    assert params == ("-7 days",)
    sql, params = server._history_cutoff(None)
    assert sql == "" and params == ()


def test_build_agents_default_stays_thirty_days():
    """Callers that never asked for a window (kill / jump lookups pass None
    explicitly) keep the historical 30-day default."""
    import inspect

    sig = inspect.signature(server.build_agents)
    assert sig.parameters["history_days"].default == 30.0


def test_by_name_lookups_search_the_whole_history():
    src = (ROOT / "dashboard" / "server.py").read_text(encoding="utf-8")
    # Ordinary and tool-change Jump, effort changes, and the conversation-only
    # Claude resume husk check use direct lookups. Confirmed Resume, the
    # permission-change stopped pane check, and Kill pass a tmux snapshot.
    # Exit has one call in each form.
    # All look up one agent without a cutoff so old DECK cards remain actionable.
    # The lookup behavior is tested in test_agent_lookup.py.
    lookup = r"\blookup_agent\(\s*session\s*(?:,\s*sessions\s*=\s*sessions\s*)?\)"
    assert len(re.findall(lookup, src)) == 9
    assert "for r in build_agents():" not in src
    assert "for r in build_agents(None)" not in src


def test_deck_markup_offers_the_four_ranges_and_no_show_all_switch():
    html = INDEX.read_text(encoding="utf-8")
    ranges = re.findall(r'<button type="button" data-history="([a-z0-9]+)"', html)
    assert ranges == ["live", "7d", "30d", "all"]
    assert 'id="showAll"' not in html


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]", "fixture.invalid"])
def test_deck_fetch_preserves_all_history_ranges_and_local_wait_header(host):
    # Exercise the shipped poll, not the exact spelling of fetch(). The local
    # display adds an options argument, but must preserve the history query
    # and must not add a separate poll or request the local projection remotely.
    html = INDEX.read_text(encoding="utf-8")
    ranges = re.search(r"^const HISTORY_DAYS=.*?;$", html, re.M).group()
    tick = re.search(r"^async function tick\(\)\{.*?\n}", html, re.M | re.S).group()
    script = """
const window = {location:{hostname: HOST}};
let historyRange, tickSeq=0, legacyMailRequestSeq=0;
const calls=[];
const fetch=async (url,options)=>{
    calls.push({url,options:options??null});
    return {ok:false,status:503};
};
""".replace("HOST", json.dumps(host)) + ranges + "\n" + tick + """
(async()=>{
    for(historyRange of ['live','7d','30d','all']) await tick();
    process.stdout.write(JSON.stringify(calls));
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    result = subprocess.run(["node", "-e", script], text=True, capture_output=True,
                            timeout=10, check=True)
    options = ({"headers": {"X-Orrery-Declared-Waits": "1"}}
               if host != "fixture.invalid" else None)
    expected = []
    for days in ("30", "7", "30", "all"):
        expected.extend([{"url": "/api/agents?days=" + days, "options": options},
                         {"url": "/api/peer-snapshot", "options": None}])
    assert json.loads(result.stdout) == expected
