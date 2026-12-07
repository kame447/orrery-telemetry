import { readFile, lstat } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';

export class GeminiWebError extends Error {
  constructor(code, message, details = {}) {
    super(message);
    this.code = code;
    this.details = details;
  }
}

export function cdpEndpoint(value) {
  let url;
  try { url = new URL(value); } catch {
    throw new GeminiWebError('configuration_required', 'Set ORRERY_GEMINI_WEB_CDP_URL to a dedicated browser loopback HTTP endpoint.');
  }
  if (url.protocol !== 'http:' || !['127.0.0.1', '[::1]', 'localhost'].includes(url.hostname)
      || !url.port || url.username || url.password || !['', '/'].includes(url.pathname)
      || url.search || url.hash) {
    throw new GeminiWebError('invalid_endpoint', 'The browser endpoint must be http://127.0.0.1:PORT (or localhost / [::1]), without credentials, paths, or query parameters.');
  }
  return url.origin;
}

export function conversationUrl(value) {
  if (typeof value !== 'string' || !/^https:\/\/gemini\.google\.com\/app\/[A-Za-z0-9_-]{8,128}$/.test(value)) {
    throw new GeminiWebError('invalid_conversation_url', 'Use an exact https://gemini.google.com/app/CONVERSATION_ID URL.');
  }
  return value;
}

export function isGeminiApp(value) {
  return value === 'https://gemini.google.com/app' || value === 'https://gemini.google.com/app/'
    || (typeof value === 'string' && /^https:\/\/gemini\.google\.com\/app\/[A-Za-z0-9_-]{8,128}$/.test(value));
}

export function safeConversationUrl(value) {
  try { return conversationUrl(value); } catch { return null; }
}

export async function configuration(env = process.env) {
  let endpoint, expectedWsPath;
  if (env.ORRERY_GEMINI_WEB_CDP_URL) {
    endpoint = cdpEndpoint(env.ORRERY_GEMINI_WEB_CDP_URL);
  } else if (env.ORRERY_GEMINI_WEB_CDP_FILE) {
    let lines;
    try {
      const info = await lstat(env.ORRERY_GEMINI_WEB_CDP_FILE);
      if (!info.isFile() || info.isSymbolicLink() || info.size > 1024
          || (process.getuid && info.uid !== process.getuid())) throw new Error('unsafe file');
      lines = (await readFile(env.ORRERY_GEMINI_WEB_CDP_FILE, 'utf8')).trim().split('\n');
    } catch {
      throw new GeminiWebError('browser_not_running', 'Open the dedicated browser with ~/.agentstack/integrations/gemini_web/run.sh browser, then retry this tool.');
    }
    if (lines.length !== 2 || !/^[1-9][0-9]{0,4}$/.test(lines[0]) || Number(lines[0]) > 65535
        || !/^\/devtools\/browser\/[A-Za-z0-9_-]+$/.test(lines[1])) {
      throw new GeminiWebError('invalid_browser_endpoint', 'The dedicated browser DevToolsActivePort file is malformed.');
    }
    endpoint = cdpEndpoint('http://127.0.0.1:' + lines[0]);
    expectedWsPath = lines[1];
  } else {
    throw new GeminiWebError('configuration_required', 'Configure ORRERY_GEMINI_WEB_CDP_FILE or a dedicated browser ORRERY_GEMINI_WEB_CDP_URL.');
  }
  return {
    endpoint, expectedWsPath,
    stateDir: env.ORRERY_GEMINI_WEB_STATE_DIR || join(homedir(), '.agentstack', 'gemini-web'),
  };
}
