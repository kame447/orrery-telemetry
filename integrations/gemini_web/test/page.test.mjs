import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { chromium } from 'playwright-core';
import { askInPage, pageSnapshot, navigationGuard, abortable } from '../src/page.mjs';

const endpoint = process.env.ORRERY_TEST_CDP_URL;
let browser;
before(async () => { if (endpoint) browser = await chromium.connectOverCDP(endpoint); });
after(async () => { if (browser) await browser.close(); });

const THREAD = 'https://gemini.google.com/app/4a31eeab5b9a9d95';
const OTHER = 'https://gemini.google.com/app/9876543210abcdef';
const FAST = { timeoutMs: 3000, pollMs: 20, stableMs: 80, settleMs: 50 };
const SHORT = { ...FAST, timeoutMs: 350 };

async function fixture(action, {
  draft = '', delay = 600, respond = true, notice = '', dialog = false, login = false, initialUrl = THREAD,
} = {}) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const html = '<meta charset="utf-8"><style>user-query,model-response,structured-content-container,message-content{display:block}</style>'
    + '<button aria-label="モード選択ツールを開く（現在のモデル: Hydrogen）">Hydrogen</button>'
    + '<div class="ql-editor" contenteditable="true" role="textbox">' + draft + '</div>'
    + '<button id="send" aria-label="プロンプトを送信">Send</button>'
    + '<button id="stop" aria-label="回答を停止" hidden>Stop</button>'
    + (notice ? '<div role="alert">' + notice + '</div>' : '')
    + (dialog ? '<div role="dialog">Feature Information</div>' : '')
    + (login ? '<a href="https://accounts.google.com/ServiceLogin">ログイン</a>' : '');
  await context.route('**/*', route => route.fulfill({ contentType: 'text/html; charset=utf-8', body: html }));
  await page.goto(initialUrl);
  await page.evaluate(({ respond, delay }) => {
    window.sends = 0;
    window.appendTurn = (id, query, answer, complete) => {
      const container = document.createElement('div');
      container.className = 'conversation-container';
      container.id = id;
      const user = document.createElement('user-query');
      for (const line of query.split('\n')) {
        const p = document.createElement('p');
        p.className = 'query-text-line';
        p.textContent = line;
        user.appendChild(p);
      }
      const model = document.createElement('model-response');
      model.innerHTML = '<structured-content-container class="model-response-text"><message-content><div class="markdown-main-panel"></div></message-content></structured-content-container><div class="response-footer"></div>';
      model.querySelector('.markdown-main-panel').textContent = answer;
      model.querySelector('.response-footer').classList.toggle('complete', complete);
      container.append(user, model);
      document.body.appendChild(container);
      return container;
    };
    window.appendTurn('history-turn-id', 'previous prompt', 'previous answer', true);
    document.querySelector('#send').onclick = () => {
      window.sends++;
      const prompt = document.querySelector('.ql-editor').innerText;
      document.querySelector('.ql-editor').innerText = '';
      window.onSend?.(prompt);
      if (respond) {
        document.querySelector('#stop').hidden = false;
        document.querySelector('#send').hidden = true;
        const turn = window.appendTurn('new-turn-id', prompt, 'partial', false);
        setTimeout(() => {
          turn.querySelector('.markdown-main-panel').innerText = 'new answer';
          turn.querySelector('.response-footer').classList.add('complete');
          document.querySelector('#stop').hidden = true;
          document.querySelector('#send').hidden = false;
        }, delay);
      }
    };
  }, { respond, delay });
  try { return await action(page); } finally { await context.close(); }
}

const browserTest = (name, fn) => test(name, { skip: !endpoint && 'Start scripts/test-browser.sh and set ORRERY_TEST_CDP_URL to run UI fixtures.' }, fn);

test('conversation identity is pinned and a new chat can acquire its ID only after Send', () => {
  const existing = navigationGuard(THREAD);
  existing.check(THREAD);
  assert.throws(() => existing.check(OTHER, true), { code: 'conversation_changed' });
  assert.equal(existing.conversationUrl(), THREAD);
  const fresh = navigationGuard('https://gemini.google.com/app');
  assert.throws(() => fresh.check(THREAD), { code: 'conversation_changed' });
  fresh.check(THREAD, true);
  fresh.check(THREAD, true);
  assert.throws(() => fresh.check(OTHER, true), { code: 'conversation_changed' });
  assert.throws(() => fresh.check('https://gemini.google.com/app', true), { code: 'conversation_changed' });
});

