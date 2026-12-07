import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';

test('stdio MCP initializes and lists tools without a running browser', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'orrery-gemini-mcp-'));
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [fileURLToPath(new URL('../src/server.mjs', import.meta.url))],
    env: { ORRERY_GEMINI_WEB_CDP_FILE: join(dir, 'missing'), ORRERY_GEMINI_WEB_STATE_DIR: dir },
    stderr: 'pipe',
  });
  const client = new Client({ name: 'orrery-test', version: '1.0.0' });
  try {
    await client.connect(transport);
    const { tools } = await client.listTools();
    assert.deepEqual(tools.map(t => t.name).sort(), ['gemini_web_ask', 'gemini_web_read', 'gemini_web_status']);
    assert.equal(tools.find(t => t.name === 'gemini_web_ask').annotations.idempotentHint, false);
    const result = await client.callTool({ name: 'gemini_web_status', arguments: {} });
    assert.equal(result.isError, true);
    assert.equal(JSON.parse(result.content[0].text).code, 'browser_not_running');
  } finally {
    await client.close();
    await rm(dir, { recursive: true, force: true });
  }
});
