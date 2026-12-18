'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const WebSocket = require('ws');
const { tlsOptions } = require('./desktopTls.cjs');
const yaml = require('js-yaml');

const NAME = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/;
const CAPABILITIES = /^(skills|plugins|plugin_packages|agent_templates|agent_groups|extensions|mcp|mcp_app|models|model_groups|multimodal)\./;
const READ_ONLY_MODELS = new Set(['models.list', 'models.get', 'model_groups.list', 'multimodal.models.list']);
const SKILL_BRIDGE = 'enterprise-skills';

// Match the native user backend's instance selector and the Gateway's Agent scope.
// Only the routing fields belong on a new RPC connection.
function workspaceRoute(cookie, query) {
  const cluster = /(?:^|;\s*)(?:cluster_id|jiuwenclaw_id)=([A-Za-z0-9._:-]{1,64})(?:;|$)/.exec(cookie || '')?.[1]
    || (query.get('jiuwenclaw_id') && /^[A-Za-z0-9._:-]{1,64}$/.test(query.get('jiuwenclaw_id')) ? query.get('jiuwenclaw_id') : undefined);
  const headers = cluster ? { cookie: 'cluster_id=' + cluster, 'x-cluster-id': cluster } : {};
  const scope = new URLSearchParams();
  for (const field of ['user_id', 'group_id', 'bot_id']) {
    const value = query.get(field);
    if (value && /^[\x21-\x7e]{1,256}$/.test(value)) {
      scope.set(field, value);
      headers['x-' + field.replace('_', '-')] = value;
    }
  }
  return { cluster, headers, query: scope.toString() };
}

function connectWorkspaceRpc(origin, route, token, task, trust) {
  const url = new URL('/ws', origin);
  url.protocol = origin.startsWith('https:') ? 'wss:' : 'ws:';
  url.search = route.query;
  const headers = { Origin: origin, Authorization: 'Bearer ' + token };
  if (route.cluster) headers.cookie = route.headers.cookie;
  return connectRpc(url.href, headers, task, trust);
}

function connectRpc(url, headers, task, trust = null) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(url, { ...tlsOptions(trust, url), headers, handshakeTimeout: 8000, maxPayload: 8 * 1024 * 1024 });
    const pending = new Map();
    const finish = (err, result) => {
      clearTimeout(timer);
      ws.terminate();
      for (const call of pending.values()) call.reject(err || new Error('RPC closed'));
      pending.clear();
      if (err) reject(err);
      else resolve(result);
    };
    const timer = setTimeout(() => finish(new Error('Capability synchronization timed out')), 45000);
    ws.on('message', (data) => {
      let frame;
      try { frame = JSON.parse(data); } catch { return; }
      if (frame.type !== 'res') return;
      const call = pending.get(frame.id);
      if (!call) return;
      pending.delete(frame.id);
      call.resolve(frame);
    });
    ws.on('error', () => finish(new Error('Capability service unavailable')));
    ws.on('close', () => finish(new Error('Capability service disconnected')));
    ws.once('open', () => {
      const rpc = async (method, params = {}) => {
        if (ws.readyState !== WebSocket.OPEN) throw new Error('Capability service unavailable');
        const id = randomUUID();
        return new Promise((resolveCall, rejectCall) => {
          pending.set(id, { resolve: resolveCall, reject: rejectCall });
          ws.send(JSON.stringify({ type: 'req', id, method, params }), (err) => {
            if (err) finish(err);
          });
        });
      };
      Promise.resolve().then(() => task(rpc)).then((value) => finish(null, value), finish);
    });
  });
}

function requireSuccess(frame) {
  if (!frame.ok || frame.payload?.success === false) throw new Error('Capability request failed');
  return frame.payload || {};
}

function nameSet(rows) {
  return new Set(rows.filter((row) => row.installed && row.enabled && NAME.test(row.name)).map((row) => row.name));
}

function bundledSkillVersion(builtinDir, name) {
  if (!builtinDir) return null;
  try {
    const text = fs.readFileSync(path.join(builtinDir, name, 'SKILL.md'), 'utf8');
    const frontmatter = /^---\r?\n([\s\S]*?)\r?\n---/.exec(text);
    const metadata = frontmatter ? yaml.load(frontmatter[1]) : {};
    return String(metadata?.version ?? metadata?.metadata?.version ?? '1.0.0');
  } catch {
    return null;
  }
}

