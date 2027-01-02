"""Tests for Mobile Usage Pace Caret Option 1a in dashboard/mobile/usage.js and mobile.css."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
USAGE_JS = ROOT / "dashboard" / "mobile" / "usage.js"
MOBILE_CSS = ROOT / "dashboard" / "mobile" / "mobile.css"


def _run_usage_node(payload_js: str, check_js: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    usage_src = USAGE_JS.read_text(encoding="utf-8")
    harness = f"""
const vm = require('node:vm');
const assert = require('node:assert/strict');
process.env.TZ = 'UTC';
class StyleMap {{
  constructor() {{ this.map = {{}}; }}
  setProperty(k, v) {{ this.map[k] = String(v); }}
  getPropertyValue(k) {{ return this.map[k] || ''; }}
  get width() {{ return this.map.width || ''; }}
  set width(v) {{ this.map.width = String(v); }}
  get left() {{ return this.map.left || ''; }}
  set left(v) {{ this.map.left = String(v); }}
}}
class ClassList {{
  constructor(el) {{ this.el = el; }}
  add(...xs) {{
    const set = new Set(String(this.el.className || '').split(/\\s+/).filter(Boolean));
    for (const x of xs) set.add(x);
    this.el.className = [...set].join(' ');
  }}
  contains(x) {{
    return String(this.el.className || '').split(/\\s+/).filter(Boolean).includes(x);
  }}
}}
class El {{
  constructor(tag, ns = null) {{
    this.tagName = tag.toLowerCase();
    this.ns = ns;
    this.attrs = {{}};
    this.children = [];
    this.dataset = {{}};
    this.style = new StyleMap();
    this.classList = new ClassList(this);
    this._text = '';
    this.hidden = false;
    this.open = false;
    this.listeners = {{}};
  }}
  get className() {{ return this.attrs.class || ''; }}
  set className(v) {{ this.attrs.class = String(v); }}
  get title() {{ return this.attrs.title || ''; }}
  set title(v) {{ this.attrs.title = String(v); }}
  get textContent() {{
    if (this.children.length) return this.children.map(c => c.textContent).join('');
    return this._text;
  }}
  set textContent(v) {{ this._text = String(v); this.children = []; }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }}
  getAttribute(k) {{ return Object.hasOwn(this.attrs, k) ? this.attrs[k] : null; }}
  appendChild(c) {{
    const node = typeof c === 'string' ? new TextNode(c) : c;
    this.children.push(node);
    return node;
  }}
  append(...nodes) {{ for (const n of nodes) this.appendChild(n); }}
  replaceChildren(...nodes) {{ this.children = []; this._text = ''; this.append(...nodes); }}
  addEventListener(name, callback) {{ this.listeners[name] = callback; }}
  click() {{ this.listeners.click(); }}
  showModal() {{ this.open = true; }}
  close() {{ this.open = false; this.listeners.close(); }}
  focus() {{}}
  querySelectorAll(sel) {{
    const out = [];
    const match = el => {{
      if (sel.startsWith('.')) return el.classList && el.classList.contains(sel.slice(1));
      return el.tagName === sel.toLowerCase();
    }};
    (function walk(el) {{
      for (const c of el.children || []) {{
        if (match(c)) out.push(c);
        walk(c);
      }}
    }})(this);
    return out;
  }}
  querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }}
}}
class TextNode {{
  constructor(t) {{ this.textContent = String(t); this.children = []; }}
}}
const byId = new Map();
for (const id of ['usage-strip', 'usage-readings', 'usage-read-time', 'usage-sheet', 'usage-details', 'usage-close']) {{
  const el = new El('div');
  el.attrs.id = id;
  byId.set(id, el);
}}
let payload = {payload_js};
let clockMs = payload?.server_time * 1000 || 0;
let monoMs = 1000;
let created = 0;
let tick;
const documentListeners = {{}};
function advance(ms) {{ clockMs += ms; monoMs += ms; }}
const settled = () => new Promise(resolve => setImmediate(resolve));
const sandbox = {{
  addEventListener() {{}},
  document: {{
    documentElement: {{ hasAttribute: () => false }},
    hidden: false,
    querySelector: () => null, querySelectorAll: () => [],
    getElementById: id => byId.get(id) || null,
    createElement: tag => {{ created++; return new El(tag); }},
    createElementNS: (ns, tag) => {{ created++; return new El(tag, ns); }},
    addEventListener: (name, callback) => {{ documentListeners[name] = callback; }},
  }},
  fetch: async () => ({{ ok: payload !== null, json: async () => payload }}),
  AbortController: class {{ constructor() {{ this.signal = {{}}; }} abort() {{}} }},
  Intl,
  Date: class extends Date {{ static now() {{ return clockMs; }} }},
  Math,
  Number,
  String,
  Array,
  Object,
  RegExp,
  Error,
  performance: {{ now: () => monoMs }},
  setTimeout: () => 1,
  clearTimeout: () => {{}},
  setInterval: fn => {{ tick = fn; return 1; }},
}};
sandbox.window = sandbox;
vm.runInNewContext({json.dumps(usage_src)}, sandbox);
setImmediate(async () => {{
  try {{
    const api = sandbox.OrreryMobileUsage;
    const details = byId.get('usage-details');
    const result = await (async () => {{ {check_js} }})();
    process.stdout.write(JSON.stringify(result));
  }} catch (err) {{
    console.error(err);
    process.exit(1);
  }}
}});
"""
    proc = subprocess.run([node, "-"], input=harness, text=True, capture_output=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_mobile_usage_js_passes_node_syntax_check() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    subprocess.run([node, "--check", str(USAGE_JS)], check=True, capture_output=True, text=True, timeout=15)


def test_pace_span_lookup_and_three_tier_thresholds() -> None:
    got = _run_usage_node(
        "{ server_time: 1000000, fresh_seconds: 300, providers: [] }",
        """
        const spans = {
          explicit: api.windowSpanSeconds({ window_seconds: 7200 }, 'claude'),
          label5h: api.windowSpanSeconds({ label: '5h' }, 'claude'),
          label7d: api.windowSpanSeconds({ label: '7d' }, 'claude'),
          weekly: api.windowSpanSeconds({ label: 'Weekly' }, 'opencode-go'),
          fable: api.windowSpanSeconds({ label: 'Fable' }, 'claude'),
          monthly: api.windowSpanSeconds({ label: 'Monthly' }, 'opencode-go'),
          opencodeFallback: api.windowSpanSeconds({}, 'opencode-go'),
          unknown: api.windowSpanSeconds({ label: 'Limit' }, 'codex'),
        };
        const tiers = {
          onTrack: api.paceTier(55, 50),
          justAboveWarn: api.paceTier(45.1, 50),
          exactWarnBoundary: api.paceTier(45, 50),
          midWarn: api.paceTier(40, 50),
          justAboveLow: api.paceTier(35.1, 50),
          exactLowBoundary: api.paceTier(35, 50),
          deepLow: api.paceTier(10, 50),
        };
        const paceClamped = {
          over100: api.windowPacePct({ window_seconds: 18000, remaining_percent: 80, resets_at: 1030000, state: 'available' }, 1000000, 'claude'),
          expired: api.windowPacePct({ window_seconds: 18000, remaining_percent: 80, resets_at: 1000000, state: 'stale' }, 1000000, 'claude'),
          missingReset: api.windowPacePct({ window_seconds: 18000, remaining_percent: 80, state: 'available' }, 1000000, 'claude'),
          halfway: api.windowPacePct({ window_seconds: 18000, remaining_percent: 50, resets_at: 1009000, state: 'available' }, 1000000, 'claude'),
        };
        return { spans, tiers, paceClamped };
        """,
    )
    assert got["spans"] == {
        "explicit": 7200,
        "label5h": 18000,
        "label7d": 604800,
        "weekly": 604800,
        "fable": 604800,
        "monthly": 2592000,
        "opencodeFallback": 2592000,
        "unknown": None,
    }
    assert got["tiers"] == {
        "onTrack": "good",
        "justAboveWarn": "good",
        "exactWarnBoundary": "warn",
        "midWarn": "warn",
        "justAboveLow": "warn",
        "exactLowBoundary": "low",
        "deepLow": "low",
    }
    assert got["paceClamped"] == {
        "over100": 100,
        "expired": None,
        "missingReset": None,
        "halfway": 50,
    }


def test_bar_markers_and_percent_coloring_only_when_over_pace() -> None:
    now = 1_700_000_000
    payload = {
        "server_time": now,
        "fresh_seconds": 300,
        "providers": [
            {
                "provider": "claude",
                "status": "available",
                "windows": [
                    # pace = 50% (9000/18000), remaining = 70% -> delta = +20 -> good
                    {
                        "window_seconds": 18000,
                        "remaining_percent": 70,
                        "observed_at": now - 10,
                        "resets_at": now + 9000,
                        "status": "available",
                    },
                    # pace = 50% (302400/604800), remaining = 42% -> delta = -8 -> warn (binding)
                    {
                        "window_seconds": 604800,
                        "remaining_percent": 42,
                        "observed_at": now - 10,
                        "resets_at": now + 302400,
                        "status": "available",
                    },
                ],
            },
            {
                "provider": "codex",
                "status": "available",
                "windows": [
                    # pace = 75% (453600/604800), remaining = 40% -> delta = -35 -> low (<= -15)
                    {
                        "window_seconds": 604800,
                        "remaining_percent": 40,
                        "observed_at": now - 10,
                        "resets_at": now + 453600,
                        "status": "available",
                    },
                ],
            },
            {
                "provider": "antigravity",
                "status": "available",
                "windows": [
                    # Unknown reset time -> omit carets, keep fallback tier (good for 65%)
                    {
                        "window_seconds": 18000,
                        "remaining_percent": 65,
                        "observed_at": now - 10,
                        "resets_at": None,
                        "status": "available",
                    },
                ],
            },
        ],
    }
    got = _run_usage_node(
        json.dumps(payload),
        """
        byId.get('usage-strip').click();
        const sections = details.querySelectorAll('.usage-provider');
        const out = sections.map(sec => {
          if (sec.querySelector('.usage-dial')) throw Error('duplicate gauge');
          const wins = sec.querySelectorAll('.usage-window').map(w => {
            const mark = w.querySelector('.usage-pace-mark');
            const fill = w.querySelector('.usage-bar-fill');
            return {
              tier: w.dataset.usageTier || null,
              paceKnown: w.dataset.paceKnown || null,
              binding: w.classList.contains('is-binding'),
              title: w.title || '',
              text: w.textContent,
              fillWidth: fill ? fill.style.map.width || null : null,
              markLeft: mark ? mark.style.map.left || null : null,
            };
          });
          return {
            windows: wins,
          };
        });
        return out;
        """,
    )
    claude, codex, antigravity = got

    # Claude: 5h good (70% vs 50% pace), 7d warn (42% vs 50% pace, binding)
    assert len(claude["windows"]) == 2
    assert claude["windows"][0]["tier"] == "good"
    assert claude["windows"][0]["paceKnown"] == "1"
    assert claude["windows"][0]["markLeft"] == "50%"
    assert claude["windows"][1]["tier"] == "warn"
    assert claude["windows"][1]["binding"] is True
    assert claude["windows"][1]["markLeft"] == "50%"

    # Codex: low (40% vs 75% pace -> delta = -35 <= -15)
    assert codex["windows"][0]["tier"] == "low"
    assert codex["windows"][0]["markLeft"] == "75%"

    # Antigravity: unknown reset time -> carets omitted, fallback tier kept, no paceKnown
    assert antigravity["windows"][0]["paceKnown"] is None
    assert antigravity["windows"][0]["markLeft"] is None

    # No hover delta text anywhere in title or rendered text
    for prov in got:
        for w in prov["windows"]:
            assert w["title"] == ""
            assert "pace" not in w["text"].lower()
            assert re.search(r"[+-]\d+%", w["text"]) is None


def test_closed_sheet_and_unchanged_strip_skip_work_but_refresh_visible_usage() -> None:
    # 23:59:30 UTC. Crossing midnight updates the date label even with the same response.
    now = 1_767_225_570
    payload = {
        "server_time": now,
        "fresh_seconds": 45,
        "providers": [
            {"provider": "claude", "status": "available", "windows": [
                {"window_seconds": 18000, "remaining_percent": 64, "status": "available",
                 "observed_at": now - 5, "resets_at": now + 110},
            ]},
            {"provider": "codex", "status": "unavailable", "windows": []},
        ],
    }
    assert _run_usage_node(json.dumps(payload), """
        const strip = byId.get('usage-strip');
        const readings = byId.get('usage-readings');
        const readTime = byId.get('usage-read-time');
        const sheet = byId.get('usage-sheet');
        const [claude, codex] = readings.children;
        const amount = claude.querySelector('b');
        assert.equal(details.children.length, 0);
        assert.equal(amount.textContent, '64%');
        assert.equal(readTime.dataset.state, 'available');
        assert.match(readTime.textContent, /^Read 23:59$/);

        const initialCreation = created;
        advance(15000);
        tick();
        assert.equal(created, initialCreation, 'same visible readings construct no elements');
        assert.equal(readings.children[0], claude);
        assert.equal(readings.children[1], codex);
        advance(30000);
        tick();
        assert.equal(created, initialCreation, 'the closed sheet stays untouched as readings age');
        assert.equal(readings.children[0], claude);
        assert.equal(claude.dataset.state, 'stale');
        assert.match(claude.title, /Stale .*23:59/);
        assert.match(readTime.textContent, /^Stale (?!23:59$).*23:59$/);

        strip.click();
        assert.equal(sheet.open, true);
        assert.equal(details.querySelectorAll('.usage-provider').length, 2);
        assert.equal(details.querySelector('.usage-window-pct').textContent, '64%');
        assert.match(details.textContent, /Resets in 2m/);
        payload.server_time += 60;
        const reading = payload.providers[0].windows[0];
        reading.remaining_percent = 19;
        reading.observed_at = payload.server_time;
        advance(15000);
        tick();
        await settled();
        assert.equal(readings.children[0], claude);
        assert.equal(readings.children[1], codex);
        assert.equal(claude.querySelector('b'), amount);
        assert.equal(amount.textContent, '19%');
        assert.equal(claude.dataset.usageTier, 'low');
        assert.equal(readTime.dataset.state, 'available');
        assert.match(strip.getAttribute('aria-label'), /Claude 19% remaining/);
        assert.match(details.textContent, /19%.*Resets in 1m/);

        sheet.close();
        const lastDetails = details.children[0];
        const recovered = payload;
        payload = null;
        documentListeners.visibilitychange();
        await settled();
        assert.equal(readings.textContent, 'Usage unavailable');
        assert.equal(readTime.hidden, true);
        assert.equal(details.children[0], lastDetails);
        payload = recovered;
        documentListeners.visibilitychange();
        await settled();
        assert.equal(readings.querySelector('b').textContent, '19%');
        assert.equal(readTime.hidden, false);
        assert.equal(details.children[0], lastDetails);
        return true;
        """) is True


def test_lab_quota_remains_separate_when_accounts_change() -> None:
    payload = {
        "server_time": 1000000, "fresh_seconds": 300,
        "providers": [
            {"provider": "codex", "status": "available", "plan_type": "prolite", "windows": [
                {"window_seconds": 604800, "remaining_percent": 88, "observed_at": 999980,
                 "status": "available", "resets_at": 1100000},
            ]},
            {"provider": "codex:lab", "status": "stale", "plan_type": "plus", "windows": [
                {"window_seconds": 18000, "remaining_percent": 0, "observed_at": 999500,
                 "status": "stale", "resets_at": 1001000},
                {"window_seconds": 604800, "remaining_percent": 21, "observed_at": 999500,
                 "status": "stale", "resets_at": 1100000},
            ]},
            {"provider": "claude", "status": "available", "windows": [
                {"window_seconds": 604800, "remaining_percent": 73, "observed_at": 999980,
                 "status": "available", "resets_at": 1100000},
            ]},
            {"provider": "codex:private-example", "status": "unavailable", "windows": []},
        ],
    }
    for entry in payload["providers"][:2]:
        entry["account_windows"] = entry["windows"]
    assert _run_usage_node(json.dumps(payload), """
        const strip = byId.get('usage-strip'), rows = byId.get('usage-readings');
        assert.equal(rows.children.length, 2); // one compact Codex reading, one Claude
        const [combined, claude] = rows.children;
        function unaffected() {
            assert.equal(rows.children[1].querySelector('b').textContent, '73%');
            assert.equal(rows.children[1].dataset.state, 'available');
        }
        unaffected();
        assert.equal(combined.querySelector('b').textContent, '90%');
        assert.equal(combined.dataset.state, 'stale');
        assert.match(combined.title, /largest plan = 100/);
        assert.match(strip.getAttribute('aria-label'), /Codex 90% remaining.*Stale/);
        assert.equal(api.remaining('codex'), 88);
        assert.equal(api.remaining('codex:lab'), 0);
        strip.click();
        assert.equal(details.children.length, 3);
        assert.equal(details.children[0].querySelector('h3').textContent, 'Codex · Default');
        assert.equal(details.children[1].querySelector('h3').textContent, 'Codex · lab');
        assert.equal(details.children[1].querySelector('.usage-window-pct').textContent, '0%');
        assert.doesNotMatch(details.children[0].textContent, /5h window|21%/);

        const refresh = async () => { documentListeners.visibilitychange(); await settled(); };
        payload.providers[1] = {provider: 'codex:lab', status: 'unavailable', windows: []};
        await refresh();
        assert.equal(rows.children[0], combined);
        unaffected();
        assert.equal(combined.querySelector('b').textContent, 'Unavailable');
        assert.equal(api.remaining('codex'), 88);
        assert.equal(api.remaining('codex:lab'), null);
        assert.equal(details.children[1].querySelector('.usage-window'), null);
        payload.providers.splice(1, 1);
        await refresh();
        assert.equal(rows.children.length, 2);
        unaffected();
        assert.equal(rows.children[0].querySelector('b').textContent, '88%');
        assert.equal(rows.children[0].dataset.state, 'available');
        assert.equal(details.children[0].querySelector('h3').textContent, 'Codex');
        assert.doesNotMatch(strip.getAttribute('aria-label'), /Default|lab|private-example/);
        return true;
        """) is True


def test_codex_compact_capacity_uses_reported_plans_and_shared_account_windows() -> None:
    payload = {"server_time": 1000000, "fresh_seconds": 300, "providers": []}
    assert _run_usage_node(json.dumps(payload), """
        const rows = byId.get('usage-readings');
        function reading(provider, plan, percent, span = 604800, accountPercent = percent) {
            const window = {window_seconds: span, remaining_percent: percent,
                observed_at: 999980, status: 'available', resets_at: 1100000};
            return {provider, status: 'available', plan_type: plan,
                windows:[window], account_windows:[{...window, remaining_percent: accountPercent}]};
        }
        const refresh = async () => { documentListeners.visibilitychange(); await settled(); };
        for (const [first, second, pct, accountPct, expected] of [
            ['prolite','plus',79,79,'89%'],
            ['pro','plus',79,79,'84%'],
            ['plus','prolite',79,79,'108%'],
            ['pro','pro',79,79,'179%'],
            ['prolite','plus',78.46,78.5,'89%'],
            ['prolite','plus',79.44,79.4,'89%'],
            ['prolite','plus',79.46,79.5,'90%'],
            ['prolite','plus',0,0,'10%'],
            ['prolite','plus',100,100,'110%'],
            ['prolite',undefined,79,79,'Unavailable'],
            ['prolite','private-plan',79,79,'Unavailable'],
        ]) {
            payload.providers = [reading('codex',first,pct,604800,accountPct), reading('codex:lab',second,100)];
            await refresh();
            assert.equal(rows.children.length,1);
            assert.equal(rows.children[0].querySelector('b').textContent,expected);
            assert.equal(api.remaining('codex'),pct);
            assert.equal(api.remaining('codex:lab'),100);
        }
        payload.providers = [reading('codex','prolite',79), reading('codex:lab','plus',100,18000)];
        // A matching supplementary detail cannot establish an account window.
        payload.providers[1].windows = payload.providers[0].windows;
        await refresh();
        assert.equal(rows.children[0].querySelector('b').textContent,'Unavailable');
        payload.providers = [reading('codex','prolite',79), reading('codex:lab','plus',100)];
        payload.providers[1].account_windows[0].resets_at = 1000000;
        await refresh();
        assert.equal(rows.children[0].querySelector('b').textContent,'Unavailable');
        assert.equal(api.remaining('codex:lab'),100);
        payload.providers[0].account_windows.push(reading('codex','prolite',50,18000).account_windows[0]);
        payload.providers[1].account_windows.push(reading('codex:lab','plus',20,18000).account_windows[0]);
        await refresh();
        assert.equal(rows.children[0].querySelector('b').textContent,'52%');
        payload.providers = [reading('codex','prolite',79), reading('codex:lab','plus',100)];
        payload.providers[1].updating = true;
        await refresh();
        assert.equal(rows.children[0].querySelector('b').textContent,'Updating');
        payload.providers = [reading('codex','prolite',79)];
        await refresh();
        assert.equal(rows.children[0].querySelector('b').textContent,'79%');
        payload.providers.push(reading('codex','pro',100));
        await refresh();
        assert.equal(rows.textContent,'Usage unavailable');
        assert.equal(api.remaining('codex'),null);
        return true;
        """) is True


def test_mobile_css_shared_usage_palette() -> None:
    css = MOBILE_CSS.read_text(encoding="utf-8")
    assert ".usage-bar-meter" in css
    assert "overflow:visible" in css
    assert ".usage-dial-svg" not in css
    for tier in ('good', 'warn', 'low'):
        assert f':is(.provider-reading,.usage-window)[data-usage-tier={tier}]' in css
    assert "--theme-ink-rgb" in css
