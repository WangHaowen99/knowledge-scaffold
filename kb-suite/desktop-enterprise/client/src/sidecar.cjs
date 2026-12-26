'use strict';

/**
 * Middleware B: Local Enterprise Smart Router & Sidecar Proxy (127.0.0.1:<port>)
 *
 * Keeps the desktop shell aligned with WorkSwarm Web Enterprise UI (zero Swarm source patches):
 * 1. Enterprise identity, console, knowledge plugins, DA analyst, and MCP requests are routed
 *    to the central Web Enterprise server (`enterpriseUrl`, e.g. http://127.0.0.1:5299).
 * 2. Captures the signed-in employee's short-lived JWT from `/idp/v1/auth/token` and `/refresh`
 *    (and clears it on logout) in memory. The local knowledge tools call the enterprise
 *    knowledge plugin as the signed-in user without storing shared server keys on the PC.
 * 3. When a local Swarm engine (`localSwarmUrl`, e.g. http://127.0.0.1:5173) is configured and
 *    running in hybrid mode (`mode === 'hybrid'`), main-agent `/ws`, `/api/*`, `/gateway-api/*`,
 *    `/file-api/*`, and `/share-api/*` are routed to the local `workswarm.exe` so the main agent
 *    can read/write local files while still rendering the Web Enterprise frontend!
 *    When `mode === 'enterprise'` (or local Swarm is unavailable), all routes cleanly proxy to
 *    the central Web Enterprise server so the desktop works out of the box immediately.
 */

const http = require('node:http');
const https = require('node:https');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const { restoreTrust, tlsOptions, enterpriseRequest } = require('./desktopTls.cjs');
const WebSocket = require('ws');
const { randomBytes, createHash } = require('node:crypto');
const { URL } = require('node:url');
const offlinePage = readFileSync(path.join(__dirname, 'offline.html'));
const {
  desktopChoices, registerChoice, restoreCloudModelParams, PRIMARY_MODEL_ID,
} = require('./enterpriseModel.cjs');
const { createKnowledgeLookup, CONTEXT_PATH } = require('./enterpriseKnowledge.cjs');
const { KNOWLEDGE_TOOLS_PATH, handleKnowledgeTools } = require('./knowledgeTools.cjs');
const {
  workspaceRoute, connectWorkspaceRpc,
  connectRpc, isEnterpriseCapability, isModelWrite, reconcileSkills, reconcileConnectors,
  resolveExtensions, sanitizeCapabilityReply, SKILL_BRIDGE,
} = require('./enterpriseCapabilities.cjs');

const HOP_HEADERS = new Set([
  'connection',
  'keep-alive',
  'proxy-authenticate',
  'proxy-authorization',
  'te',
  'trailer',
  'transfer-encoding',
  'upgrade',
  'host',
]);

const ENTERPRISE_WS_METHODS = new Set([
  'team.quota.get',
  'team.list',
  'team.stop',
  'team.delete',
  'workspace.tree',
  'workspace.usage',
  'workspace.entries.delete',
  'workspace.preview',
]);
const LOCAL_TURN = new Set(['chat.send', 'chat.resume', 'chat.retry', 'chat.regenerate']);
// The bundled runtime adds this plugin to new sessions and checks it locally.
const LOCAL_MEMORY_PLUGIN = 'agent-memory-plugin';
const CLOUD_CONTEXT_PATH = '/api/v1/user-console/kb-suite/knowledge-context';
const MAX_CONTEXT_BYTES = 64 * 1024;
const CAPABILITY_HTTP = /^\/(?:models|model-groups|multimodal|skills|plugins|plugin-packages|agent-templates|agent-groups|extensions|mcp)(?:\/|$)/;

function isEnterpriseOnlyPath(pathname) {
  const apiPath = pathname.replace(/^\/(gateway-api|api)(?=\/)/, '');
  return (
    pathname === '/health' ||
    pathname === '/healthz' ||
    pathname === '/auth' ||
    pathname.startsWith('/auth/') ||
    pathname.startsWith('/idp/') ||
    pathname.startsWith('/manager-api/') ||
    pathname.startsWith('/api/v1/user-console/') ||
    pathname === '/api/application-plugins' ||
    pathname.startsWith('/api/application-plugins/') ||
    pathname === '/gateway-api/application-plugins' ||
    pathname.startsWith('/gateway-api/application-plugins/') ||
    pathname === '/ws/plugins/da-analyst' ||
    pathname.startsWith('/ws/plugins/') ||
    pathname === '/mcp' ||
    pathname.startsWith('/mcp/') ||
    (apiPath !== pathname && (/^\/(?:teams|workspace)(?:\/|$)/.test(apiPath) || CAPABILITY_HTTP.test(apiPath)))
  );
}

function isLocalSwarmRoute(pathname) {
  return (
    pathname === '/ws' ||
    pathname.startsWith('/ws/') ||
    pathname.startsWith('/api/') ||
    pathname.startsWith('/gateway-api/') ||
    pathname.startsWith('/file-api/') ||
    pathname.startsWith('/share-api/')
  );
}

function rewritePathForLocalSwarm(rawUrl) {
  if (rawUrl === '/gateway-api') return '/api';
  if (rawUrl.startsWith('/gateway-api/')) return '/api' + rawUrl.slice('/gateway-api'.length);
  return rawUrl;
}

function parseCookieHeader(cookieHeader) {
  const out = {};
  if (!cookieHeader) return out;
  for (const part of String(cookieHeader).split(';')) {
    const idx = part.indexOf('=');
    if (idx <= 0) continue;
    const key = part.slice(0, idx).trim();
    const val = part.slice(idx + 1).trim();
    if (key) {
      try {
        out[key] = decodeURIComponent(val);
      } catch {
        out[key] = val;
      }
    }
  }
  return out;
}

