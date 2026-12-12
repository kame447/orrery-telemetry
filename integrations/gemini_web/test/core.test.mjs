import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { cdpEndpoint, conversationUrl, configuration } from '../src/config.mjs';
import { withBrowserLock } from '../src/lock.mjs';
import { browserWebSocket } from '../src/adapter.mjs';
import { createServer } from 'node:http';

test('only explicit loopback CDP endpoints and Gemini conversation URLs are accepted', () => {
  for (const url of ['http://127.0.0.1:9223', 'http://localhost:9223/', 'http://[::1]:9223']) {
    assert.ok(cdpEndpoint(url).startsWith('http://'));
  }
  for (const url of ['https://127.0.0.1:9223', 'http://evil.test:9223', 'http://127.0.0.1:9223/x',
    'http://me:secret@127.0.0.1:9223', 'http://127.0.0.1:9223/?x=1', 'ws://127.0.0.1:9223']) {
    assert.throws(() => cdpEndpoint(url));
  }
  const valid = 'https://gemini.google.com/app/4a31eeab5b9a9d95';
  assert.equal(conversationUrl(valid), valid);
  for (const url of ['https://gemini.google.com/app', valid + '?x=1', valid + '#a',
    'https://gemini.google.com.evil.test/app/4a31eeab5b9a9d95', 'http://gemini.google.com/app/4a31eeab5b9a9d95',
    'https://me@genimi.google.com/app/4a31eeab5b9a9d95', 'https://gemini.google.com/app/../account']) {
    assert.throws(() => conversationUrl(url));
  }
});

test('DevToolsActivePort is lazily read and malformed data is rejected', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'orrery-gemini-config-'));
  try {
    const file = join(dir, 'DevToolsActivePort');
    const env = { ORRERY_GEMINI_WEB_CDP_FILE: file, ORRERY_GEMINI_WEB_STATE_DIR: dir };
    await assert.rejects(configuration(env), { code: 'browser_not_running' });
    await writeFile(file, '41234\n/devtools/browser/abc-def\n');
    assert.deepEqual(await configuration(env), { endpoint: 'http://127.0.0.1:41234', expectedWsPath: '/devtools/browser/abc-def', stateDir: dir });
    await writeFile(file, '41234\nws://evil.test/a\n');
    await assert.rejects(configuration(env), { code: 'invalid_browser_endpoint' });
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test('a different MCP process cannot enter an active browser lock', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'orrery-gemini-lock-'));
  const config = { stateDir: dir, endpoint: 'http://127.0.0.1:9223' };
  try {
    await withBrowserLock(config, async () => {
      const source = "import { withBrowserLock } from " + JSON.stringify(new URL('../src/lock.mjs', import.meta.url).href)
        + "; try { await withBrowserLock(" + JSON.stringify(config) + ", () => {}); process.exitCode=2; } catch(e) { console.log(e.code); }";
      const child = spawn(process.execPath, ['--input-type=module', '-e', source], { stdio: ['ignore', 'pipe', 'pipe'] });
      let output = '';
      child.stdout.on('data', data => { output += data; });
      const [code] = await once(child, 'exit');
      assert.equal(code, 0);
      assert.equal(output.trim(), 'busy');
    });
    assert.equal(await withBrowserLock(config, async () => 42), 42);
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test('only a verified dead lock owner is reclaimed; incomplete locks stay blocked', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'orrery-gemini-stale-'));
  const config = { stateDir: dir, endpoint: 'http://127.0.0.1:9223' };
  const lock = join(dir, 'browser-9223.lock');
  try {
    const child = spawn(process.execPath, ['-e', ''], { stdio: 'ignore' });
    await once(child, 'exit');
    await mkdir(lock, { mode: 0o700 });
    await writeFile(join(lock, 'owner.json'), JSON.stringify({ pid: child.pid, nonce: 'expired' }));
    assert.equal(await withBrowserLock(config, () => 'recovered'), 'recovered');
    await mkdir(lock, { mode: 0o700 });
    await assert.rejects(withBrowserLock(config, () => {}), { code: 'busy' });
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test('CDP discovery refuses remote websocket endpoints and stale port files', async () => {
  let endpoint;
  const http = createServer((req, res) => {
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({ webSocketDebuggerUrl: endpoint }));
  });
  await new Promise(resolve => http.listen(0, '127.0.0.1', resolve));
  const origin = 'http://127.0.0.1:' + http.address().port;
  try {
    endpoint = 'ws://evil.test:' + http.address().port + '/devtools/browser/test';
    await assert.rejects(browserWebSocket(origin), { code: 'invalid_browser_endpoint' });
    endpoint = 'ws://127.0.0.1:' + http.address().port + '/devtools/browser/test';
    await assert.rejects(browserWebSocket(origin, '/devtools/browser/stale'), { code: 'invalid_browser_endpoint' });
    assert.equal(await browserWebSocket(origin, '/devtools/browser/test'), endpoint);
  } finally { await new Promise(resolve => http.close(resolve)); }
});
