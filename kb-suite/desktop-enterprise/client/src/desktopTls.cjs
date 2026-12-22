'use strict';

const { X509Certificate } = require('node:crypto');
const http = require('node:http');
const https = require('node:https');
const { isIP } = require('node:net');

// v3 connects to the signed host and authenticates this name under the deployment's own CA.
const DESKTOP_TLS_NAME = 'desktop.example.org';

function validDesktopHost(origin) {
  const host = new URL(origin).hostname.replace(/^\[|\]$/g, '');
  if (isIP(host)) return true;
  const labels = host.split('.');
  return host.length <= 253 && labels.length > 1 && !host.endsWith('.localhost') &&
    labels.every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label));
}

// The CA is public and is covered by the desktop key's signature. The signed
// file itself must be delivered by a trusted administrator.
function desktopTrust(origin, claims) {
  if (claims.desktop_v === undefined && claims.ca_der === undefined) return null;
  const der = claims.ca_der;
  const perKey = claims.desktop_v === 3;
  if ((!perKey && claims.desktop_v !== 2) || !origin.startsWith('https:') ||
      (perKey && !validDesktopHost(origin)) ||
      typeof der !== 'string' || !der || der.length > 4096) {
    throw new Error('不支持的桌面密钥版本或服务器证书格式。');
  }
  let cert;
  try {
    cert = new X509Certificate(Buffer.from(der, 'base64'));
  } catch {
    throw new Error('无法读取部署证书，请向管理员获取新的登录文件。');
  }
  if (!cert.ca || cert.raw.toString('base64') !== der ||
      !(Date.parse(cert.validFrom) <= Date.now() && Date.now() < Date.parse(cert.validTo))) {
    throw new Error('部署证书无效或已过期，请联系管理员。');
  }
  return Object.freeze(perKey ? { origin, der, version: 3 } : { origin, der });
}

function restoreTrust(origin, saved) {
  if (!saved) return null;
  if (saved.origin !== origin) throw new Error('部署地址已更改，请重新登录。');
  return desktopTrust(origin, { desktop_v: saved.version ?? 2, ca_der: saved.der });
}

function tlsOptions(trust, target) {
  if (!trust) return {};
  const url = new URL(target);
  if (url.protocol === 'wss:') url.protocol = 'https:';
  if (url.protocol !== 'https:' || url.origin !== trust.origin || url.username || url.password) {
    throw new Error('服务器地址与登录文件不匹配。');
  }
  // Never install this root globally or share pooled TLS connections across deployments.
  const ca = new X509Certificate(Buffer.from(trust.der, 'base64')).toString();
  const options = { ca, rejectUnauthorized: true, agent: false };
  if (trust.version === 3) options.servername = DESKTOP_TLS_NAME;
  return options;
}

// Keep credentials on the configured origin. Native requests do not follow redirects.
function enterpriseRequest(trust, target, options) {
  return new Promise((resolve, reject) => {
    const transport = new URL(target).protocol === 'http:' ? http : https;
    const req = transport.request(target, { ...tlsOptions(trust, target), method: options.method,
      headers: options.headers, signal: options.signal }, (res) => {
      const body = [];
      let size = 0;
      res.on('error', reject);
      res.on('data', (chunk) => {
        size += chunk.length;
        if (size > 1024 * 1024) return res.destroy(new Error('企业服务响应过大。'));
        body.push(chunk);
      });
      res.on('end', () => {
        const text = Buffer.concat(body).toString('utf8');
        resolve({ ok: res.statusCode >= 200 && res.statusCode < 300, status: res.statusCode,
          text: async () => text, json: async () => JSON.parse(text) });
      });
    });
    req.on('error', reject);
    req.end(options.body);
  });
}

module.exports = { desktopTrust, restoreTrust, tlsOptions, enterpriseRequest, loginRequest: enterpriseRequest };
