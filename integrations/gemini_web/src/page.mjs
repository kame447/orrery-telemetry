import { setTimeout as pause } from 'node:timers/promises';
import { GeminiWebError, isGeminiApp, safeConversationUrl } from './config.mjs';

const EDITOR = '.ql-editor[contenteditable="true"][role="textbox"], rich-textarea [contenteditable="true"][role="textbox"]';
const SEND_NAME = /^(Send(?: message| prompt)?|送信|プロンプトを送信)$/i;
const STOP_NAME = /^(Stop(?: response| generating| generation)?|回答を停止|生成を停止)$/i;
const AUTH_NAME = /^(Sign in|Log in|ログイン)$/i;

export function throwIfCancelled(signal) {
  if (signal?.aborted) {
    const timeout = signal.reason?.name === 'TimeoutError';
    throw new GeminiWebError(timeout ? 'operation_timeout' : 'cancelled', timeout
      ? 'The operation deadline expired. Inspect any pending conversation before trying again.'
      : 'The operation was cancelled. No further Send action will be started.');
  }
}

export async function abortable(promise, signal) {
  throwIfCancelled(signal);
  if (!signal) return promise;
  let listener;
  const cancellation = new Promise((_, reject) => {
    listener = () => { try { throwIfCancelled(signal); } catch (error) { reject(error); } };
    signal.addEventListener('abort', listener, { once: true });
    if (signal.aborted) listener();
  });
  try { return await Promise.race([promise, cancellation]); } finally {
    signal.removeEventListener('abort', listener);
  }
}

async function delay(ms, signal) {
  throwIfCancelled(signal);
  try { await pause(ms, undefined, { signal }); } catch (error) {
    throwIfCancelled(signal);
    throw error;
  }
}

function editor(page) { return page.locator(EDITOR); }

async function visible(locator) {
  const count = await locator.count();
  for (let i = 0; i < Math.min(count, 12); i++) if (await locator.nth(i).isVisible()) return locator.nth(i);
  return null;
}

export function navigationGuard(initialUrl) {
  if (!isGeminiApp(initialUrl)) throw new GeminiWebError('unexpected_navigation', 'The tab is not an allowed Gemini app URL.');
  let pinned = safeConversationUrl(initialUrl);
  return {
    check(url, afterSend = false) {
      const conversation = safeConversationUrl(url);
      if (!isGeminiApp(url) || (pinned && conversation !== pinned)
          || (!pinned && conversation && !afterSend)) {
        throw new GeminiWebError('conversation_changed', 'The tab changed conversations. Inspect the requested conversation before continuing.');
      }
      if (!pinned && conversation) pinned = conversation;
    },
    conversationUrl() { return pinned; },
  };
}

