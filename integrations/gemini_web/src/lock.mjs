import { mkdir, readFile, writeFile, lstat, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { GeminiWebError } from './config.mjs';

function alive(pid) {
  if (!Number.isSafeInteger(pid) || pid < 1) return true;
  try { process.kill(pid, 0); return true; } catch (error) { return error.code !== 'ESRCH'; }
}

const busy = () => new GeminiWebError('busy', 'Another Gemini Web operation owns this browser, or an interrupted acquisition needs inspection. No request was sent.');

export async function withBrowserLock(config, action) {
  await mkdir(config.stateDir, { recursive: true, mode: 0o700 });
  const state = await lstat(config.stateDir);
  if (!state.isDirectory() || state.isSymbolicLink() || (state.mode & 0o077)
      || (process.getuid && state.uid !== process.getuid())) {
    throw new GeminiWebError('unsafe_state_directory', 'The Gemini Web state directory must be owned by this user and have mode 0700.');
  }
  const lock = join(config.stateDir, 'browser-' + new URL(config.endpoint).port + '.lock');
  const guard = lock + '.acquire';
  const nonce = randomUUID();
  // Every acquisition, including stale-owner recovery, must hold this guard.
  // A crash during this very short section requires manual inspection; trying
  // to reclaim the guard itself would recreate the concurrent-unlink race.
  try { await mkdir(guard, { mode: 0o700 }); } catch (error) {
    if (error.code === 'EEXIST') throw busy();
    throw error;
  }
  try {
    await writeFile(join(guard, 'owner.json'), JSON.stringify({ pid: process.pid, nonce }), { flag: 'wx', mode: 0o600 });
    let exists = true;
    let info;
    try { info = await lstat(lock); } catch (error) {
      if (error.code !== 'ENOENT') throw error;
      exists = false;
    }
    if (exists) {
      let owner;
      try { owner = JSON.parse(await readFile(join(lock, 'owner.json'), 'utf8')); } catch { throw busy(); }
      if (!info.isDirectory() || info.isSymbolicLink() || alive(owner.pid)) throw busy();
      // No other acquirer can replace this dead owner's directory while the
      // guard is held. A reused live PID conservatively remains blocked.
      await rm(lock, { recursive: true });
    }
    await mkdir(lock, { mode: 0o700 });
    await writeFile(join(lock, 'owner.json'), JSON.stringify({ pid: process.pid, nonce }), { flag: 'wx', mode: 0o600 });
  } finally {
    await rm(guard, { recursive: true });
  }
  try { return await action(); } finally {
    try {
      const owner = JSON.parse(await readFile(join(lock, 'owner.json'), 'utf8'));
      if (owner.nonce === nonce && owner.pid === process.pid) await rm(lock, { recursive: true });
    } catch (error) {
      if (error.code !== 'ENOENT') process.stderr.write('Gemini Web: could not release browser lock.\n');
    }
  }
}