test('cancellation releases a pending read without waiting for its promise', async () => {
  const control = new AbortController();
  const pending = abortable(new Promise(() => {}), control.signal);
  control.abort();
  await assert.rejects(pending, { code: 'cancelled' });
});

browserTest('a new identified turn pairs the exact multiline prompt with its completed response', async () => {
  await fixture(async page => {
    const result = await askInPage(page, 'test prompt\nsecond line', FAST);
    assert.equal(result.ok, true);
    assert.equal(result.answer, 'new answer');
    assert.equal(result.turn_id, 'new-turn-id');
    assert.equal(result.model, 'Hydrogen');
    assert.equal(result.delivery, 'response_received');
    assert.equal(await page.evaluate(() => window.sends), 1);
  });
});

browserTest('a previous response is never reported as the new answer after timeout', async () => {
  await fixture(async page => {
    await assert.rejects(askInPage(page, 'test prompt', SHORT), error => {
      assert.equal(error.code, 'response_timeout');
      assert.equal(error.details.delivery, 'unknown_after_send');
      assert.equal(error.details.conversation_url, THREAD);
      return true;
    });
    assert.equal(await page.evaluate(() => window.sends), 1);
  }, { respond: false });
});

browserTest('a long generation is not mistaken for a completed stable partial answer', async () => {
  await fixture(async page => {
    await assert.rejects(askInPage(page, 'test prompt', SHORT), { code: 'response_timeout' });
    assert.equal(await page.evaluate(() => window.sends), 1);
  }, { delay: 2000 });
});

browserTest('a matching old turn hydrated during fill is included in the immediate Send baseline', async () => {
  await fixture(async page => {
    await page.evaluate(() => {
      document.querySelector('.ql-editor').addEventListener('input', () => {
        window.appendTurn('hydrated-history-id', 'test prompt', 'old matching answer', true);
      }, { once: true });
    });
    await assert.rejects(askInPage(page, 'test prompt', SHORT), { code: 'response_timeout' });
    assert.equal(await page.evaluate(() => window.sends), 1);
  }, { respond: false });
});

browserTest('an old identified turn gaining its response after Send cannot complete the new request', async () => {
  await fixture(async page => {
    await page.evaluate(() => {
      const old = document.querySelector('#history-turn-id');
      old.querySelector('.query-text-line').innerText = 'test prompt';
      old.querySelector('.markdown-main-panel').innerText = '';
      old.querySelector('.response-footer').classList.remove('complete');
      window.onSend = () => setTimeout(() => {
        old.querySelector('.markdown-main-panel').innerText = 'late historical answer';
        old.querySelector('.response-footer').classList.add('complete');
      }, 60);
    });
    await assert.rejects(askInPage(page, 'test prompt', SHORT), { code: 'response_timeout' });
  }, { respond: false });
});

browserTest('a newly hydrated turn for another prompt is not treated as this request answer', async () => {
  await fixture(async page => {
    await page.evaluate(() => {
      window.onSend = () => window.appendTurn('late-history-id', 'another prompt', 'unrelated answer', true);
    });
    await assert.rejects(askInPage(page, 'test prompt', SHORT), { code: 'response_timeout' });
  }, { respond: false });
});

browserTest('a completed late historical turn with the same repeated prompt is not a new answer', async () => {
  await fixture(async page => {
    await page.evaluate(() => {
      window.onSend = prompt => window.appendTurn('late-matching-history-id', prompt, 'old repeated answer', true);
    });
    await assert.rejects(askInPage(page, '続けて', SHORT), { code: 'response_timeout' });
    assert.equal(await page.evaluate(() => window.sends), 1);
  }, { respond: false });
});

browserTest('a stable answer without its response completion marker is not complete', async () => {
  await fixture(async page => {
    await page.evaluate(() => {
      window.onSend = prompt => window.appendTurn('incomplete-turn-id', prompt, 'partial stable answer', false);
    });
    await assert.rejects(askInPage(page, 'test prompt', SHORT), { code: 'response_timeout' });
  }, { respond: false });
});

