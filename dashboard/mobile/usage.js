/* Header account usage and the corresponding read-only phone sheet. */
(() => {
  'use strict';
  if (document.documentElement.hasAttribute('data-reader-pane')) return;

  const strip = document.getElementById('usage-strip');
  const readings = document.getElementById('usage-readings');
  const readTime = document.getElementById('usage-read-time');
  const sheet = document.getElementById('usage-sheet');
  const details = document.getElementById('usage-details');
  const providers = {
    claude: ['Claude', 'anthropic'],
    codex: ['Codex', 'openai'],
    // Keep in sync with the relay's explicit allowlist. Do not expose arbitrary account names.
    'codex:lab': ['Codex', 'openai', 'lab'],
    antigravity: ['Antigravity', 'google'],
    dsh: ['DeepSeek', 'deepseek'],
    'opencode-go': ['OpenCode Go', 'opencode-go-dark'],
  };
  const clock = new Intl.DateTimeFormat([], {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
  const date = new Intl.DateTimeFormat([], {month: 'short', day: 'numeric'});
  const usd = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  const pollInterval = 60_000;
  let snapshot, receivedAt, request, retryTimer, nextRead = 0;
  let compactRows = [];

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function clampPercent(value) {
    return Math.max(0, Math.min(100, value));
  }

  function windowSpanSeconds(window, provider) {
    if (Number.isFinite(window?.window_seconds) && window.window_seconds > 0) {
      return window.window_seconds;
    }
    const hint = String(window?.label || window?.id || window?.limit || '').toLowerCase();
    if (/\b5h\b|five_hour/.test(hint)) return 18000;
    if (/\b7d\b|seven_day|weekly|fable/.test(hint)) return 604800;
    if (/monthly/.test(hint) || provider === 'opencode-go') return 2592000;
    return null;
  }

  function windowPacePct(window, now, provider) {
    if (!window || window.state === 'unavailable') return null;
    if (!Number.isFinite(window.remaining_percent) || !Number.isFinite(window.resets_at) || window.resets_at <= now) {
      return null;
    }
    const span = windowSpanSeconds(window, provider);
    if (!Number.isFinite(span) || span <= 0) return null;
    return clampPercent(((window.resets_at - now) / span) * 100);
  }

  function paceTier(remainingPct, pacePct) {
    const delta = clampPercent(remainingPct) - pacePct;
    if (delta > -5) return 'good';
    if (delta > -15) return 'warn';
    return 'low';
  }

  function logo(asset) {
    const image = element('img', 'usage-logo');
    image.src = '/assets/' + asset + '.svg';
    if (asset === 'opencode-go-dark') image.classList.add('opencode-brand');
    image.alt = '';
    return image;
  }

  function observationTime(stamp, now) {
    const value = new Date(stamp * 1000);
    const time = clock.format(value);
    return value.toDateString() === new Date(now * 1000).toDateString()
      ? time : date.format(value) + ' ' + time;
  }

  function duration(seconds) {
    if (seconds % 86400 === 0) return seconds / 86400 + 'd';
    if (seconds % 3600 === 0) return seconds / 3600 + 'h';
    return seconds % 60 === 0 ? seconds / 60 + 'm' : seconds + 's';
  }

  function resetLabel(at, now) {
    if (!at) return '';
    if (at <= now) return 'Reset passed';
    const minutes = Math.ceil((at - now) / 60);
    const hours = Math.floor(minutes / 60);
    const remaining = hours >= 24
      ? Math.floor(hours / 24) + 'd ' + hours % 24 + 'h'
      : hours ? hours + 'h ' + minutes % 60 + 'm' : minutes + 'm';
    return 'Resets in ' + remaining;
  }

  function state(reading, now) {
    if (reading.status === 'unavailable') return 'unavailable';
    return reading.status === 'stale' || now - reading.observed_at >= snapshot.fresh_seconds
      || reading.resets_at && reading.resets_at <= now ? 'stale' : 'available';
  }

  function observationLabel(state, stamp, now) {
    if (state === 'unavailable') return 'Unavailable';
    return (state === 'stale' ? 'Stale ' : 'Read ') + observationTime(stamp, now);
  }

  function remainingTier(percent) {
    return percent <= 20 ? 'low' : percent <= 50 ? 'warn' : 'good';
  }

  function applyState(node, reading, percent, pacePct = null) {
    node.dataset.state = reading.state;
    if (percent !== null) {
      if (pacePct !== null) {
        node.dataset.usageTier = percent <= 20 ? 'low' : paceTier(percent, pacePct);
        node.dataset.paceKnown = '1';
      } else {
        node.dataset.usageTier = remainingTier(percent);
        delete node.dataset.paceKnown;
      }
    }
  }

  function renderWindow(window, now, providerReading, provider, isBinding = false) {
    const row = element('div', 'usage-window');
    const {remaining_percent: percent, window_seconds: seconds, observed_at: observed} = window;
    const label = seconds ? duration(seconds) + ' window' : (window.label || (provider === 'opencode-go' ? 'Monthly' : 'Limit'));
    if (window.state === 'unavailable') {
      applyState(row, window, null);
      row.append(element('span', 'usage-window-label', label), element('b', 'usage-window-pct', 'Unavailable'));
      return row;
    }

    const pct = clampPercent(percent);
    const pacePct = windowPacePct(window, now, provider);
    applyState(row, window, pct, pacePct);
    if (isBinding) row.classList.add('is-binding');
    row.append(element('span', 'usage-window-label', label),
      element('b', 'usage-window-pct', Math.round(pct) + '%'));

    const meter = element('div', 'usage-bar-meter');
    meter.setAttribute('aria-hidden', 'true');
    const fill = element('b', 'usage-bar-fill');
    fill.style.width = Number(pct.toFixed(2)) + '%';
    meter.append(fill);
    if (pacePct !== null) {
      const mark = element('i', 'usage-pace-mark');
      mark.style.left = Number(pacePct.toFixed(2)) + '%';
      row.setAttribute('aria-label', label + ', ' + Math.round(pct) + '% remaining, pace ' +
        Math.round(pacePct) + '%, ' + resetLabel(window.resets_at, now));
      meter.append(mark);
    }
    row.append(meter);
    const reset = resetLabel(window.resets_at, now);
    if (reset) row.append(element('small', '', reset));
    if (observed !== providerReading.observed_at || window.state !== providerReading.state) {
      row.append(element('small', '', observationLabel(window.state, observed, now)));
    }
    return row;
  }

  const left = new Map();

  function renderProvider(entry, now, name, asset, mainReading, windows, binding) {
    const section = element('section', 'usage-provider');
    const header = element('div', 'usage-provider-head');
    const heading = element('h3');
    heading.append(logo(asset), name);
    header.append(heading, element('span', '', entry.updating ? 'Updating' : observationLabel(mainReading.state, mainReading.observed_at, now)));
    section.append(header);
    if (entry.balance_usd !== undefined) {
      const balance = element('p', 'usage-balance');
      applyState(balance, mainReading, null);
      balance.append('Balance', element('b', '', usd.format(entry.balance_usd)));
      if (!entry.balance_available) balance.append(element('small', '', 'Account unavailable'));
      section.append(balance);
    } else if (windows.some(window => window.state !== 'unavailable')) {
      const body = element('div', 'usage-provider-body');
      const grid = element('div', 'usage-windows');
      grid.append(...windows.map(window => renderWindow(window, now, mainReading, entry.provider, window === binding)));
      body.append(grid);
      section.append(body);
    }
    return section;
  }

  const previousTier = new Map();
  let origin = strip;
  const info = document.querySelector('[data-home=info]');
  function acknowledge() { info?.removeAttribute('data-low'); }
  function summary(grid) {
    if (!grid) return;
    if (!readings.children.length) {
      grid.classList.remove('two-rows');
      grid.style.removeProperty('--columns');
      grid.textContent = readings.textContent;
      return;
    }
    const available = new Map(Array.from(readings.children, item => [item.dataset.provider, item]));
    const order = ['claude','codex','codex:lab','antigravity','opencode-go','dsh'];
    grid.replaceChildren(...order.filter(key => available.has(key)).map(key => {
      const item = available.get(key);
      const cell = item.cloneNode(true);
      if (cell.title) {
        cell.dataset.name = providers[key][0];
        cell.classList.replace('usage-compact','provider-reading');
        cell.setAttribute('aria-label', cell.title);
        const value = cell.querySelector('b');
        if (value.textContent === 'Unavailable') value.textContent = '—';
        if (value.textContent === 'Updating') value.textContent = '…';
      }
      return cell;
    }));
    sizes?.observe(grid);
    fitSummary(grid);
  }
  let measure;
  function fitSummary(grid) {
    if (!grid.clientWidth) return;
    const values = Array.from(grid.querySelectorAll('b'));
    if (!values.length) return;
    measure ??= document.createElement('canvas').getContext('2d');
    const style = grid.ownerDocument.defaultView.getComputedStyle(values[0]);
    measure.font = style.fontWeight + ' ' + style.fontSize + ' ' + style.fontFamily;
    const width = Math.max(...values.map(b => measure.measureText(b.textContent).width));
    const count = values.length;
    const fits = n => width*n+12*(n-1) <= grid.clientWidth+1;
    const columns = fits(count) ? count : count>=5 && fits(3) ? 3 : count>=4 && count%2===0 && fits(2) ? 2 : 1;
    grid.style.setProperty('--columns', columns);
    grid.classList.toggle('two-rows', count===5 && columns===3);
    if (Number(grid.dataset.columns)!==columns) grid.dataset.columns=columns;
  }
  const sizes = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(entries => {
    for (const {target} of entries) fitSummary(target);
  });
  function cards() {
    for (const grid of document.querySelectorAll('.provider-grid')) {
      summary(grid);
      if (grid.offsetWidth) acknowledge();
    }
    for(const frame of document.querySelectorAll('.workspace-reader-frame')){
      const grid = frame.contentDocument?.querySelector('.reader-tools .provider-grid');
      if (grid?.offsetWidth) { summary(grid); acknowledge(); }
    }
    const time = document.querySelector('#orbit-usage small');
    if (time) time.textContent = snapshot?.providers.some(entry=>entry.updating) ? 'Updating' : readTime.hidden ? '' : readTime.textContent;
  }
  // Match the cockpit's estimated plan capacity (Plus = 1). This is a
  // display unit, not an account identity, usage limit or routing decision.
  const CODEX_PLAN_WEIGHTS = Object.freeze({plus:1, prolite:10, pro:20, promax:25, sci_plus:1});
  const CODEX_PLAN_LABELS = Object.freeze({plus:'Plus', prolite:'Pro 100', pro:'Pro 200', promax:'Pro 500', sci_plus:'Researchers Plus'});
  function codexCompactTotal(entries, now) {
    const accounts = ['codex', 'codex:lab'].map(key => entries.filter(entry => entry.provider === key));
    if (accounts.some(rows => rows.length !== 1)) return null;
    const pair = accounts.map(rows => rows[0]);
    const unknown = (detail, updating = false) => ({
      percent: null, normalized: null, main: {state: 'unavailable'}, detail, updating,
    });
    if (pair.some(entry => entry.updating)) return unknown('Waiting for both accounts', true);
    if (pair.some(entry => typeof entry.plan_type !== 'string' || !Object.hasOwn(CODEX_PLAN_WEIGHTS, entry.plan_type))) {
      return unknown('Combined value unknown: plan not reported');
    }
    const known = pair.map(entry => (['available','stale'].includes(entry.status) && Array.isArray(entry.account_windows) ? entry.account_windows : [])
      .filter(window => window && Number.isInteger(window.window_seconds) && window.window_seconds > 0
        && Number.isFinite(window.remaining_percent) && window.remaining_percent >= 0 && window.remaining_percent <= 100
        && ['available','stale'].includes(window.status) && Number.isFinite(window.observed_at)
        && window.observed_at > 0 && window.observed_at <= now
        && (window.resets_at == null || Number.isInteger(window.resets_at) && window.resets_at > now)));
    const common = known[0].map(window => window.window_seconds).filter(seconds =>
      known.every(windows => windows.filter(window => window.window_seconds === seconds).length === 1));
    if (!common.length) return unknown('Combined value unknown: no shared account window');
    const span = Math.max(...common);
    const windows = known.map(rows => rows.find(window => window.window_seconds === span));
    const weights = pair.map(entry => CODEX_PLAN_WEIGHTS[entry.plan_type]);
    const weighted = windows.reduce((sum, window, i) => sum + window.remaining_percent * weights[i], 0);
    const detail = 'estimated ' + duration(span) + ' combined capacity (largest plan = 100)'
      + '; ' + pair.map((entry, i) => (i === 0 ? 'Default ' : 'lab ') + CODEX_PLAN_LABELS[entry.plan_type]
        + (['sci_plus','promax'].includes(entry.plan_type) ? ' (assumed)' : '')).join(', ');
    return {
      percent: weighted / Math.max(...weights),
      normalized: weighted / weights.reduce((sum, weight) => sum + weight, 0),
      main: {state: windows.some(window => state(window, now) === 'stale') ? 'stale' : 'available',
        observed_at: Math.min(...windows.map(window => window.observed_at))},
      detail, updating: false,
    };
  }

  function render(showDetails = sheet.open) {
    if (!snapshot?.providers.length) {
      left.clear();
      const message = snapshot === undefined ? 'Loading usage…' : 'Usage unavailable';
      if (readings.textContent !== message) readings.textContent = message;
      if (!readTime.hidden) readTime.hidden = true;
      if (showDetails && details.textContent !== message) details.replaceChildren(element('p', '', message));
      compactRows = [];
      const label = 'Provider usage. ' + message;
      if (strip.getAttribute('aria-label') !== label) strip.setAttribute('aria-label', label);
      cards();
      return;
    }

    // Age readings from the relay's clock even if the phone has a clock offset.
    // Wall time also accounts for browsers where the monotonic clock sleeps.
    const elapsed = Math.max(Date.now() - receivedAt.wall, performance.now() - receivedAt.mono);
    const now = snapshot.server_time + elapsed / 1000;
    const rows = [], sections = [], labels = [];
    left.clear();
    let oldest = Infinity, stale = false;
    const hasLab = snapshot.providers.some(entry => entry.provider === 'codex:lab');
    const codexTotal = codexCompactTotal(snapshot.providers, now);
    for (const entry of snapshot.providers) {
      const [providerName, asset, alias] = providers[entry.provider];
      const account = entry.provider === 'codex' && hasLab ? 'Default' : alias;
      const name = account ? providerName + ' · ' + account : providerName;
      const windows = entry.windows.map(window => ({...window, state: state(window, now)}));
      const available = windows.filter(window => window.state !== 'unavailable');
      const binding = available.reduce((lowest, window) =>
        !lowest || window.remaining_percent < lowest.remaining_percent ? window : lowest, null);
      const main = binding || {...entry, state: state(entry, now)};
      const percent = binding?.remaining_percent ?? null;
      left.set(entry.provider, percent);
      const rawPace = binding ? windowPacePct(binding, now, entry.provider) : null;
      const rawTier = entry.balance_available === false ? 'low' : percent === null ? undefined
        : rawPace === null || percent <= 20 ? remainingTier(percent) : paceTier(percent, rawPace);
      // Per-account limits and low reading notices retain their existing semantics.
      if (percent !== null && !entry.updating && main.state === 'available') {
        const low = rawTier === 'low';
        if (low && previousTier.get(entry.provider) === false && !sheet.open)
          info?.setAttribute('data-low','');
        previousTier.set(entry.provider, low);
      }
      if (showDetails) {
        const providerReading = available.length ? {
          observed_at: Math.min(...available.map(window => window.observed_at)),
          state: available.some(window => window.state === 'stale') ? 'stale' : 'available',
        } : main;
        sections.push(renderProvider(entry, now, name, asset, providerReading, windows, binding));
      }
      // The pair is one compact reading only. Do not replace the account details.
      if (codexTotal && entry.provider === 'codex:lab') continue;
      const combined = entry.provider === 'codex' ? codexTotal : null;
      const compactAccount = combined ? null : account;
      const compactName = combined ? providerName : name;
      const compactMain = combined ? combined.main : main;
      const compactPercent = combined ? combined.percent : percent;
      const compactUpdating = combined ? combined.updating : entry.updating;
      const value = compactUpdating ? 'Updating' : compactMain.state === 'unavailable' ? 'Unavailable'
        : compactPercent !== null ? Math.round(compactPercent) + '%' : usd.format(entry.balance_usd);
      let title = compactName + ' ' + value + (compactPercent === null ? '' : ' remaining');
      if (combined) title += '. ' + combined.detail;
      if (compactMain.state !== 'unavailable') title += '. ' + observationLabel(compactMain.state, compactMain.observed_at, now);
      if (entry.balance_available === false) title += '. Account unavailable';
      let row = compactRows[rows.length];
      if (row?.provider !== entry.provider || row.account !== compactAccount) {
        const item = element('span', 'usage-compact');
        item.dataset.provider = entry.provider;
        const amount = element('b');
        item.append(logo(asset));
        if (compactAccount) item.append(element('small', '', compactAccount));
        item.append(amount);
        row = {provider: entry.provider, account: compactAccount, item, amount};
      }
      if (row.amount.textContent !== value) row.amount.textContent = value;
      if (row.item.title !== title) row.item.title = title;
      if (row.item.dataset.state !== compactMain.state) row.item.dataset.state = compactMain.state;
      const item = row.item;
      const pace = combined ? null : rawPace;
      const tier = combined ? (combined.normalized === null ? undefined : remainingTier(combined.normalized)) : rawTier;
      if (item.dataset.usageTier !== tier) {
        if (tier === undefined) delete item.dataset.usageTier;
        else item.dataset.usageTier = tier;
      }
      if (pace !== null && !item.dataset.paceKnown) item.dataset.paceKnown = '1';
      if (pace === null && item.dataset.paceKnown) delete item.dataset.paceKnown;
      rows.push(row);
      labels.push(title);
      if (compactMain.state !== 'unavailable') {
        oldest = Math.min(oldest, compactMain.observed_at);
        stale ||= compactMain.state === 'stale';
      }
    }
    const hideReadTime = oldest === Infinity;
    if (readTime.hidden !== hideReadTime) readTime.hidden = hideReadTime;
    if (!hideReadTime) {
      const state = stale ? 'stale' : 'available';
      const label = observationLabel(state, oldest, now);
      if (readTime.dataset.state !== state) readTime.dataset.state = state;
      if (readTime.textContent !== label) readTime.textContent = label;
    }
    if (rows.length !== compactRows.length || rows.some((row, index) => row !== compactRows[index])) {
      readings.replaceChildren(...rows.map(row => row.item));
      compactRows = rows;
    }
    cards();
    if (showDetails) details.replaceChildren(...sections);
    const label = 'Provider usage. ' + labels.join('. ');
    if (strip.getAttribute('aria-label') !== label) strip.setAttribute('aria-label', label);
  }

  async function refresh(retry = true) {
    if (document.hidden || request) return;
    clearTimeout(retryTimer);
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 35_000);
    request = controller;
    nextRead = performance.now() + pollInterval;
    try {
      const response = await fetch('/view/quotas', {cache: 'no-store', signal: controller.signal});
      if (!response.ok) throw new Error('Usage unavailable');
      const data = await response.json();
      if (!Array.isArray(data.providers) || !Number.isFinite(data.server_time)
          || !Number.isFinite(data.fresh_seconds) || data.fresh_seconds <= 0) {
        throw new Error('Usage unavailable');
      }
      if (request !== controller) return;
      const visible = data.providers.filter(entry =>
        typeof entry?.provider === 'string' && Object.hasOwn(providers, entry.provider) && Array.isArray(entry.windows));
      if (new Set(visible.map(entry => entry.provider)).size !== visible.length) throw new Error('Usage unavailable');
      snapshot = {...data, providers: visible};
      receivedAt = {wall: Date.now(), mono: performance.now()};
      if (retry && snapshot.providers.some(entry => entry.updating)) {
        retryTimer = setTimeout(() => refresh(false), 2000);
      }
    } catch (_) {
      if (request !== controller) return;
      snapshot = null;
    } finally {
      clearTimeout(timeout);
      if (request === controller) {
        request = null;
        render();
      }
    }
  }

  function pause() {
    clearTimeout(retryTimer);
    request?.abort();
    request = null;
  }

  window.OrreryUsage = {summary, acknowledge, open};
  strip.addEventListener('click', () => open(strip));
  function open(button) {
    origin = button;
    render(true);
    acknowledge();
    sheet.showModal();
    strip.setAttribute('aria-expanded', 'true');
  }
  document.getElementById('usage-close').addEventListener('click', () => sheet.close());
  sheet.addEventListener('click', event => {
    if (event.target !== sheet) return;
    const box = sheet.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right
        || event.clientY < box.top || event.clientY > box.bottom) sheet.close();
  });
  sheet.addEventListener('close', () => {
    strip.setAttribute('aria-expanded', 'false');
    if (origin?.isConnected && origin.offsetWidth) origin.focus({preventScroll:true});
    origin = strip;
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) pause();
    else {
      render();
      refresh();
    }
  });
  window.addEventListener('pagehide', pause);
  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      render();
      refresh();
    }
  });
  setInterval(() => {
    if (document.hidden) return;
    render();
    if (performance.now() >= nextRead) refresh();
  }, 15_000);
  window.OrreryMobileUsage = Object.freeze({
    remaining: provider => left.get(provider) ?? null,
    windowSpanSeconds,
    windowPacePct,
    paceTier,
    renderWindow,
    renderProvider,
  });
  refresh();
})();
