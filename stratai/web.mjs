// Strata 0.2.38's production host routes chat, tools and pictures through
// NativeControl. Only StratAI owns the engine; expose one already-verified instance.
import { registerHooks } from 'node:module';
import { createServer, request } from 'node:http';
import { randomBytes } from 'node:crypto';
import { writeFileSync } from 'node:fs';
import { once } from 'node:events';
import { createNativeControl as createControl } from './web-0.2.38/host/server/native-control.mjs';

const { model, apiModelId, label, context, vision, key } = JSON.parse(process.env.STRATAI_INSTANCE);
delete process.env.STRATAI_INSTANCE;
const endpoint = new URL(process.env.STRATA_SERVER_URL);
const localKey = randomBytes(32).toString('hex');

// The app expects a loopback worker, even for a model bound to a specific LAN IP.
// Keep the real key out of browser state, tool profiles and child environments.
const worker = createServer((req, res) => {
  const probe = req.method === 'GET' && ['/v1/status', '/v1/models'].includes(req.url);
  if (!probe && req.headers.authorization !== `Bearer ${localKey}`) {
    res.writeHead(401).end();
    return;
  }
  if (!/^\/(?:v1\/|health$)/.test(req.url)) {
    res.writeHead(404).end();
    return;
  }
  const headers = { 'content-type': 'application/json' };
  if (key) headers.authorization = `Bearer ${key}`;
  if (req.headers['content-length']) headers['content-length'] = req.headers['content-length'];
  const upstream = request(endpoint.origin + req.url, { method: req.method, headers }, response => {
    res.writeHead(response.statusCode, { 'content-type': response.headers['content-type'] ?? 'application/json' });
    response.on('error', () => res.destroy());
    response.pipe(res);
  });
  res.on('close', () => upstream.destroy());
  upstream.on('error', () => {
    if (!res.headersSent) res.writeHead(502);
    res.end();
  });
  req.pipe(upstream);
});
worker.listen(0, '127.0.0.1');
await once(worker, 'listening');
const port = worker.address().port;
process.env.STRATA_SERVER_URL = `http://127.0.0.1:${port}/v1`;

export function createNativeControl(options) {
  const control = createControl({ ...options, control: null });
  const instance = {
    id: model, model, apiModelId, label, context, vision, port,
    aliases: [], gpus: [], parallel: 1, status: 'ready', phase: 'idle',
    loadedAt: new Date().toISOString(), metrics: null, error: null,
  };
  const state = () => ({
    ...control.state(), available: true, checking: false, summary: 'Managed by StratAI',
    instances: [instance], defaultId: model,
  });
  const managed = () => { throw new Error('Manage local models in StratAI.'); };
  const resolveInstance = id => {
    if (id && id !== model && id !== apiModelId) return managed();
    return { ...instance, key: localKey, mcpServers: {} };
  };
  return {
    ...control, state, refresh: state, resolveInstance,
    readyInstances: () => [resolveInstance()], defaultInstanceId: () => model, hasLive: () => true,
    operation: managed, unload: managed, configure: managed, save: managed, setDefault: managed,
    saveAutoLoad: managed, setDownloadDirectory: managed, startModelsFolder: managed,
  };
}

const entry = new URL('./web-0.2.38/host/server/index.mjs', import.meta.url);
registerHooks({
  resolve(specifier, context, next) {
    if (context.parentURL === entry.href && specifier === './native-control.mjs') {
      return { url: import.meta.url, shortCircuit: true };
    }
    return next(specifier, context);
  },
});

// Finish evaluating this module before the host imports its adapter.
import(entry.href).then(async ({ server }) => {
  if (!server.listening) await once(server, 'listening');
  writeFileSync(process.env.STRATAI_READY, 'ready');
});