browserTest('a pre-existing draft is preserved without clicking Send', async () => {
  await fixture(async page => {
    await assert.rejects(askInPage(page, 'replacement', FAST), { code: 'draft_present' });
    assert.equal(await page.locator('.ql-editor').innerText(), 'keep this draft');
    assert.equal(await page.evaluate(() => window.sends), 0);
  }, { draft: 'keep this draft' });
});

browserTest('login, quota and feature-consent UI stop without sending', async () => {
  for (const [options, code] of [
    [{ login: true }, 'login_required'],
    [{ notice: '利用上限に達しました' }, 'usage_limit'],
    [{ dialog: true }, 'needs_user_action'],
  ]) {
    await fixture(async page => {
      assert.equal((await pageSnapshot(page)).blocked, code);
      await assert.rejects(askInPage(page, 'test', FAST), { code });
      assert.equal(await page.evaluate(() => window.sends), 0);
    }, options);
  }
});

browserTest('changing to another conversation after Send returns uncertainty for the requested URL', async () => {
  await fixture(async page => {
    await page.evaluate(url => { window.onSend = () => history.pushState({}, '', url); }, OTHER);
    await assert.rejects(askInPage(page, 'test prompt', FAST), error => {
      assert.equal(error.code, 'conversation_changed');
      assert.equal(error.details.delivery, 'unknown_after_send');
      assert.equal(error.details.conversation_url, THREAD);
      return true;
    });
    assert.equal(await page.evaluate(() => window.sends), 1);
  });
});

browserTest('a new chat accepts its first conversation URL after Send', async () => {
  await fixture(async page => {
    await page.evaluate(url => { window.onSend = () => history.pushState({}, '', url); }, THREAD);
    const result = await askInPage(page, 'test prompt', FAST);
    assert.equal(result.conversation_url, THREAD);
  }, { initialUrl: 'https://gemini.google.com/app' });
});

browserTest('cancellation before filling leaves the editor and Send untouched', async () => {
  await fixture(async page => {
    const control = new AbortController();
    control.abort();
    await assert.rejects(askInPage(page, 'test prompt', { ...FAST, signal: control.signal }), error => {
      assert.equal(error.code, 'cancelled');
      assert.equal(error.details.delivery, 'not_sent');
      return true;
    });
    assert.equal(await page.locator('.ql-editor').innerText(), '');
    assert.equal(await page.evaluate(() => window.sends), 0);
  });
});

browserTest('cancellation after filling and before Send never submits the draft', async () => {
  await fixture(async page => {
    const control = new AbortController();
    await page.exposeFunction('cancelBeforeSend', () => control.abort());
    await page.evaluate(() => {
      document.querySelector('.ql-editor').addEventListener('input', () => window.cancelBeforeSend(), { once: true });
    });
    await assert.rejects(askInPage(page, 'test prompt', { ...FAST, signal: control.signal }), error => {
      assert.equal(error.code, 'cancelled');
      assert.equal(error.details.delivery, 'not_sent');
      return true;
    });
    assert.equal(await page.evaluate(() => window.sends), 0);
  });
});

browserTest('cancellation during response waiting remains unknown_after_send without retrying', async () => {
  await fixture(async page => {
    const control = new AbortController();
    await page.exposeFunction('cancelResponseWait', () => setTimeout(() => control.abort(), 80));
    await page.evaluate(() => { window.onSend = () => window.cancelResponseWait(); });
    await assert.rejects(askInPage(page, 'test prompt', { ...FAST, signal: control.signal }), error => {
      assert.equal(error.code, 'cancelled');
      assert.equal(error.details.delivery, 'unknown_after_send');
      return true;
    });
    assert.equal(await page.evaluate(() => window.sends), 1);
  }, { respond: false });
});

browserTest('a browser error after the click stays uncertain and does not resend', async () => {
  await fixture(async page => {
    await page.evaluate(() => {
      window.onSend = () => { location.href = 'https://accounts.google.com/ServiceLogin'; };
    });
    await assert.rejects(askInPage(page, 'test', FAST), error => {
      assert.equal(error.details.delivery, 'unknown_after_send');
      return true;
    });
  }, { respond: false });
});
