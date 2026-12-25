'use strict';

/**
 * Local WorkSwarm Engine Manager (optional hybrid thick-desktop mode).
 *
 * When a local WorkSwarm executable (`workswarm.exe`) is available on the machine
 * (bundled under resources/swarm-backend/ or installed under Program Files),
 * this module can launch it using Swarm's public desktop CLI flags and register
 * the desktop's local knowledge tools via
 * Swarm's public WebSocket RPC — zero Swarm source patches required.
 */

const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');
const { spawn } = require('node:child_process');
const WebSocket = require('ws');
const { prepareEnterpriseModel } = require('./enterpriseModel.cjs');
const { KNOWLEDGE_TOOLS_PATH } = require('./knowledgeTools.cjs');

const DEFAULT_CANDIDATES = [
  'C:\\Program Files\\WorkSwarm\\workswarm.exe',
];

function isValidWorkSwarmExe(filePath) {
  if (!filePath) return false;
  if (path.basename(filePath).toLowerCase() !== 'workswarm.exe') return false;
  try {
    return fs.existsSync(filePath) && fs.statSync(filePath).isFile();
  } catch {
    return false;
  }
}

function findBundledLocalSwarm(resourcesPath = process.resourcesPath) {
  if (!resourcesPath) return '';
  const executable = path.join(resourcesPath, 'swarm-backend', 'workswarm.exe');
  return isValidWorkSwarmExe(executable) ? executable : '';
}

function detectLocalSwarmExe(configuredPath) {
  const candidates = [findBundledLocalSwarm(), configuredPath, ...DEFAULT_CANDIDATES];
  for (const p of candidates) {
    if (isValidWorkSwarmExe(p)) return p;
  }
  return '';
}

function reserveLoopbackPort() {
  return new Promise((resolve, reject) => {
    const reservation = net.createServer();
    reservation.once('error', reject);
    reservation.listen(0, '127.0.0.1', () => resolve(reservation));
  });
}

async function findRuntimePorts() {
  const reservations = [];
  try {
    for (let count = 0; count < 4; count += 1) {
      reservations.push(await reserveLoopbackPort());
    }
    return reservations.map((reservation) => reservation.address().port);
  } finally {
    await Promise.all(reservations.map((reservation) => new Promise((resolve) => reservation.close(resolve))));
  }
}

function isPortListening(port, host = '127.0.0.1') {
  return new Promise((resolve) => {
    const sock = net.createConnection({ host, port });
    sock.setTimeout(800);
    sock.once('connect', () => {
      sock.destroy();
      resolve(true);
    });
    const done = () => {
      sock.destroy();
      resolve(false);
    };
    sock.once('timeout', done);
    sock.once('error', done);
  });
}

async function waitForPort(port, timeoutMs, failed) {
  const deadline = Date.now() + timeoutMs;
  while (!failed() && Date.now() < deadline) {
    if (await isPortListening(port)) return true;
    await new Promise((r) => setTimeout(r, 500));
  }
  return false;
}

async function provisionSidecarMcp(localSwarmBaseUrl, sidecarPort, connect, signal, modelSecret) {
  const wsUrl = localSwarmBaseUrl.replace(/^http/, 'ws') + '/ws';
  const mcpUrl = `http://127.0.0.1:${sidecarPort}${KNOWLEDGE_TOOLS_PATH}`;
  return new Promise((resolve) => {
    let settled = false;
    const finish = (ok, detail) => {
      if (settled) return;
      settled = true;
      signal?.removeEventListener('abort', cancel);
      resolve({ ok, detail });
    };
    let ws;
    const cancel = () => ws.terminate();
    try {
      ws = new WebSocket(wsUrl, { headers: { Origin: localSwarmBaseUrl } });
    } catch (err) {
      finish(false, err.message);
      return;
    }
    const timer = setTimeout(() => {
      ws.terminate();
      finish(false, 'provision timeout');
    }, 15000);

    let seq = 0;
    const pending = new Map();
    const call = (method, params) => new Promise((res, rej) => {
      const id = `ent_mcp_${++seq}`;
      pending.set(id, { res, rej });
      ws.send(JSON.stringify({ type: 'req', id, method, params }));
    });

    ws.on('message', (data) => {
      try {
        const frame = JSON.parse(String(data));
        if (frame.type === 'res' && pending.has(frame.id)) {
          const h = pending.get(frame.id);
          pending.delete(frame.id);
          if (frame.ok) h.res(frame.payload || {});
          else h.rej(new Error(frame.error || frame.code || 'rpc failed'));
        }
      } catch {
        // ignore non-JSON or event frames
      }
    });

    ws.on('open', async () => {
      try {
        if (connect) {
          await call('mcp.connect', { name: 'kb-service' });
        } else {
          await call('mcp.register_custom', {
            name: 'kb-service',
            transport: 'streamable-http',
            url: mcpUrl,
            headers: { Authorization: 'Bearer ' + modelSecret },
            timeout_s: 60,
          });
        }
        clearTimeout(timer);
        ws.close();
        finish(true);
      } catch (err) {
        clearTimeout(timer);
        ws.close();
        finish(false, err.message);
      }
    });

    ws.on('error', (err) => {
      clearTimeout(timer);
      finish(false, err.message);
    });
    ws.on('close', () => {
      clearTimeout(timer);
      finish(false, 'local WebSocket closed');
    });
    signal?.addEventListener('abort', cancel, { once: true });
    if (signal?.aborted) cancel();
  });
}