function createSidecarProxy(options) {
  let config = {
    enterpriseUrl: (options.enterpriseUrl || '').replace(/\/+$/, ''),
    localSwarmUrl: (options.localSwarmUrl || '').replace(/\/+$/, ''),
    mode: options.mode || 'auto', // 'auto' | 'hybrid' | 'enterprise'
  };

  let trust = restoreTrust(config.enterpriseUrl, options.deploymentTrust);
  let cachedAccessToken = '';
  let cachedUser = null;
  let activeRoute;
  let accountKey = '';
  let accountGeneration = 0;
  let authGeneration = 0;
  let capabilityRevision = 0;
  let capabilitySync = Promise.resolve();
  let runningSync;
  let choices = [];
  const cloudModels = new Map();
  const registrations = new Map();
  const registeredConnectors = new Set();
  let modelSecret = randomBytes(32).toString('hex');
  let workerScope;
  let needsRestart = false;
  let workerStartup;
  const workerRequests = new Set();
  const enterpriseSessions = new Map();
  const localStateRevisions = new Map();
  const knowledge = createKnowledgeLookup();
  let localSwarmAlive = false;
  const webSockets = new WebSocket.Server({ noServer: true });

  function nextLocalRevision(sessionId) {
    const next = (localStateRevisions.get(sessionId) || 0) + 1;
    localStateRevisions.set(sessionId, next);
    return next;
  }

  // Enterprise frontend (a3d90cc41+) drops chat.processing_status and runtime.snapshot
  // frames without a numeric revision, while bundled WorkSwarm 0.2.10 omits them.
  function stampLocalStateRevision(frame) {
    if (!frame || typeof frame !== 'object') return false;
    const isProcessing = (frame.type === 'event' && frame.event === 'chat.processing_status') ||
      frame.type === 'processing_status';
    if (isProcessing && frame.payload && typeof frame.payload === 'object' && !Array.isArray(frame.payload)) {
      const payload = frame.payload;
      const meta = payload.metadata && typeof payload.metadata === 'object' ? payload.metadata : null;
      if (typeof payload.runtime_state_revision === 'number' || typeof meta?.runtime_state_revision === 'number') {
        return false;
      }
      const sid = payload.session_id || payload.sessionId || frame.session_id;
      if (typeof sid !== 'string' || !sid || typeof payload.is_processing !== 'boolean') return false;
      payload.runtime_state_revision = nextLocalRevision(sid);
      return true;
    }
    if (frame.type === 'res' && frame.ok && frame.payload && typeof frame.payload === 'object' &&
        !Array.isArray(frame.payload)) {
      const runtime = frame.payload.runtime;
      if (runtime && typeof runtime === 'object' && !Array.isArray(runtime) &&
          typeof runtime.is_processing === 'boolean' && typeof runtime.revision !== 'number' &&
          runtime.recovery_pending !== true) {
        const sid = frame.payload.session_id || frame.payload.sessionId || runtime.session_id;
        if (typeof sid === 'string' && sid) {
          runtime.revision = nextLocalRevision(sid);
          return true;
        }
      }
    }
    return false;
  }

  function updateChoices(rawModels) {
    const valid = (Array.isArray(rawModels) ? rawModels : []).filter((model) => model?.model_name);
    const next = desktopChoices(valid);
    choices = next;
    cloudModels.clear();
    for (let i = 0; i < valid.length; i += 1) {
      cloudModels.set(next[i].model_id, {
        remoteModelId: valid[i].model_id || '',
        modelName: valid[i].model_name,
      });
    }
    return next;
  }

  function clearWorkspace() {
    activeRoute = undefined;
    for (const controller of workerRequests) controller.abort();
    choices = [];
    cloudModels.clear();
    registrations.clear();
    registeredConnectors.clear();
    accountGeneration += 1;
    enterpriseSessions.clear();
    localStateRevisions.clear();
    knowledge.clear();
  }

  function revokeWorker() {
    modelSecret = randomBytes(32).toString('hex');
    workerScope = undefined;
    needsRestart = false;
    workerStartup = undefined;
  }

  async function selectWorkspace(route) {
    const scope = JSON.stringify([route.cluster, route.query]);
    // Keep the binding across a temporary switch to cloud mode. The prestarted
    // worker may be reused, but its old callbacks must never follow a new scope.
    if (workerScope !== undefined && workerScope !== scope) {
      clearWorkspace();
      revokeWorker();
      needsRestart = Boolean(options.restartWorkspace);
    }
    workerScope = scope;
    const generation = accountGeneration;
    if (needsRestart) {
      const pending = workerStartup ??= options.restartWorkspace();
      let result;
      try {
        result = await pending;
      } finally {
        if (workerStartup === pending) workerStartup = undefined;
      }
      if (generation !== accountGeneration || !result?.started) {
        if (generation === accountGeneration && !result?.started) options.onWorkspaceRestartFailed?.(result);
        return false;
      }
      config.localSwarmUrl = result.url;
      needsRestart = false;
    }
    activeRoute = route;
    options.onWorkspaceReady?.();
    if (cachedAccessToken) void syncCapabilities().catch(() => {});
    return true;
  }

  function invalidateAccount() {
    clearWorkspace();
    revokeWorker();
    accountKey = '';
    authGeneration += 1;
    cachedAccessToken = '';
    cachedUser = null;
    options.onAccountCleared?.();
    for (const client of webSockets.clients) client.close(1008, 'Enterprise account changed');
  }

  function setAuth(token, user) {
    // This claim only detects account changes. The enterprise server validates the token.
    let subject = '';
    try { subject = JSON.parse(Buffer.from(token.split('.')[1], 'base64url')).sub; } catch {}
    const identity = subject || user?.user_id || createHash('sha256').update(token).digest('hex');
    if (accountKey && identity !== accountKey) invalidateAccount();
    const first = !cachedAccessToken;
    accountKey = identity;
    cachedAccessToken = token;
    cachedUser = user || cachedUser;
    if (first) options.onAuthenticated?.();
    if (first && activeRoute) void syncCapabilities().catch(() => {});
  }

  function syncCapabilities() {
    if (!options.builtinSkillsDir || !localSwarmAlive || config.mode !== 'hybrid') return Promise.resolve(null);
    if (!cachedAccessToken) return Promise.reject(new Error('请登录企业桌面端'));
    const generation = accountGeneration;
    const revision = capabilityRevision;
    if (runningSync?.generation === generation && runningSync.revision === revision) return runningSync.promise;
    const current = () => generation === accountGeneration && revision === capabilityRevision &&
      localSwarmAlive && config.mode === 'hybrid';
    const { enterpriseUrl, localSwarmUrl } = config;
    const route = activeRoute;
    if (!route) return Promise.resolve(null);
    const bearer = cachedAccessToken;
    const workerKey = modelSecret;
    const promise = capabilitySync.then(async () => {
      if (!current()) throw new Error('企业账号已变更');
      const address = server.address();
      const localOrigin = `http://127.0.0.1:${address.port}`;
      return connectWorkspaceRpc(enterpriseUrl, route, bearer, (remote) =>
        connectRpc(localSwarmUrl.replace(/^http/, 'ws') + '/ws', { Origin: localSwarmUrl }, async (local) => {
          const skills = await reconcileSkills(remote, local, options.builtinSkillsDir, current);
          const mcp = await reconcileConnectors(remote, local, registeredConnectors, localOrigin, workerKey, current);
          if (!current()) throw new Error('企业账号已变更');
          return { ...skills, ...mcp };
        }), trust);
    });
    capabilitySync = promise.catch(() => {});
    runningSync = { generation, revision, promise };
    void promise.finally(() => {
      if (runningSync?.promise === promise) runningSync = null;
    }).catch(() => {});
    return promise;
  }

  function setConfig(patch) {
    if (patch.enterpriseUrl !== undefined) {
      const url = String(patch.enterpriseUrl || '').trim().replace(/\/+$/, '');
      const nextTrust = patch.deploymentTrust !== undefined
        ? restoreTrust(url, patch.deploymentTrust)
        : (url === config.enterpriseUrl ? trust : null);
      if (url !== config.enterpriseUrl || trust?.der !== nextTrust?.der) {
        invalidateAccount();
      }
      config.enterpriseUrl = url;
      trust = nextTrust;
    }
    if (patch.localSwarmUrl !== undefined) {
      const url = String(patch.localSwarmUrl || '').trim().replace(/\/+$/, '');
      if (url !== config.localSwarmUrl) {
        accountGeneration += 1;
        knowledge.clear();
        registrations.clear();
        registeredConnectors.clear();
      }
      config.localSwarmUrl = url;
    }
    if (patch.mode !== undefined) {
      config.mode = patch.mode;
    }
  }

  function setLocalSwarmAlive(alive) {
    localSwarmAlive = Boolean(alive);
    if (!alive && (activeRoute || workerStartup)) clearWorkspace();
  }

  function getStatus() {
    return {
      ...config,
      localSwarmAlive,
      authenticated: Boolean(cachedAccessToken),
      user: cachedUser,
    };
  }

  function shouldRouteToLocalSwarm(pathname) {
    if (!config.localSwarmUrl || !localSwarmAlive) return false;
    if (config.mode === 'enterprise') return false;
    if (isEnterpriseOnlyPath(pathname)) return false;
    return isLocalSwarmRoute(pathname);
  }

  function buildUpstreamHeaders(reqHeaders, targetOrigin, extra = {}) {
    const out = {};
    for (const [key, value] of Object.entries(reqHeaders)) {
      if (value === undefined) continue;
      if (HOP_HEADERS.has(key.toLowerCase())) continue;
      out[key] = value;
    }
    const targetUrl = new URL(targetOrigin);
    out.host = targetUrl.host;
    for (const [key, value] of Object.entries(extra)) {
      if (value === undefined || value === null) delete out[key];
      else out[key] = value;
    }
    return out;
  }

  function maybeCaptureAuthFromCookies(reqHeaders) {
    const cookies = parseCookieHeader(reqHeaders.cookie);
    if (cookies.openjiuwen_user_access_token && !cachedAccessToken) setAuth(cookies.openjiuwen_user_access_token);
  }

  function proxyHttpRequest(
    req,
    res,
    targetOrigin,
    targetPath,
    { captureAuth = false, injectHybridFlag = false, workerRequest = false, modelRequest = false,
      contextReply, requestBody } = {},
  ) {
    const parsedTarget = new URL(targetOrigin);
    const transport = parsedTarget.protocol === 'https:' ? https : http;
    const generation = authGeneration;
    const workspaceNavigation = injectHybridFlag && req.headers['sec-fetch-dest'] === 'document';
    const extra = workerRequest ? { ...activeRoute.headers } : {};
    const controller = workerRequest ? new AbortController() : null;
    if (workerRequest) {
      if (!modelRequest && !extra.cookie) extra.cookie = null;
      extra.authorization = `Bearer ${cachedAccessToken}`;
    }
    if (captureAuth || injectHybridFlag || contextReply) {
      // Request uncompressed body so JSON capture or HTML flag injection works cleanly.
      extra['accept-encoding'] = 'identity';
    }

    const upstreamReq = transport.request(
      {
        ...tlsOptions(targetOrigin === config.enterpriseUrl ? trust : null, parsedTarget),
        signal: controller?.signal,
        protocol: parsedTarget.protocol,
        hostname: parsedTarget.hostname.replace(/^\[|\]$/g, ''),
        port: parsedTarget.port || (parsedTarget.protocol === 'https:' ? 443 : 80),
        method: req.method,
        path: targetPath,
        headers: modelRequest
          ? { ...extra, 'content-type': 'application/json', accept: 'application/json, text/event-stream' }
          : buildUpstreamHeaders(req.headers, targetOrigin, extra),
      },
      (upstreamRes) => {
        const resHeaders = { ...upstreamRes.headers };
        if (captureAuth || injectHybridFlag || contextReply) {
          const chunks = [];
          let bytes = 0;
          upstreamRes.on('error', () => {
            if (!res.headersSent) res.writeHead(502).end();
          });
          upstreamRes.on('data', (chunk) => {
            bytes += chunk.length;
            if (contextReply && bytes > 1024 * 1024) return upstreamRes.destroy(new Error('Invalid knowledge context'));
            chunks.push(chunk);
          });
          upstreamRes.on('end', () => {
            if ((captureAuth || contextReply) && generation !== authGeneration) {
              res.writeHead(401, { 'Cache-Control': 'no-store' }).end();
              return;
            }
            let raw = Buffer.concat(chunks);
            if (contextReply && upstreamRes.statusCode === 200) contextReply(raw);
            if (captureAuth && upstreamRes.statusCode >= 200 && upstreamRes.statusCode < 300) {
              try {
                const parsed = JSON.parse(raw.toString('utf-8'));
                if (parsed && typeof parsed.access_token === 'string' && parsed.access_token) {
                  const user = typeof parsed.user_id === 'string' ? {
                    user_id: parsed.user_id,
                    display_name: parsed.display_name || parsed.username || parsed.user_id,
                  } : null;
                  setAuth(parsed.access_token, user);
                }
              } catch {
                // ignore non-JSON responses
              }
            }
            if (captureAuth && targetPath.startsWith('/idp/v1/auth/logout')) {
              invalidateAccount();
              trust = null;
            }
            if (
              injectHybridFlag &&
              String(resHeaders['content-type'] || '').toLowerCase().includes('text/html')
            ) {
              const flag = Boolean(config.mode === 'hybrid' && localSwarmAlive);
              const html = raw.toString('utf-8').replace(
                '</head>',
                `<script>window.__WORKSWARM_HYBRID_LOCAL__=${flag};</script></head>`,
              );
              raw = Buffer.from(html, 'utf-8');
            }
            delete resHeaders['transfer-encoding'];
            resHeaders['content-length'] = String(raw.length);
            res.writeHead(upstreamRes.statusCode || 502, resHeaders);
            res.end(raw);
          });
          return;
        }
        res.writeHead(upstreamRes.statusCode || 502, resHeaders);
        upstreamRes.pipe(res);
      },
    );

    if (workerRequest) {
      workerRequests.add(controller);
      upstreamReq.once('close', () => workerRequests.delete(controller));
    }
    upstreamReq.on('error', (err) => {
      if (controller?.signal.aborted) {
        if (res.headersSent) res.destroy();
        else res.writeHead(401).end();
        return;
      }
      if (!res.headersSent) {
        if (workspaceNavigation) {
          res.writeHead(502, {
            'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store',
            'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
          });
          res.end(offlinePage);
          return;
        }
        res.writeHead(502, { 'Content-Type': 'application/json; charset=utf-8' });
        res.end(JSON.stringify({
          error: 'sidecar_upstream_unavailable',
          message: `无法连接上游服务 (${targetOrigin}): ${err.message}`,
        }));
      } else {
        res.end();
      }
    });
    if (workspaceNavigation) upstreamReq.setTimeout(15000, () => upstreamReq.destroy(new Error('连接超时')));
    if (contextReply) upstreamReq.setTimeout(10000, () => upstreamReq.destroy(new Error('知识库请求超时')));
    res.once('close', () => {
      if (!res.writableFinished) upstreamReq.destroy();
    });

    if (requestBody !== undefined) upstreamReq.end(requestBody);
    else req.pipe(upstreamReq);
  }

  function proxyKnowledgeContext(req, res) {
    // The composer sends the session ID in JSON, including on reload.
    const generation = accountGeneration;
    const chunks = [];
    let size = 0;
    req.on('data', chunk => {
      size += chunk.length;
      if (size <= MAX_CONTEXT_BYTES) chunks.push(chunk);
    });
    req.once('end', () => {
      if (res.destroyed) return;
      if (generation !== accountGeneration) return res.writeHead(409).end();
      if (size > MAX_CONTEXT_BYTES) return res.writeHead(413).end();
      const requestBody = Buffer.concat(chunks);
      let body;
      try { body = JSON.parse(requestBody); } catch { return res.writeHead(400).end(); }
      if (enterpriseSessions.has(body?.session_id)) {
        proxyHttpRequest(req, res, config.enterpriseUrl, CLOUD_CONTEXT_PATH, { requestBody });
        return;
      }
      proxyHttpRequest(req, res, config.enterpriseUrl, CONTEXT_PATH, {
        requestBody, contextReply: knowledge.observe(body, req.headers, res),
      });
    });
  }

  function isAllowedHost(req) {
    const addr = server.address();
    const port = typeof addr === 'object' && addr ? addr.port : 0;
    const host = String(req.headers.host || '').toLowerCase();
    return Boolean(port && (host === `127.0.0.1:${port}` || host === `localhost:${port}`));
  }

  function isAllowedOrigin(req) {
    const origin = req.headers.origin;
    if (!origin) return true;
    const addr = server.address();
    const port = typeof addr === 'object' && addr ? addr.port : 0;
    return Boolean(port && (origin === `http://127.0.0.1:${port}` || origin === `http://localhost:${port}`));
  }

  function isSameOriginBrowserRequest(req) {
    if (!isAllowedHost(req) || !isAllowedOrigin(req)) return false;
    const fetchSite = String(req.headers['sec-fetch-site'] || '').toLowerCase();
    if (fetchSite && fetchSite !== 'same-origin' && fetchSite !== 'none') return false;
    return true;
  }

  const server = http.createServer((req, res) => {
    if (!isSameOriginBrowserRequest(req)) {
      res.writeHead(403).end();
      return;
    }
    const rawUrl = req.url || '/';
    let parsedUrl;
    try {
      parsedUrl = new URL(rawUrl, 'http://127.0.0.1');
    } catch {
      res.writeHead(400).end();
      return;
    }
    const pathname = parsedUrl.pathname;

    if (pathname === '/__sidecar/login-bootstrap') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store',
        'Content-Security-Policy': "default-src 'none'" });
      res.end('<!doctype html><meta charset="utf-8"><title>WorkSwarm</title>');
      return;
    }
    // 1. Every request from a local worker must belong to the selected workspace.
    const knowledgeTool = pathname === KNOWLEDGE_TOOLS_PATH;
    const remoteMcp = pathname === '/mcp' || pathname.startsWith('/mcp/');
    if (knowledgeTool || remoteMcp || pathname === '/desktop/v1/chat/completions' || pathname === '/desktop/v1/skills' ||
        pathname.startsWith('/desktop/v1/connectors/')) {
      const workerReady = config.mode === 'hybrid' && localSwarmAlive && activeRoute && cachedAccessToken && config.enterpriseUrl;
      const validMethod = knowledgeTool || remoteMcp || req.method === 'POST';
      if (!workerReady || !validMethod || req.headers.authorization !== 'Bearer ' + modelSecret) {
        res.writeHead(401).end();
        return;
      }
      if (knowledgeTool) {
        const generation = accountGeneration;
        const controller = new AbortController();
        workerRequests.add(controller);
        res.once('close', () => {
          workerRequests.delete(controller);
          controller.abort();
        });
        void handleKnowledgeTools(req, res, (name, args) => knowledge.invoke(name, args, {
          origin: config.enterpriseUrl, token: cachedAccessToken, trust,
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
          current: () => generation === accountGeneration && localSwarmAlive && config.mode === 'hybrid',
        }));
        return;
      }
      proxyHttpRequest(req, res, config.enterpriseUrl, remoteMcp ? rawUrl : pathname,
        { workerRequest: true, modelRequest: !remoteMcp });
      return;
    }

    // Sidecar internal control / diagnostics endpoint
    if (pathname === '/__sidecar/status') {
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
      res.end(JSON.stringify(getStatus()));
      return;
    }

    maybeCaptureAuthFromCookies(req.headers);

    if (config.mode === 'hybrid' && localSwarmAlive && pathname === CLOUD_CONTEXT_PATH && req.method === 'POST') {
      if (!config.enterpriseUrl) {
        res.writeHead(503).end();
        return;
      }
      proxyKnowledgeContext(req, res);
      return;
    }

    // 2. Enterprise auth endpoints -> forward to central Enterprise and capture user JWT
    if (
      pathname === '/idp/v1/auth/token' ||
      pathname === '/idp/v1/auth/refresh' ||
      pathname === '/idp/v1/auth/logout' ||
      pathname === '/idp/v1/auth/me'
    ) {
      if (!config.enterpriseUrl) {
        res.writeHead(503).end();
        return;
      }
      proxyHttpRequest(req, res, config.enterpriseUrl, rawUrl, { captureAuth: true });
      return;
    }

    // 3. Hybrid routing: main-agent APIs -> local workswarm.exe when alive & enabled
    if (shouldRouteToLocalSwarm(pathname)) {
      if (needsRestart) {
        res.writeHead(503).end();
        return;
      }
      const localRequest = new URL(rawUrl, 'http://127.0.0.1');
      const remoteSession = enterpriseSessions.has(localRequest.searchParams.get('session_id'));
      if (remoteSession) {
        if (!config.enterpriseUrl) {
          res.writeHead(503).end();
          return;
        }
        proxyHttpRequest(req, res, config.enterpriseUrl, rawUrl);
      } else {
        delete req.headers.authorization;
        delete req.headers.cookie;
        localRequest.searchParams.delete('access_token');
        proxyHttpRequest(req, res, config.localSwarmUrl, rewritePathForLocalSwarm(localRequest.pathname + localRequest.search));
      }
      return;
    }

    if (!config.enterpriseUrl) {
      res.writeHead(503).end();
      return;
    }
    // 4. Default (Enterprise Web UI, plugins, knowledge RPC, manager console, etc.) -> central server
    const isSpaDocument =
      req.method === 'GET' &&
      !pathname.startsWith('/assets/') &&
      !pathname.startsWith('/api/') &&
      !pathname.startsWith('/gateway-api/') &&
      !pathname.startsWith('/file-api/') &&
      !pathname.startsWith('/share-api/');
    proxyHttpRequest(req, res, config.enterpriseUrl, rawUrl, { injectHybridFlag: isSpaDocument });
  });

  function connectWebSocket(rawUrl, reqHeaders, targetOrigin, local = false) {
    const requested = new URL(rawUrl, 'http://127.0.0.1');
    const url = new URL(targetOrigin);
    url.pathname = requested.pathname;
    url.search = requested.search;
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
    const headers = buildUpstreamHeaders(reqHeaders, targetOrigin, { origin: targetOrigin });
    for (const name of ['host', 'sec-websocket-key', 'sec-websocket-version', 'sec-websocket-protocol', 'sec-websocket-extensions']) {
      delete headers[name];
    }
    if (local) {
      delete headers.authorization;
      delete headers.cookie;
      url.searchParams.delete('access_token');
      url.searchParams.delete('auth_session');
    } else if (!headers.authorization && !headers.cookie && !url.searchParams.get('access_token') && cachedAccessToken) {
      headers.authorization = 'Bearer ' + cachedAccessToken;
    }
    const protocols = String(reqHeaders['sec-websocket-protocol'] || '').split(',').map((value) => value.trim()).filter(Boolean);
    return new WebSocket(url, protocols, { ...tlsOptions(local ? null : trust, url), headers, handshakeTimeout: 10000 });
  }

  function connectClient(client, req) {
    const rawUrl = req.url || '/ws';
    const { pathname, searchParams } = new URL(rawUrl, 'http://127.0.0.1');
    const toLocal = shouldRouteToLocalSwarm(pathname);
    const workspace = toLocal && pathname === '/ws';
    const route = workspace && workspaceRoute(req.headers.cookie, searchParams);
    const connectedGeneration = accountGeneration;
    const stale = () => workspace && connectedGeneration !== accountGeneration;
    const primary = connectWebSocket(rawUrl, req.headers, toLocal ? config.localSwarmUrl : config.enterpriseUrl, toLocal);
    let enterprise = null;
    const enterpriseRequests = new Map();
    const pendingLists = new Map();
    const pendingPrimary = [];
    const remoteStreams = new Map();
    const lifetime = new AbortController();
    const send = (message, binary = false) => {
      if (!stale() && client.readyState === WebSocket.OPEN) client.send(message, { binary });
    };
    const sendLocal = (data, binary = false) => {
      if (primary.readyState === WebSocket.OPEN) primary.send(data, { binary });
      else if (primary.readyState === WebSocket.CONNECTING) pendingPrimary.push([data, binary]);
    };
    const fail = (id, error, code = 'ENTERPRISE_CAPABILITY_UNAVAILABLE') => {
      send(JSON.stringify({ type: 'res', id, ok: false, error, code, payload: { error, code } }));
    };
    const expertFor = (params) => params.desktop_engine || params.agent_template_name ||
      params.runtime_agent_template_name || params.session_equipment?.agent_template_name ||
      params.agent_group_name || params.desktop_expert_group;

    function finishList(id) {
      if (stale()) return;
      const pair = pendingLists.get(id);
      if (!pair?.local || !pair.remote) return;
      clearTimeout(pair.timer);
      pendingLists.delete(id);
      const payload = pair.local.payload;
      if (pair.local.ok && Array.isArray(payload?.sessions)) {
        const remote = (pair.remote.payload?.sessions || []).filter((row) => {
          const expert = expertFor(row.session_runtime_binding || {}) || expertFor(row) ||
            row.session_runtime_binding?.provider_name;
          if (expert && row.session_id) enterpriseSessions.set(row.session_id, expert);
          return enterpriseSessions.has(row.session_id);
        });
        if (remote.length) {
          const byId = new Map([...payload.sessions, ...remote].map((s) => [s.session_id, s]));
          payload.sessions = [...byId.values()].sort((a, b) => String(b.updated_at || '').localeCompare(String(a.updated_at || '')));
          payload.total = Math.max(payload.total || 0, payload.sessions.length);
        }
      }
      send(JSON.stringify(pair.local));
    }
    primary.on('message', (data, binary) => {
      if (workspace && !binary) {
        let frame;
        try { frame = JSON.parse(data); } catch {}
        if (frame) {
          if (pendingLists.size && frame.type === 'res') {
            const pair = pendingLists.get(frame.id);
            if (pair) {
              pair.local = frame;
              finishList(frame.id);
              return;
            }
          }
          if (stampLocalStateRevision(frame)) {
            send(JSON.stringify(frame), false);
            return;
          }
        }
      }
      send(data, binary);
    });
    primary.once('open', () => {
      if (stale()) return primary.terminate();
      for (const [data, binary] of pendingPrimary) primary.send(data, { binary });
      pendingPrimary.length = 0;
    });
    primary.on('close', () => client.close());
    primary.on('error', () => client.close(1011, 'Upstream connection failed'));
    const stop = () => {
      lifetime.abort();
      for (const pair of pendingLists.values()) clearTimeout(pair.timer);
      pendingLists.clear();
      for (const request of enterpriseRequests.values()) clearTimeout(request.timer);
      enterpriseRequests.clear();
      for (const stream of remoteStreams.values()) clearTimeout(stream.timer);
      remoteStreams.clear();
      primary.terminate();
      enterprise?.terminate();
    };
    client.once('close', stop);
    client.once('error', stop);

    function sendEnterpriseRequest(frame) {
      if (!enterprise) {
        const target = new URL(rawUrl, 'http://127.0.0.1');
        for (const key of [...target.searchParams.keys()]) {
          if (!['user_id', 'group_id', 'bot_id', 'jiuwenclaw_id'].includes(key)) target.searchParams.delete(key);
        }
        enterprise = connectWebSocket(pathname + target.search, req.headers, config.enterpriseUrl);
        enterprise.on('message', (data, binary) => {
          if (binary || stale()) return;
          let reply;
          try { reply = JSON.parse(data); } catch { return; }
          const session = reply.session_id || reply.payload?.session_id || reply.payload?.sessionId ||
            reply.payload?.session?.session_id;
          const request = enterpriseRequests.get(reply.id);
          if (reply.type === 'res' && request) {
            clearTimeout(request.timer);
            enterpriseRequests.delete(reply.id);
            if (request.method === 'session.list') {
              const pair = pendingLists.get(reply.id);
              if (pair) { pair.remote = reply; finishList(reply.id); }
              return;
            }
            if (reply.ok && ['session.create', 'session.fork'].includes(request.method) && session) {
              enterpriseSessions.set(session, request.expert);
            }
            if (reply.ok && request.method === 'session.delete') enterpriseSessions.delete(request.session);
            if (reply.ok && isEnterpriseCapability(request.method)) {
              if (!request.dryRun && reply.payload?.success !== false &&
                  /\.(install|enable|disable|uninstall|toggle|connect|disconnect|import|delete|update|create)(?:_|$)/.test(request.method)) {
                capabilityRevision += 1;
                void syncCapabilities().catch(() => {});
              }
              const clean = sanitizeCapabilityReply(request.method, reply);
              if (request.method === 'models.list' && Array.isArray(clean.payload?.models)) {
                clean.payload.models = updateChoices(clean.payload.models);
              }
              send(JSON.stringify(clean));
            } else send(data);
          } else if (reply.type === 'event' && (enterpriseSessions.has(session) || request?.session || remoteStreams.has(reply.id))) {
            send(data);
            if (request && /^chat\./.test(request.method)) {
              clearTimeout(request.timer);
              enterpriseRequests.delete(reply.id);
            }
            if (['chat.final', 'chat.error'].includes(reply.event) && remoteStreams.has(reply.id)) {
              clearTimeout(remoteStreams.get(reply.id).timer);
              remoteStreams.delete(reply.id);
            }
          }
        });
        enterprise.once('open', () => {
          for (const request of enterpriseRequests.values()) {
            enterprise.send(request.message);
            delete request.message;
          }
        });
        enterprise.once('error', () => {});
        enterprise.once('close', () => {
          enterprise = null;
          for (const [id, request] of enterpriseRequests) {
            clearTimeout(request.timer);
            if (request.method === 'session.list') {
              const pair = pendingLists.get(id);
              if (pair) { pair.remote = {}; finishList(id); }
              continue;
            }
            fail(id, '企业服务暂时不可用');
          }
          enterpriseRequests.clear();
        });
      }
      const params = { ...frame.params };
      const expert = expertFor(params) || enterpriseSessions.get(params.session_id);
      delete params.desktop_engine;
      delete params.desktop_expert_group;
      for (const key of ['project_id', 'project_dir', 'cwd', 'trusted_dirs', 'api_base', 'api_key']) delete params[key];
      if (params.previous_session_id && !enterpriseSessions.has(params.previous_session_id)) {
        delete params.previous_session_id;
        delete params.previous_mode;
      }
      const dispatch = (outgoing) => {
        if (frame.method === 'session.selection.set' && !outgoing.model_selection) {
          // 0.2.10 models.list omits native model_id, so synthetic desktop IDs have no
          // remote model_selection to persist; chat.send carries the restored model_name.
          send(JSON.stringify({ type: 'res', id: frame.id, ok: true, payload: { success: true } }));
          return;
        }
        if (!enterprise) {
          fail(frame.id, '企业服务暂时不可用');
          return;
        }
        const message = JSON.stringify({ ...frame, params: outgoing });
        const request = { method: frame.method, session: outgoing.session_id, expert, dryRun: outgoing.dry_run === true };
        request.timer = setTimeout(() => {
          enterpriseRequests.delete(frame.id);
          if (frame.method !== 'session.list') fail(frame.id, '企业服务请求超时');
        }, 30000);
        enterpriseRequests.set(frame.id, request);
        if (LOCAL_TURN.has(frame.method)) {
          remoteStreams.set(frame.id, { timer: setTimeout(() => remoteStreams.delete(frame.id), 900000) });
        }
        if (enterprise.readyState === WebSocket.OPEN) enterprise.send(message);
        else request.message = message;
      };
      const restored = restoreCloudModelParams(params, cloudModels);
      if (restored.ok) {
        dispatch(restored.params);
        return;
      }
      if (!choices.length && cachedAccessToken && route) {
        const generation = accountGeneration;
        void connectWorkspaceRpc(config.enterpriseUrl, route, cachedAccessToken, (rpc) => rpc('models.list'), trust)
          .then((result) => {
            if (stale() || generation !== accountGeneration || client.readyState !== WebSocket.OPEN) return;
            if (result.ok) updateChoices(result.payload?.models);
            const retried = restoreCloudModelParams(params, cloudModels);
            if (!retried.ok) {
              fail(frame.id, '所选企业模型不可用，请刷新后重新选择。', 'MODEL_UNAVAILABLE');
              return;
            }
            dispatch(retried.params);
          }, () => {
            if (!stale() && client.readyState === WebSocket.OPEN) {
              fail(frame.id, '所选企业模型不可用，请刷新后重新选择。', 'MODEL_UNAVAILABLE');
            }
          });
        return;
      }
      fail(frame.id, '所选企业模型不可用，请刷新后重新选择。', 'MODEL_UNAVAILABLE');
    }

    async function forwardLocalModel(frame, params) {
      const generation = accountGeneration;
      const selection = params.model_selection;
      const requested = selection?.id || params.model_name;
      const localParams = { ...params };
      delete localParams.model_name;
      if (!requested || requested === PRIMARY_MODEL_ID || requested === 'enterprise-default') {
        // Leave an existing session's choice intact on turns with no override.
        if (requested || frame.method === 'session.create') {
          localParams.model_selection = { type: 'model', id: PRIMARY_MODEL_ID };
        }
      } else {
        try {
          if (!choices.length && cachedAccessToken) {
            const origin = config.enterpriseUrl;
            const result = await connectWorkspaceRpc(origin, route, cachedAccessToken, (rpc) => rpc('models.list'), trust);
            if (generation !== accountGeneration) return;
            if (result.ok) updateChoices(result.payload.models);
          }
          const matches = choices.filter((row) => selection
            ? selection.type === 'model' && row.model_id === requested
            : row.model_name === requested || row.model_id === requested);
          if (matches.length !== 1) throw new Error('Model unavailable');
          const id = matches[0].model_id;
          if (!registrations.has(id)) {
            const origin = config.localSwarmUrl;
            const task = connectRpc(origin.replace(/^http/, 'ws') + '/ws', { Origin: origin },
              (rpc) => registerChoice(rpc, id));
            registrations.set(id, task);
            void task.catch(() => { if (registrations.get(id) === task) registrations.delete(id); });
          }
          await registrations.get(id);
          localParams.model_selection = { type: 'model', id };
        } catch {
          fail(frame.id, '所选企业模型不可用，请刷新后重新选择。', 'MODEL_UNAVAILABLE');
          return;
        }
      }
      if (generation === accountGeneration && client.readyState === WebSocket.OPEN) {
        sendLocal(JSON.stringify({ ...frame, params: localParams }));
      }
    }

    async function forwardLocalTurn(frame, params, generation, signal, revision) {
      const current = () => generation === accountGeneration && client.readyState === WebSocket.OPEN &&
        localSwarmAlive && config.mode === 'hybrid';
      if (!current()) return;
      if (frame.method === 'chat.send') {
        try {
          await knowledge.prepare(params, {
            origin: config.enterpriseUrl, token: cachedAccessToken, trust,
            signal, current, content: frame.params?.content,
            route,
          });
        } catch {
          if (current()) fail(frame.id, '无法读取或检索所选知识库，请检查知识库选择和企业服务后重试。', 'KNOWLEDGE_UNAVAILABLE');
          return;
        }
      }
      if (!current()) return;
      if (revision !== undefined && revision !== capabilityRevision) {
        fail(frame.id, '企业技能或扩展配置已更新，请重新发送。');
        return;
      }
      await forwardLocalModel(frame, params);
    }

    async function sendLocalTurn(frame) {
      const current = accountGeneration;
      const params = { ...frame.params };
      if (!options.builtinSkillsDir || config.mode === 'auto') return forwardLocalModel(frame, params);
      if (!localSwarmAlive || config.mode !== 'hybrid') {
        fail(frame.id, '本地主 Agent 已停止，请重新打开任务。');
        return;
      }
      if (!cachedAccessToken) {
        fail(frame.id, '请重新登录企业桌面端。');
        return;
      }
      // The web client waits 15 seconds for chat.send. Include any catalog wait in the lookup budget.
      const signal = AbortSignal.any([lifetime.signal, AbortSignal.timeout(12000)]);
      const skills = Array.isArray(params.skills) ? params.skills : [];
      const plugins = Array.isArray(params.plugin_names) ? params.plugin_names : [];
      const enterprisePlugins = plugins.filter((name) => name !== LOCAL_MEMORY_PLUGIN);
      if (params.plugin_names !== undefined) {
        params.plugin_names = plugins.filter((name) => name === LOCAL_MEMORY_PLUGIN);
      }
      // Session restore may echo the two bridges added by this proxy.
      const connectors = (Array.isArray(params.mcp) ? params.mcp : [])
        .filter((name) => name !== 'kb-service' && name !== SKILL_BRIDGE);
      if (!skills.length && !enterprisePlugins.length && !connectors.length) {
        // Ordinary local file tasks must not wait for catalog reads or MCP probes.
        void syncCapabilities().catch(() => {});
        params.skills = [];
        params.mcp = ['kb-service'];
        if (registeredConnectors.has(SKILL_BRIDGE)) params.mcp.push(SKILL_BRIDGE);
        return forwardLocalTurn(frame, params, current, signal);
      }
      try {
        let revision;
        let capabilities;
        do {
          revision = capabilityRevision;
          try {
            capabilities = await syncCapabilities();
          } catch (error) {
            if (current !== accountGeneration || revision === capabilityRevision) throw error;
          }
        } while (current === accountGeneration && revision !== capabilityRevision);
        if (current !== accountGeneration || client.readyState !== WebSocket.OPEN) return;
        if (!capabilities) throw new Error('Enterprise capabilities unavailable');
        if (skills.some((name) => !capabilities.builtin.has(name) && !capabilities.hosted.has(name))) {
          fail(frame.id, '所选技能已停用或已移除，请刷新后重新选择。');
          return;
        }
        if (connectors.some((name) => !capabilities.connectors.has(name))) {
          fail(frame.id, '所选连接器不可用，请在企业端重新连接后重试。');
          return;
        }
        let extensions = { hosted: [], connectors: [] };
        if (enterprisePlugins.length) {
          try {
            extensions = await connectWorkspaceRpc(config.enterpriseUrl, route, cachedAccessToken,
              (rpc) => resolveExtensions(rpc, enterprisePlugins, capabilities.connectors), trust);
          } catch (error) {
            fail(frame.id, error.message);
            return;
          }
        }
        params.skills = skills.filter((name) => capabilities.builtin.has(name));
        const instructions = [
          ...skills.filter((name) => capabilities.hosted.has(name)).map((name) => ({ name })),
          ...extensions.hosted,
        ];
        if (instructions.length && typeof params.content === 'string') {
          params.content = '请先用企业技能工具读取以下技能，再处理任务。\n' +
            JSON.stringify(instructions) + '\n\n' + params.content;
        }
        params.mcp = [...new Set([...connectors, ...extensions.connectors, 'kb-service', SKILL_BRIDGE])];
        await forwardLocalTurn(frame, params, current, signal, revision);
      } catch {
        fail(frame.id, '无法同步企业技能或连接器，请检查登录和企业服务连接后重试。');
      }
    }

    client.on('message', (data, binary) => {
      if (stale()) return client.close(1008, 'Enterprise workspace changed');
      if (workspace && !binary) {
        let frame;
        try { frame = JSON.parse(data); } catch {}
        if (frame?.type === 'req' && typeof frame.id === 'string') {
          const params = frame.params || {};
          if (frame.method === 'session.delete') knowledge.drop(params.session_id);
          const expert = expertFor(params);
          if (isModelWrite(frame.method)) {
            fail(frame.id, '模型由企业管理平面配置。', 'FORBIDDEN');
            return;
          }
          // The sidebar loads ungrouped tasks as a virtual default project. Keep the
          // original local query and ask enterprise for expert sessions in the same mode.
          const defaultList = frame.method === 'project.get_sessions' &&
            (params.project_id === 'default' || params.project_id === 'default_code');
          const allSessions = frame.method === 'session.list' && !params.project_id;
          if ((allSessions || defaultList) && !params.project_dir) {
            const pair = {};
            pendingLists.set(frame.id, pair);
            pair.timer = setTimeout(() => {
              pair.remote = {};
              finishList(frame.id);
            }, 2500);
            sendEnterpriseRequest(defaultList ? {
              ...frame, method: 'session.list',
              params: { limit: params.limit, work_mode: params.work_mode || (params.project_id === 'default_code' ? 'code' : 'work') },
            } : frame);
          } else if (enterpriseSessions.has(params.session_id) ||
                     (frame.method === 'session.create' && expert) ||
                     isEnterpriseCapability(frame.method) || ENTERPRISE_WS_METHODS.has(frame.method)) {
            sendEnterpriseRequest(frame);
            return;
          } else if (LOCAL_TURN.has(frame.method)) {
            if (expert) {
              fail(frame.id, '请新建任务并选择该企业专家。');
              return;
            }
            void sendLocalTurn(frame);
            return;
          } else if (['session.create', 'session.selection.set'].includes(frame.method)) {
            const localParams = { ...params };
            if (enterpriseSessions.has(localParams.previous_session_id)) {
              delete localParams.previous_session_id;
              delete localParams.previous_mode;
            }
            void forwardLocalModel(frame, localParams);
            return;
          }
        }
      }
      sendLocal(data, binary);
    });
  }

  server.on('upgrade', async (req, socket, head) => {
    if (!isAllowedHost(req) || !isAllowedOrigin(req)) {
      socket.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n');
      return;
    }
    maybeCaptureAuthFromCookies(req.headers);
    try {
      const target = new URL(req.url || '/ws', 'http://127.0.0.1');
      if (shouldRouteToLocalSwarm(target.pathname)) {
        if (target.pathname === '/ws') {
          socket.once('error', () => socket.destroy());
          const ready = await selectWorkspace(workspaceRoute(req.headers.cookie, target.searchParams));
          if (!ready || socket.destroyed) return socket.destroy();
        } else if (needsRestart) return socket.destroy();
      }
    } catch {
      return socket.destroy();
    }
    webSockets.handleUpgrade(req, socket, head, (client) => {
      try { connectClient(client, req); } catch { client.close(1011, 'Upstream connection failed'); }
    });
  });

  return {
    server,
    start(port = 18999) {
      if (server.listening) {
        const addr = server.address();
        return Promise.resolve(typeof addr === 'object' && addr ? addr.port : port);
      }
      return new Promise((resolve, reject) => {
        server.once('error', reject);
        server.listen(port, '127.0.0.1', () => {
          server.removeListener('error', reject);
          const addr = server.address();
          resolve(typeof addr === 'object' && addr ? addr.port : port);
        });
      });
    },
    stop() {
      clearWorkspace();
      for (const client of webSockets.clients) client.terminate();
      if (!server.listening) return Promise.resolve();
      return new Promise((resolve) => server.close(() => resolve()));
    },
    setConfig,
    get workspaceReady() { return Boolean(localSwarmAlive && activeRoute); },
    get modelSecret() { return modelSecret; },
    setAuth,
    clearAuth() {
      trust = null;
      invalidateAccount();
    },
    setLocalSwarmAlive,
    getStatus,
    async requestHubPublishTicket(assetId = '') {
      const origin = config.enterpriseUrl;
      const token = cachedAccessToken;
      const currentTrust = trust;
      if (!origin || !token) return null;
      const body = assetId ? new URLSearchParams({ asset_id: assetId }).toString() : '';
      const response = await enterpriseRequest(currentTrust, origin + '/hub-sso/desktop-publish-ticket', {
        method: 'POST',
        headers: {
          Authorization: 'Bearer ' + token,
          'Content-Type': 'application/x-www-form-urlencoded',
        },
        body,
        signal: AbortSignal.timeout(8000),
      });
      if (!response.ok) return null;
      const payload = await response.json();
      return typeof payload?.ticket === 'string' ? payload.ticket : null;
    },
    _internal: { isEnterpriseOnlyPath, isLocalSwarmRoute, rewritePathForLocalSwarm },
  };
}

module.exports = {
  createSidecarProxy,
  isEnterpriseOnlyPath,
  isLocalSwarmRoute,
  rewritePathForLocalSwarm,
};
