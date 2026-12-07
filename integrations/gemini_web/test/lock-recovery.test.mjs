import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, writeFile, readFile, lstat, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { withBrowserLock } from '../src/lock.mjs';

test('an interrupted acquisition guard is preserved for manual inspection', async () => {
  const stateDir = await mkdtemp(join(tmpdir(), 'gemini-guard-'));
  const guard = join(stateDir, 'browser-9223.lock.acquire');
  try {
    await mkdir(guard, { mode: 0o700 });
    await assert.rejects(withBrowserLock({ stateDir, endpoint: 'http://127.0.0.1:9223' }, () => {}), { code: 'busy' });
    assert.equal((await lstat(guard)).isDirectory(), true);
  } finally { await rm(stateDir, { recursive: true, force: true }); }
});

test('concurrent dead-owner recovery never admits overlapping browser operations', async () => {
  const stateDir = await mkdtemp(join(tmpdir(), 'gemini-reclaim-'));
  const events = join(stateDir, 'events');
  const config = { stateDir, endpoint: 'http://127.0.0.1:9223' };
  const children = [];
  try {
    const dead = spawn(process.execPath, ['-e', ''], { stdio: 'ignore' });
    await once(dead, 'exit');
    const lock = join(stateDir, 'browser-9223.lock');
    await mkdir(lock, { mode: 0o700 });
    await writeFile(join(lock, 'owner.json'), JSON.stringify({ pid: dead.pid, nonce: 'expired' }));
    const source = `
      import { withBrowserLock } from ${JSON.stringify(new URL('../src/lock.mjs', import.meta.url).href)};
      import { appendFile } from 'node:fs/promises';
      import { setTimeout } from 'node:timers/promises';
      process.on('message', async () => {
        try {
          await withBrowserLock(${JSON.stringify(config)}, async () => {
            await appendFile(${JSON.stringify(events)}, 'start\\n');
            await setTimeout(100);
            await appendFile(${JSON.stringify(events)}, 'end\\n');
          });
        } catch (error) { if (error.code !== 'busy') process.exitCode = 1; }
        process.disconnect();
      });
      process.send('ready');
    `;
    for (let i = 0; i < 6; i++) {
      children.push(spawn(process.execPath, ['--input-type=module', '-e', source], { stdio: ['ignore', 'ignore', 'inherit', 'ipc'] }));
    }
    await Promise.all(children.map(child => once(child, 'message')));
    const completions = children.map(child => once(child, 'exit'));
    for (const child of children) child.send('go');
    assert.ok((await Promise.all(completions)).every(([code]) => code === 0));
    let active = 0;
    const lines = (await readFile(events, 'utf8')).trim().split('\n');
    assert.ok(lines.length >= 2);
    for (const event of lines) {
      active += event === 'start' ? 1 : -1;
      assert.ok(active >= 0 && active <= 1, 'browser operations overlapped during stale-lock recovery');
    }
    assert.equal(active, 0);
  } finally {
    for (const child of children) if (child.exitCode === null) child.kill();
    await rm(stateDir, { recursive: true, force: true });
  }
});
