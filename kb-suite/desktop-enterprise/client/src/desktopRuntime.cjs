'use strict';

// The local processes can be ready while all requests still go to the cloud.
// Only a successful, current mode selection may enable local routing.
function createDesktopRuntime(options) {
  const { sidecar, createManager, onStatus } = options;
  let config = null;
  let current = null;
  let stopping = Promise.resolve();
  const inactive = { started: false, url: '' };

  function setStatus(session, state) {
    if (session !== current) return;
    session.state = state;
    onStatus?.(state);
  }

  function disconnect() {
    sidecar.setLocalSwarmAlive(false);
    sidecar.setConfig({ localSwarmUrl: '' });
  }

  function stopCurrent() {
    const previous = current;
    if (!previous) return stopping;
    current = null;
    previous.controller.abort();
    // A new account must wait for the previous workspace and worker to stop.
    stopping = Promise.resolve(previous.pending).then(() => previous.manager.stop());
    onStatus?.('idle');
    return stopping;
  }

  function reset() {
    config = null;
    disconnect();
    return stopCurrent();
  }

  // Worker HTTP calls have no task identifier. A different workspace needs a
  // fresh worker, including its model and tool configuration. Keep the profile.
  async function restartWorkspace() {
    if (config?.mode !== 'hybrid') return inactive;
    stopCurrent();
    return start();
  }

  function start() {
    const session = current ??= {
      manager: createManager(config.desktopProfile),
      controller: new AbortController(),
      state: 'idle',
    };
    if (session.pending) return session.pending;
    const { signal } = session.controller;
    const exePath = config.localSwarmExe;
    if (session.state !== 'ready') setStatus(session, 'starting');
    session.pending = stopping.then(async () => {
      if (signal.aborted) return inactive;
      const result = await session.manager.startIfRequested({
        exePath, sidecarPort: options.sidecarPort, modelSecret: sidecar.modelSecret, signal,
      });
      if (signal.aborted) return inactive;
      setStatus(session, result.started ? 'ready' : 'failed');
      return result;
    }).catch(async () => {
      await session.manager.stop();
      setStatus(session, 'failed');
      return { ...inactive, reason: '本地主 Agent 启动失败，请重试。' };
    }).finally(() => { session.pending = null; });
    return session.pending;
  }

  function authenticated() {
    if (!config || !sidecar.getStatus().authenticated) return;
    if (config.mode === 'hybrid') {
      if (sidecar.workspaceReady) void current?.manager.connectKnowledgeBase();
    } else if (config.prestartLocalAgent !== false && !current) {
      void start();
    }
  }

  async function configure(next) {
    if (config && (config.desktopProfile !== next.desktopProfile || config.enterpriseUrl !== next.enterpriseUrl ||
        config.localSwarmExe !== next.localSwarmExe)) void reset();
    sidecar.setConfig({ enterpriseUrl: next.enterpriseUrl });
    if (!/^[a-f0-9]{64}$/.test(next.desktopProfile || '')) {
      await reset();
      return inactive;
    }
    config = next;
    if (next.mode !== 'hybrid') {
      sidecar.setConfig({ mode: 'enterprise' });
      disconnect();
      if (next.prestartLocalAgent === false) await reset();
      else authenticated();
      return inactive;
    }

    const result = await start();
    if (config !== next) return inactive;
    if (!result.started) return result;
    sidecar.setConfig({ mode: 'hybrid', localSwarmUrl: result.url });
    sidecar.setLocalSwarmAlive(true);
    return result;
  }

  return { configure, authenticated, restartWorkspace, reset, get status() { return current?.state || 'idle'; } };
}

module.exports = { createDesktopRuntime };