export async function pageSnapshot(page) {
  const url = page.url();
  if (/^https:\/\/accounts\.google\.com\//.test(url)) return { url, blocked: 'login_required' };
  if (/\/sorry\/|captcha/i.test(url)) return { url, blocked: 'verification_required' };
  if (!isGeminiApp(url)) return { url, blocked: 'unexpected_navigation' };
  if (await visible(page.locator('iframe[src*="recaptcha"], iframe[src*="captcha"]'))) {
    return { url, blocked: 'verification_required' };
  }
  if (await visible(page.getByRole('link', { name: AUTH_NAME })) || await visible(page.getByRole('button', { name: AUTH_NAME }))) {
    return { url, blocked: 'login_required' };
  }
  const dialog = await visible(page.getByRole('dialog'));
  if (dialog) return { url, blocked: 'needs_user_action' };
  const notices = await page.locator('[role="alert"], .error-message, .snackbar, .snackbar-message, .limit-banner').allInnerTexts();
  const noticeText = notices.join('\n');
  if (/limit|quota|try again later|上限|制限に達|しばらくしてから/i.test(noticeText)) {
    return { url, blocked: 'usage_limit' };
  }
  if (noticeText.trim()) return { url, blocked: 'service_notice' };
  // Read the identity and paired query/response together. Historical content
  // becoming visible later must not count as the answer to a new request.
  const turns = await page.locator('.conversation-container').evaluateAll(containers => containers.map(container => {
    const query = container.querySelector(':scope > user-query');
    const response = container.querySelector(':scope > model-response');
    const lines = query ? [...query.querySelectorAll('.query-text-line')] : [];
    const answer = response?.querySelector('.model-response-text message-content .markdown-main-panel')
      || response?.querySelector('.model-response-text message-content')
      || response?.querySelector('.model-response-text');
    return {
      id: container.id,
      query: lines.map(line => line.innerText).join('\n').trim(),
      answer: answer?.innerText.trim() || '',
      complete: !!response?.querySelector('.response-footer.complete'),
    };
  }));
  const input = await visible(editor(page));
  const stop = await visible(page.getByRole('button', { name: STOP_NAME }));
  const send = await visible(page.getByRole('button', { name: SEND_NAME }));
  const mode = await visible(page.getByRole('button', { name: /モード選択|現在のモデル|Open mode picker|current model|Choose model/i }));
  const loading = await visible(page.locator('[role="progressbar"], .conversation-container[aria-busy="true"], .chat-history[aria-busy="true"]'));
  return {
    url: page.url(), turns, responses: turns.filter(turn => turn.answer).map(turn => turn.answer),
    generating: !!stop, loading: !!loading,
    input: !!input, draft: input ? (await input.innerText()).trim() : null,
    sendReady: !!send && await send.isEnabled(),
    model: mode ? (await mode.innerText()).trim() : null,
  };
}

const MESSAGES = {
  login_required: 'Sign in manually in the dedicated Gemini Web browser, then retry the status check.',
  verification_required: 'Google requires human verification. Complete it manually; this adapter does not bypass it.',
  unexpected_navigation: 'The tab left the allowed Gemini app URL. Inspect the dedicated browser.',
  needs_user_action: 'Gemini is showing a dialog. Resolve it manually in the dedicated browser.',
  usage_limit: 'Gemini reports a usage limit. Wait for its reset; this adapter does not change accounts or bypass limits.',
  service_notice: 'Gemini is showing a service notice. Inspect it in the dedicated browser before continuing.',
};

function checkBlocked(snapshot) {
  if (snapshot.blocked) throw new GeminiWebError(snapshot.blocked, MESSAGES[snapshot.blocked]);
}

export async function readySnapshot(page, {
  timeoutMs = 20000, pollMs = 200, settleMs = 500, signal, guard,
} = {}) {
  const duration = Math.min(timeoutMs, 20000);
  const end = Date.now() + duration;
  const deadline = AbortSignal.timeout(Math.max(1, duration));
  const waitSignal = signal ? AbortSignal.any([signal, deadline]) : deadline;
  let fingerprint, settledSince;
  try {
    do {
      throwIfCancelled(waitSignal);
      const snapshot = await abortable(pageSnapshot(page), waitSignal);
      checkBlocked(snapshot);
      guard?.check(snapshot.url);
      const current = JSON.stringify(snapshot.turns.map(turn => [turn.id, turn.query, turn.complete]));
      if (current !== fingerprint || snapshot.loading || !snapshot.input) {
        fingerprint = current;
        settledSince = Date.now();
      }
      if (snapshot.input && !snapshot.loading
          && (snapshot.generating || Date.now() - settledSince >= settleMs)) return snapshot;
      await delay(Math.min(pollMs, Math.max(0, end - Date.now())), waitSignal);
    } while (Date.now() < end);
  } catch (error) {
    throwIfCancelled(signal);
    if (!deadline.aborted) throw error;
  }
  throw new GeminiWebError('ui_unavailable', 'The Gemini input or conversation history did not become ready within 20 seconds. Its UI may still be loading or may have changed.');
}

export async function waitForResponse(page, baseline, prompt, {
  timeoutMs = 120000, pollMs = 500, stableMs = 1500, signal, guard,
} = {}) {
  const end = Date.now() + timeoutMs;
  const deadline = AbortSignal.timeout(Math.max(1, timeoutMs));
  const waitSignal = signal ? AbortSignal.any([signal, deadline]) : deadline;
  const previousIds = new Set(baseline.turns.map(turn => turn.id).filter(Boolean));
  const observedPending = new Set();
  let latest = '', stableSince = null;
  try {
    while (Date.now() < end) {
      throwIfCancelled(waitSignal);
      const snapshot = await abortable(pageSnapshot(page), waitSignal);
      checkBlocked(snapshot);
      guard?.check(snapshot.url, true);
      const candidates = snapshot.turns.filter(turn => turn.id && !previousIds.has(turn.id) && turn.query === prompt.trim());
      if (candidates.length > 1) {
        throw new GeminiWebError('ambiguous_response', 'More than one new turn matches this prompt. Inspect the conversation; do not resend automatically.');
      }
      const turn = candidates[0];
      if (turn && !turn.complete && snapshot.generating) observedPending.add(turn.id);
      const signature = turn ? JSON.stringify([turn.id, turn.answer]) : '';
      if (turn?.answer && turn.complete && observedPending.has(turn.id) && signature === latest && !snapshot.generating
          && !snapshot.loading && snapshot.input && !snapshot.draft) {
        if (stableSince === null) stableSince = Date.now();
        if (Date.now() - stableSince >= stableMs) {
          return { answer: turn.answer, turn_id: turn.id, model: snapshot.model,
            conversation_url: guard?.conversationUrl() || safeConversationUrl(snapshot.url) };
        }
      } else {
        stableSince = null;
      }
      latest = signature;
      await delay(Math.min(pollMs, Math.max(0, end - Date.now())), waitSignal);
    }
  } catch (error) {
    throwIfCancelled(signal);
    if (!deadline.aborted) throw error;
  }
  throw new GeminiWebError('response_timeout', 'A completed response paired with this prompt was not found. Use gemini_web_read or inspect the dedicated tab; do not resend.', {
    conversation_url: guard?.conversationUrl() || safeConversationUrl(page.url()),
  });
}

export async function askInPage(page, prompt, options = {}) {
  let attempted = false;
  const guard = navigationGuard(options.expectedUrl || page.url());
  const signal = options.signal;
  const normalizedPrompt = prompt.replace(/\r\n?/g, '\n');
  try {
    throwIfCancelled(signal);
    // Readiness has its own cap; the response budget starts only after Send.
    const initial = await readySnapshot(page, { ...options, timeoutMs: options.readyTimeoutMs ?? 20000, guard });
    if (initial.generating) throw new GeminiWebError('busy', 'This conversation is already generating a response. No request was sent.');
    if (initial.draft) throw new GeminiWebError('draft_present', 'The dedicated tab contains a draft. It was not overwritten or sent.');
    throwIfCancelled(signal);
    const input = await visible(editor(page));
    const inputHandle = await input?.elementHandle();
    if (!inputHandle) throw new GeminiWebError('ui_unavailable', 'The input changed before filling. No request was sent.');
    try {
      guard.check(page.url());
      throwIfCancelled(signal);
      await abortable(inputHandle.fill(normalizedPrompt, { timeout: 5000 }), signal);
    } finally { await inputHandle.dispose(); }
    throwIfCancelled(signal);
    const send = await visible(page.getByRole('button', { name: SEND_NAME }));
    const sendHandle = await send?.elementHandle();
    if (!sendHandle || !await sendHandle.isEnabled()) {
      await sendHandle?.dispose();
      throw new GeminiWebError('send_unavailable', 'The Send button is unavailable. The draft remains in the dedicated tab; no Send action was attempted.');
    }
    try {
      // Capture history immediately before Send, after delayed hydration while
      // filling. The readiness snapshot is never the submission baseline.
      const beforeSend = await abortable(pageSnapshot(page), signal);
      checkBlocked(beforeSend);
      guard.check(beforeSend.url);
      if (beforeSend.generating || beforeSend.loading || beforeSend.draft !== normalizedPrompt.trim()) {
        throw new GeminiWebError('draft_changed', 'The conversation or draft changed before submission. Inspect the dedicated tab; no Send action was attempted.');
      }
      // A document-bound handle cannot retarget a different page's Send button.
      let cancelPendingClick;
      try {
        guard.check(page.url());
        throwIfCancelled(signal);
        cancelPendingClick = () => { void page.close().catch(() => {}); };
        signal?.addEventListener('abort', cancelPendingClick, { once: true });
        attempted = true;
        await sendHandle.click({ timeout: 5000, noWaitAfter: true });
      } finally {
        if (cancelPendingClick) signal?.removeEventListener('abort', cancelPendingClick);
      }
      throwIfCancelled(signal);
      const result = await waitForResponse(page, beforeSend, normalizedPrompt, { ...options, guard });
      return { ok: true, delivery: 'response_received', ...result };
    } finally { await sendHandle.dispose().catch(() => {}); }
  } catch (error) {
    if (signal?.aborted) {
      try { throwIfCancelled(signal); } catch (cancelled) { error = cancelled; }
    } else if (!(error instanceof GeminiWebError)) {
      error = new GeminiWebError('browser_error', 'The browser operation failed. Inspect the dedicated tab before trying again.');
    }
    error.details = {
      ...error.details,
      delivery: attempted ? 'unknown_after_send' : 'not_sent',
      conversation_url: guard.conversationUrl(),
      recovery: attempted ? 'Use gemini_web_read or inspect the dedicated tab. Do not repeat gemini_web_ask automatically.' : 'Inspect the dedicated tab before submitting again.',
    };
    throw error;
  }
}