async function reconcileSkills(remote, local, builtinDir, isCurrent) {
  const [server, desktop] = await Promise.all([
    remote('skills.list', { with_installed: true }).then(requireSuccess),
    local('skills.list', { with_installed: true }).then(requireSuccess),
  ]);
  if (!Array.isArray(server.skills) || !Array.isArray(desktop.skills)) throw new Error('Invalid skill catalog');
  const available = nameSet(server.skills);
  const localByName = new Map(desktop.skills.filter((row) => row.installed).map((row) => [row.name, row]));
  const builtin = new Set();
  const hosted = new Set();

  for (const row of server.skills) {
    if (!available.has(row.name)) continue;
    // Only auto-install skills shipped with the Windows runtime.
    if (row.source === 'builtin' && bundledSkillVersion(builtinDir, row.name) === String(row.version)) {
      const existing = localByName.get(row.name);
      if (!existing || (existing.source === 'builtin' && (!existing.version || String(existing.version) === String(row.version)))) {
        builtin.add(row.name);
        continue;
      }
    }
    hosted.add(row.name);
  }
  async function apply(method, params) {
    if (!isCurrent()) throw new Error('Enterprise account changed');
    requireSuccess(await local(method, params));
  }
  for (const [name, row] of localByName.entries()) {
    if (row.enabled && NAME.test(name) && !builtin.has(name)) await apply('skills.toggle', { name, enabled: false });
  }
  for (const name of builtin) {
    const existing = localByName.get(name);
    if (!existing) await apply('skills.install', { spec: name });
    else if (!existing.enabled) await apply('skills.toggle', { name, enabled: true });
  }
  return { builtin, hosted };
}

function enabledConnectors(payload) {
  if (!Array.isArray(payload.items)) throw new Error('Invalid connector catalog');
  return payload.items.filter((row) => (row.connection_state === 'connected' || row.connected === true) &&
    NAME.test(row.name) && row.name !== 'kb-service' && row.name !== SKILL_BRIDGE).map((row) => row.name);
}

async function resolveExtensions(remote, selected, connectors) {
  const result = { hosted: [], connectors: [] };
  for (const id of selected) {
    if (!NAME.test(id)) throw new Error('扩展标识无效');
    const detail = requireSuccess(await remote('plugin_packages.show', { id })).package;
    if (!detail?.installed) throw new Error('所选扩展已移除，请刷新后重新选择。');
    if (detail.tools?.length || detail.rails?.length || detail.mcps?.some((mcp) => mcp.kind !== 'connector')) {
      throw new Error('所选扩展包含服务端组件，请切换到云端主Agent后使用。');
    }
    for (const skill of detail.skills || []) {
      if (NAME.test(skill.id)) result.hosted.push({ extension: id, name: skill.id });
    }
    for (const mcp of detail.mcps || []) {
      if (!connectors.has(mcp.id) && mcp.id !== 'kb-service') throw new Error('请先在企业端连接该扩展依赖的连接器。');
      result.connectors.push(mcp.id);
    }
  }
  return result;
}

async function reconcileConnectors(remote, local, previous, sidecarOrigin, proxySecret, isCurrent) {
  const catalog = requireSuccess(await remote('mcp.list', { filter: 'local' }));
  const names = enabledConnectors(catalog);
  const desired = new Map(names.map((name) => [name, '/desktop/v1/connectors/' + encodeURIComponent(name)]));
  desired.set(SKILL_BRIDGE, '/desktop/v1/skills');
  const snapshot = requireSuccess(await local('mcp.list', { filter: 'local' }));
  if (!Array.isArray(snapshot.items)) throw new Error('Invalid local connector catalog');
  for (const row of snapshot.items) {
    if (row.name === 'kb-service' || desired.has(row.name) ||
        (row.connection_state !== 'connected' && row.connected !== true)) continue;
    if (!isCurrent()) throw new Error('Enterprise account changed');
    requireSuccess(await local('mcp.disconnect', { name: row.name }));
    previous.delete(row.name);
  }
  for (const [name, endpoint] of desired) {
    if (!isCurrent()) throw new Error('Enterprise account changed');
    if (previous.has(name)) continue;
    requireSuccess(await local('mcp.register_custom', {
      name, transport: 'streamable-http', url: sidecarOrigin + endpoint,
      headers: { Authorization: 'Bearer ' + proxySecret }, timeout_s: 60,
    }));
    if (!isCurrent()) throw new Error('Enterprise account changed');
    requireSuccess(await local('mcp.connect', { name }));
    if (!isCurrent()) throw new Error('Enterprise account changed');
    previous.add(name);
  }
  return { connectors: new Set(names) };
}

function isEnterpriseCapability(method) {
  return CAPABILITIES.test(method);
}

function isModelWrite(method) {
  return /^(models|model_groups|multimodal)\./.test(method) && !READ_ONLY_MODELS.has(method);
}

function sanitizeCapabilityReply(method, frame) {
  if (!frame.ok || !frame.payload || !CAPABILITIES.test(method)) return frame;
  if (!/^(models|model_groups|multimodal|mcp)\./.test(method)) return frame;
  const sensitive = /^(api_key|api_base|headers|custom_headers|credentials?|access_token|refresh_token|authorization|env|env_vars|password|secret|token)$/i;
  return JSON.parse(JSON.stringify(frame, (key, value) => sensitive.test(key) ? undefined : value));
}

module.exports = {
  workspaceRoute, connectWorkspaceRpc,
  connectRpc, enabledConnectors, isEnterpriseCapability, isModelWrite, reconcileSkills, reconcileConnectors,
  requireSuccess, sanitizeCapabilityReply, resolveExtensions, SKILL_BRIDGE,
};
