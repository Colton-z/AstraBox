/** Build-only import and native configuration proof; no model or tool call. */
import assert from 'node:assert/strict';
import * as mcpClient from '@deepseek-ai/dsh-mcp-client';
import * as platform from './platform-mcp.mjs';

const { Config, inject } = mcpClient;

assert.equal(typeof platform.apply, 'function');
assert.deepEqual(platform.inject, inject);
const config = Config({
  serverName: 'astrabox_build_probe',
  transport: 'streamable-http',
  url: 'http://127.0.0.1:1/mcp',
  failOnStartupError: true,
  reconnect: { enabled: false },
});
assert.equal(config.transport, 'streamable-http');
assert.equal(config.failOnStartupError, true);
assert.equal(config.reconnect.enabled, false);

const previous = process.env.ASTRABOX_PLATFORM_MCP_SERVERS;
try {
  const mounted = [];
  process.env.ASTRABOX_PLATFORM_MCP_SERVERS = JSON.stringify([
    { name: 'a2a', url: 'http://127.0.0.1:1/a2a/mcp' },
    { name: 'artifacts', url: 'http://127.0.0.1:1/artifacts/mcp' },
  ]);
  await platform.apply({
    async plugin(plugin, serverConfig) {
      mounted.push({ plugin, serverConfig });
    },
  });
  assert.equal(mounted.length, 2);
  assert.deepEqual(
    mounted.map(({ plugin, serverConfig }) => ({
      samePlugin: plugin === mcpClient,
      serverName: serverConfig.serverName,
      transport: serverConfig.transport,
      url: serverConfig.url,
      failOnStartupError: serverConfig.failOnStartupError,
      reconnect: serverConfig.reconnect,
    })),
    [
      {
        samePlugin: true,
        serverName: 'a2a',
        transport: 'streamable-http',
        url: 'http://127.0.0.1:1/a2a/mcp',
        failOnStartupError: true,
        reconnect: { enabled: false },
      },
      {
        samePlugin: true,
        serverName: 'artifacts',
        transport: 'streamable-http',
        url: 'http://127.0.0.1:1/artifacts/mcp',
        failOnStartupError: true,
        reconnect: { enabled: false },
      },
    ],
  );
} finally {
  if (previous === undefined) delete process.env.ASTRABOX_PLATFORM_MCP_SERVERS;
  else process.env.ASTRABOX_PLATFORM_MCP_SERVERS = previous;
}
