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


def test_bar_and_dial_carets_and_percent_coloring_only_when_over_pace() -> None:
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
          const dial = sec.querySelector('.usage-dial');
          const dialCaret = dial ? dial.querySelector('.usage-dial-pace') : null;
          const wins = sec.querySelectorAll('.usage-window').map(w => {
            const mark = w.querySelector('.usage-pace-mark');
            const svg = mark ? mark.querySelector('svg') : null;
            const path = svg ? svg.querySelector('path') : null;
            const fill = w.querySelector('.usage-bar-fill');
            return {
              tier: w.dataset.usageTier || null,
              paceKnown: w.dataset.paceKnown || null,
              binding: w.classList.contains('is-binding'),
              title: w.title || '',
              text: w.textContent,
              fillWidth: fill ? fill.style.map.width || null : null,
              markLeft: mark ? mark.style.map.left || null : null,
              svgAttrs: svg ? svg.attrs : null,
              pathD: path ? path.attrs.d : null,
            };
          });
          return {
            dialTier: dial ? dial.dataset.usageTier || null : null,
            dialPaceKnown: dial ? dial.dataset.paceKnown || null : null,
            dialNum: dial ? dial.querySelector('.usage-dial-num').textContent : null,
            dialCaretTransform: dialCaret ? dialCaret.attrs.transform : null,
            dialCaretPath: dialCaret ? dialCaret.querySelector('path').attrs : null,
            windows: wins,
          };
        });
        return out;
        """,
    )
    claude, codex, antigravity = got

    # Claude: 5h good (70% vs 50% pace), 7d warn (42% vs 50% pace, binding)
    assert claude["dialTier"] == "warn"
    assert claude["dialPaceKnown"] == "1"
    assert claude["dialNum"] == "42%"
    # At pace = 50% (a = pi), ro = 30.2 => x = 28 - 30.2 = -2.20, y = 28.00, rotate(180 + 90 = 270.00)
    assert claude["dialCaretTransform"] == "translate(-2.20 28.00) rotate(270.00)"
    assert claude["dialCaretPath"]["d"] == "M-2.4 -1.6 H2.4 L0 1.6 Z"
    assert len(claude["windows"]) == 2
    assert claude["windows"][0]["tier"] == "good"
    assert claude["windows"][0]["paceKnown"] == "1"
    assert claude["windows"][0]["markLeft"] == "calc(50% - 3px)"
    assert claude["windows"][0]["svgAttrs"]["width"] == "6"
    assert claude["windows"][0]["svgAttrs"]["height"] == "4"
    assert claude["windows"][0]["pathD"] == "M.9 .9 H5.1 L3 3.4 Z"
    assert claude["windows"][1]["tier"] == "warn"
    assert claude["windows"][1]["binding"] is True
    assert claude["windows"][1]["markLeft"] == "calc(50% - 3px)"

    # Codex: low (40% vs 75% pace -> delta = -35 <= -15)
    assert codex["dialTier"] == "low"
    assert codex["dialPaceKnown"] == "1"
    assert codex["dialNum"] == "40%"
    # At pace = 75% (a = 1.5*pi), ro = 30.2 => x = 28.00, y = 28 - 30.2 = -2.20, rotate(270 + 90 = 360.00)
    assert codex["dialCaretTransform"] == "translate(28.00 -2.20) rotate(360.00)"
    assert codex["windows"][0]["tier"] == "low"
    assert codex["windows"][0]["markLeft"] == "calc(75% - 3px)"

    # Antigravity: unknown reset time -> carets omitted, fallback tier kept, no paceKnown
    assert antigravity["dialTier"] == "good"
    assert antigravity["dialPaceKnown"] is None
    assert antigravity["dialCaretTransform"] is None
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
        assert.ok(details.querySelector('.usage-dial-svg'));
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
            {"provider": "codex", "status": "available", "windows": [
                {"window_seconds": 604800, "remaining_percent": 88, "observed_at": 999980,
                 "status": "available", "resets_at": 1100000},
            ]},
            {"provider": "codex:lab", "status": "stale", "windows": [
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
    assert _run_usage_node(json.dumps(payload), """
        const strip = byId.get('usage-strip'), rows = byId.get('usage-readings');
        assert.equal(rows.children.length, 3);
        const [primary, lab] = rows.children;
        function unaffected(claudeIndex) {
            const currentDefault = rows.children[0], currentClaude = rows.children[claudeIndex];
            assert.equal(currentDefault.querySelector('b').textContent, '88%');
            assert.equal(currentDefault.dataset.state, 'available');
            assert.equal(currentClaude.querySelector('b').textContent, '73%');
            assert.equal(currentClaude.dataset.state, 'available');
        }
        unaffected(2);
        assert.equal(lab.querySelector('b').textContent, '0%');
        assert.equal(lab.dataset.state, 'stale');
        assert.ok(strip.getAttribute('aria-label').includes('Codex · Default 88% remaining'));
        assert.ok(strip.getAttribute('aria-label').includes('Codex · lab 0% remaining. Stale'));
        strip.click();
        assert.equal(details.children.length, 3);
        assert.equal(details.children[0].querySelector('h3').textContent, 'Codex · Default');
        assert.equal(details.children[1].querySelector('h3').textContent, 'Codex · lab');
        assert.equal(details.children[1].querySelector('.usage-dial-num').textContent, '0%');
        assert.doesNotMatch(details.children[0].textContent, /5h window|21%/);

        const refresh = async () => { documentListeners.visibilitychange(); await settled(); };
        payload.providers[1] = {provider: 'codex:lab', status: 'unavailable', windows: []};
        await refresh();
        assert.equal(rows.children[0], primary);
        unaffected(2);
        assert.equal(lab.querySelector('b').textContent, 'Unavailable');
        assert.equal(details.children[1].querySelector('.usage-dial'), null);
        payload.providers.splice(1, 1);
        await refresh();
        assert.equal(rows.children.length, 2);
        unaffected(1);
        assert.equal(details.children[0].querySelector('h3').textContent, 'Codex');
        assert.doesNotMatch(strip.getAttribute('aria-label'), /Default|lab|private-example/);
        return true;
        """) is True


def test_mobile_css_caret_overflow_and_pct_coloring_only_on_low_tier() -> None:
    css = MOBILE_CSS.read_text(encoding="utf-8")
    assert ".usage-bar-meter" in css
    assert "overflow:visible" in css
    assert ".usage-dial-svg" in css
    # Numeric % colored ONLY when tier is low when pace is known
    assert ".usage-window[data-pace-known=\"1\"]:not([data-usage-tier=low]) .usage-window-pct { color:var(--ink); }" in css
    assert ".usage-window[data-pace-known=\"1\"][data-usage-tier=low] .usage-window-pct { color:var(--usage-value,var(--alert)); }" in css
    assert ".usage-dial[data-pace-known=\"1\"]:not([data-usage-tier=low]) .usage-dial-num { color:var(--ink); }" in css
    assert ".usage-dial[data-pace-known=\"1\"][data-usage-tier=low] .usage-dial-num { color:var(--usage-value,var(--alert)); }" in css
    assert "--theme-ink-rgb" in css