function createLocalSwarmManager({ dataDir } = {}) {
  const children = [];
  let running = null;
  let bundledLaunch = null;

  async function startIfRequested({ exePath, sidecarPort, modelSecret, signal }) {
    const resolved = detectLocalSwarmExe(exePath);
    if (running?.executable === resolved && running.sidecarPort === sidecarPort &&
        children.every((child) => child.exitCode === null && child.signalCode === null) &&
        (await Promise.all(running.ports.map((port) => isPortListening(port)))).every(Boolean)) {
      return { started: true, reused: true, url: running.url, mcp: running.mcp };
    }
    await stop();
    if (signal?.aborted) return { started: false, reused: false, url: '' };
    if (!resolved) {
      return {
        started: false,
        reused: false,
        url: '',
        reason: '当前安装包缺少本机 Agent。请使用包含本机 Agent 的企业桌面安装包。',
      };
    }
    const [frontendPort, gatewayPort, gatewayInternalPort, agentPort] = await findRuntimePorts();
    if (signal?.aborted) return { started: false, reused: false, url: '' };
    const env = {
      ...process.env,
      JIUWENSWARM_DESKTOP: '1',
      // Keep the bundled local WorkSwarm runtime strictly offline from public
      // openjiuwen/HuggingFace endpoints; all remote traffic belongs to the
      // signed-in enterprise server via the local sidecar.
      JIUWENSWARM_CONFIG_URL: 'off',
      HF_HUB_OFFLINE: '1',
      ...(dataDir ? { JIUWENSWARM_DATA_DIR: dataDir } : {}),
      WEB_HOST: '127.0.0.1',
      AGENT_SERVER_HOST: '127.0.0.1',
      WEB_PORT: String(gatewayPort),
      GATEWAY_PORT: String(gatewayInternalPort),
      AGENT_SERVER_PORT: String(agentPort),
      AGENT_PORT: String(agentPort),
      FRONTEND_PORT: String(frontendPort),
    };
    delete env.AGENT_SERVER_URL;
    delete env.GATEWAY_URL;
    const cwd = path.dirname(resolved);
    if (dataDir && resolved === findBundledLocalSwarm()) {
      if (modelSecret) {
        try {
          Object.assign(env, await prepareEnterpriseModel({
            executable: resolved, dataDir, env, sidecarPort, modelSecret, signal,
          }));
        } catch {
          return { started: false, url: '', reason: '无法初始化本机 Agent 的企业模型配置。请检查安装包和配置目录。' };
        }
      }
      if (signal?.aborted) return { started: false, url: '' };
      bundledLaunch = { executable: resolved, cwd, env };
    }
    let launchError = '';
    const launch = (flag, extra = []) => {
      const child = spawn(resolved, [flag, ...extra], { cwd, env, windowsHide: true, stdio: 'ignore' });
      child.once('error', (error) => { launchError = error.code || 'spawn failed'; });
      child.once('exit', (code) => { launchError = `exit ${code}`; });
      children.push(child);
    };
    launch('--desktop-run-agent');
    launch('--desktop-run-gateway');
    launch('--desktop-run-web', [
      '--host', '127.0.0.1',
      '--port', String(frontendPort),
      '--proxy-target', `http://127.0.0.1:${gatewayPort}`,
    ]);

    const ports = [frontendPort, gatewayPort, agentPort];
    const ready = await Promise.all(ports.map((port) => waitForPort(port, 45000, () => Boolean(launchError || signal?.aborted))));
    if (signal?.aborted || launchError || ready.some((listening) => !listening)) {
      await stop();
      return { started: false, reused: false, url: '', reason: launchError || '本机 Agent 启动超时' };
    }
    const url = `http://127.0.0.1:${frontendPort}`;
    const mcp = await provisionSidecarMcp(url, sidecarPort, false, signal, modelSecret);
    if (signal?.aborted || launchError) {
      await stop();
      return { started: false, reused: false, url: '', reason: launchError };
    }
    running = { executable: resolved, ports, url, mcp, sidecarPort, connection: null, signal };
    return { started: true, reused: false, url, mcp };
  }

  async function stop() {
    running = null;
    const launch = bundledLaunch;
    bundledLaunch = null;
    await Promise.all(children.splice(0).map(async (child) => {
      if (child.exitCode !== null || child.signalCode !== null || !child.pid) return;
      try {
        if (process.platform === 'win32') {
          await new Promise((resolve) => {
            const stopProcess = spawn('taskkill.exe', ['/pid', String(child.pid), '/t', '/f'], { windowsHide: true, stdio: 'ignore' });
            stopProcess.once('exit', resolve);
            stopProcess.once('error', resolve);
          });
        } else {
          child.kill('SIGTERM');
        }
      } catch {
        // ignore
      }
    }));
    if (launch) {
      await new Promise((resolve) => {
        const workerShutdown = spawn(launch.executable, [
          '--desktop-run-worker-lifecycle', '--shutdown-worker', '--workspace', dataDir, '--timeout', '10',
        ], { cwd: launch.cwd, env: launch.env, windowsHide: true, stdio: 'ignore' });
        const timer = setTimeout(() => workerShutdown.kill(), 15000);
        const finish = (code) => {
          clearTimeout(timer);
          if (code !== 0) console.warn('[enterprise-desktop] local Agent worker shutdown incomplete');
          resolve();
        };
        workerShutdown.once('error', () => finish(null));
        workerShutdown.once('exit', finish);
      });
    }
  }

  return {
    startIfRequested,
    connectKnowledgeBase() {
      if (!running?.mcp.ok) return;
      const runtime = running;
      runtime.connection ??= provisionSidecarMcp(runtime.url, runtime.sidecarPort, true, runtime.signal).then((result) => {
        if (!result.ok) runtime.connection = null;
        return result;
      });
      return runtime.connection;
    },
    stop,
  };
}

module.exports = {
  createLocalSwarmManager,
  detectLocalSwarmExe,
  findBundledLocalSwarm,
};
