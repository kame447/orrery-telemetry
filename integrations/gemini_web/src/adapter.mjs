import { chromium } from 'playwright-core';
import { GeminiWebError, cdpEndpoint, conversationUrl, safeConversationUrl } from './config.mjs';
import { withBrowserLock } from './lock.mjs';
import { abortable, askInPage, navigationGuard, readySnapshot, throwIfCancelled } from './page.mjs';

export async function browserWebSocket(endpoint, expectedWsPath, signal) {
  throwIfCancelled(signal);
  const normalized = cdpEndpoint(endpoint);
  let data;
  try {
    const deadline = AbortSignal.timeout(5000);
    const response = await fetch(normalized + '/json/version', {
      signal: signal ? AbortSignal.any([signal, deadline]) : deadline, redirect: 'error',
    });
    if (!response.ok) throw new Error('unavailable');
    data = await response.json();
  } catch {
    throwIfCancelled(signal);
    throw new GeminiWebError('browser_unavailable', 'The dedicated browser is not reachable. Open it with ~/.agentstack/integrations/gemini_web/run.sh browser first.');
  }
  let url;
  try { url = new URL(data.webSocketDebuggerUrl); } catch {
    throw new GeminiWebError('invalid_browser_endpoint', 'The browser did not report a valid CDP WebSocket endpoint.');
  }
  if (url.protocol !== 'ws:' || !['127.0.0.1', '[::1]', 'localhost'].includes(url.hostname)
      || url.port !== new URL(normalized).port || url.username || url.password || url.search || url.hash
      || !/^\/devtools\/browser\/[A-Za-z0-9_-]+$/.test(url.pathname)
      || (expectedWsPath && expectedWsPath !== url.pathname)) {
    throw new GeminiWebError('invalid_browser_endpoint', 'The browser reported a nonlocal or unexpected CDP endpoint.');
  }
  return url.href;
}

export class GeminiWebAdapter {
  constructor(config, { connect = (...args) => chromium.connectOverCDP(...args) } = {}) {
    this.config = config;
    this.connect = connect;
  }

  async withPage(url, action, { signal, timeoutMs = 65000 } = {}) {
    const deadline = AbortSignal.timeout(timeoutMs);
    const operationSignal = signal ? AbortSignal.any([signal, deadline]) : deadline;
    throwIfCancelled(operationSignal);
    return withBrowserLock(this.config, async () => {
      throwIfCancelled(operationSignal);
      const ws = await browserWebSocket(this.config.endpoint, this.config.expectedWsPath, operationSignal);
      let browser;
      try {
        browser = await this.connect(ws, { timeout: 10000, noDefaults: true });
        throwIfCancelled(operationSignal);
        const context = browser.contexts()[0];
        if (!context) throw new GeminiWebError('browser_context_unavailable', 'The dedicated browser has no default profile context.');
        // Each operation owns a new tab. Existing tabs and drafts are untouched.
        const page = await context.newPage();
        page.setDefaultTimeout(5000);
        throwIfCancelled(operationSignal);
        try { await abortable(page.goto(url, { waitUntil: 'domcontentloaded', timeout: 25000 }), operationSignal); } catch {
          throwIfCancelled(operationSignal);
          throw new GeminiWebError('navigation_failed', 'Gemini could not be opened. Inspect the dedicated browser; no request was sent.');
        }
        throwIfCancelled(operationSignal);
        return await action(page, operationSignal);
      } finally {
        // Closing a CDP client disconnects it; the separately launched browser
        // and its default-profile tabs remain available for manual recovery.
        if (browser) await abortable(browser.close(), AbortSignal.timeout(5000)).catch(() => {});
      }
    });
  }

  async status(_args, { signal } = {}) {
    return this.withPage('https://gemini.google.com/app', async (page, operationSignal) => {
      const snapshot = await readySnapshot(page, { signal: operationSignal, guard: navigationGuard('https://gemini.google.com/app') });
      return {
        ok: true,
        state: snapshot.generating ? 'generating' : snapshot.draft ? 'draft_present' : 'ready',
        service: 'Gemini Web',
        model: snapshot.model,
        quota: 'Not measured. This adapter makes no claim that Gemini Web and Antigravity quotas are independent.',
      };
    }, { signal });
  }

  async ask({ prompt, conversation_url, timeout_seconds = 120 }, { signal } = {}) {
    if (typeof prompt !== 'string' || !prompt.trim() || prompt.length > 100000) {
      throw new GeminiWebError('invalid_prompt', 'Provide a nonempty prompt up to 100,000 characters.');
    }
    if (!Number.isInteger(timeout_seconds) || timeout_seconds < 10 || timeout_seconds > 180) {
      throw new GeminiWebError('invalid_timeout', 'timeout_seconds must be between 10 and 180.');
    }
    const url = conversation_url === undefined ? 'https://gemini.google.com/app' : conversationUrl(conversation_url);
    return this.withPage(url, (page, operationSignal) => askInPage(page, prompt, {
      timeoutMs: timeout_seconds * 1000, expectedUrl: url, signal: operationSignal,
    }), { signal, timeoutMs: 255000 });
  }

  async read({ conversation_url }, { signal } = {}) {
    const url = conversationUrl(conversation_url);
    return this.withPage(url, async (page, operationSignal) => {
      const snapshot = await readySnapshot(page, { signal: operationSignal, guard: navigationGuard(url) });
      return {
        ok: true,
        state: snapshot.generating ? 'generating' : 'idle',
        conversation_url: safeConversationUrl(snapshot.url),
        answer: snapshot.responses.at(-1) || null,
        response_count: snapshot.responses.length,
        model: snapshot.model,
        recovery: 'This reads the latest visible response only. Confirm it answers the pending prompt before treating that request as complete.',
      };
    }, { signal });
  }
}

export function errorResult(error) {
  if (error instanceof GeminiWebError) {
    return { ok: false, code: error.code, message: error.message, delivery: 'not_sent', ...error.details };
  }
  return { ok: false, code: 'browser_error', message: 'The browser operation failed. Inspect the dedicated browser before retrying.', delivery: 'not_sent' };
}
