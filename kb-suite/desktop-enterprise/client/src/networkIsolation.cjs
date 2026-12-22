'use strict';

// Restrict Electron/Chromium networking so the desktop shell never initiates
// background external requests (spellcheck dictionary downloads, WPAD/PAC
// discovery, or third-party renderer fetches). All enterprise traffic goes
// through the Node main process / local sidecar proxy to the signed-in server.

const ALLOWED_LOCAL_PROTOCOLS = new Set(['file:', 'data:', 'blob:', 'about:', 'devtools:']);

function configureChromiumNetworking(commandLine) {
  commandLine.appendSwitch('no-proxy-server');
  // Chromium only needs loopback access to the local sidecar; blocking remote
  // DNS resolution at the Chromium layer prevents any internal browser service
  // from opening direct TCP connections outside 127.0.0.1.
  commandLine.appendSwitch('host-resolver-rules', 'MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost');
}

function isAllowedRendererUrl(rawUrl, getSidecarPort) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return false;
  }
  if (ALLOWED_LOCAL_PROTOCOLS.has(parsed.protocol)) {
    return true;
  }
  if (parsed.protocol === 'http:' || parsed.protocol === 'ws:') {
    const port = typeof getSidecarPort === 'function' ? Number(getSidecarPort()) : 0;
    return Boolean(port > 0 && parsed.hostname === '127.0.0.1' && Number(parsed.port) === port);
  }
  return false;
}

function hardenSession(ses, getSidecarPort) {
  if (!ses) return;
  if (typeof ses.setSpellCheckerEnabled === 'function') {
    ses.setSpellCheckerEnabled(false);
  }
  if (typeof ses.setSpellCheckerLanguages === 'function') {
    ses.setSpellCheckerLanguages([]);
  }
  if (typeof ses.setProxy === 'function') {
    void Promise.resolve(ses.setProxy({ mode: 'direct' })).catch(() => {});
  }
  if (ses.webRequest && typeof ses.webRequest.onBeforeRequest === 'function') {
    ses.webRequest.onBeforeRequest((details, callback) => {
      callback({ cancel: !isAllowedRendererUrl(details.url, getSidecarPort) });
    });
  }
}

module.exports = {
  configureChromiumNetworking,
  hardenSession,
  isAllowedRendererUrl,
};
