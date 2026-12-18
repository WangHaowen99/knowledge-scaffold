'use strict';

const { verify } = require('node:crypto');
const { desktopTrust, loginRequest } = require('./desktopTls.cjs');
const PEM_HEADER = '-----BEGIN WORKSWARM DESKTOP KEY-----';
const PEM_FOOTER = '-----END WORKSWARM DESKTOP KEY-----';

function enterpriseOrigin(address, errorMessage) {
  try {
    if (typeof address !== 'string' || !/^https?:\/\/[^\s\\/@?#]+\/?$/i.test(address.trim())) throw new Error();
    const url = new URL(address);
    if (['0.0.0.0', '[::]'].includes(url.hostname) || url.port === '0' || /:\/?$/.test(address.trim())) {
      throw new Error();
    }
    return url.origin;
  } catch {
    throw new Error(errorMessage);
  }
}

function unwrapDesktopKey(value) {
  const key = typeof value === 'string' ? value.trim() : '';
  if (!key.startsWith('-----')) return key;

  if (key.length <= 16 * 1024) {
    const lines = key.split(/\r?\n/);
    const header = lines.shift();
    const footer = lines.pop();
    if (header === PEM_HEADER && footer === PEM_FOOTER) {
      const base64 = lines.map((line) => line.trim()).join('');
      const decoded = Buffer.from(base64, 'base64');
      if (base64 && decoded.toString('base64') === base64) return decoded.toString('utf8');
    }
  }
  throw new Error('请选择 JiuwenSwarm Manager 下载的桌面密钥 PEM 文件。');
}

function parseDesktopKey(value) {
  const key = unwrapDesktopKey(value);
  const parts = key.split('.');
  if (key.length > 8192 || parts.length !== 3 || parts.some((part) => !/^[A-Za-z0-9_-]+$/.test(part))) {
    throw new Error('请输入完整的桌面登录密钥。');
  }
  let header;
  let claims;
  try {
    header = JSON.parse(Buffer.from(parts[0], 'base64url'));
    claims = JSON.parse(Buffer.from(parts[1], 'base64url'));
  } catch {
    throw new Error('桌面登录密钥格式不正确。');
  }
  if (header?.alg !== 'RS256' || claims?.typ !== 'desktop_login' || claims?.aud !== 'workswarm-desktop' ||
      typeof claims.sub !== 'string' || !claims.sub ||
      (claims.exp !== undefined && !Number.isSafeInteger(claims.exp)) ||
      typeof claims.server !== 'string') {
    throw new Error('该密钥无法用于桌面企业版。');
  }
  if (claims.exp !== undefined && claims.exp <= Date.now() / 1000) {
    throw new Error('密钥已过期，请向管理员获取新密钥。');
  }
  const origin = enterpriseOrigin(claims.server, '密钥中的企业服务器地址不受支持。');
  return { key, origin, trust: desktopTrust(origin, claims), subject: claims.sub,
    signed: parts.slice(0, 2).join('.'), signature: Buffer.from(parts[2], 'base64url') };
}

async function checkTransport(origin, confirmHttp) {
  const url = new URL(origin);
  if (url.protocol === 'http:' && !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
    if (!await confirmHttp?.(origin)) throw new Error('已取消 HTTP 登录。');
  }
}

async function redeemDesktopKey(value, request, confirmHttp) {
  const { key, origin, trust, subject, signed, signature } = parseDesktopKey(value);
  await checkTransport(origin, confirmHttp);
  request ??= trust ? (url, opts) => loginRequest(trust, url, opts) : fetch;
  const options = { redirect: 'error', signal: AbortSignal.timeout(12000) };
  let publicKey;
  try {
    const response = await request(origin + '/desktop/v1/auth/public-key', options);
    if (!response.ok) throw new Error();
    publicKey = await response.text();
  } catch (error) {
    if (/CERT|ISSUER|SELF_SIGNED|VERIFY_LEAF|TLS/.test(error?.cause?.code || error?.code || '')) {
      throw new Error('服务器证书验证失败，请联系管理员核对服务器地址和证书。');
    }
    throw new Error('无法连接企业服务器。请检查网络和密钥中的服务器地址。');
  }
  let valid = false;
  try { valid = verify('RSA-SHA256', Buffer.from(signed), publicKey, signature); } catch {}
  if (!valid) throw new Error('密钥与目标服务器不匹配。');
  let response;
  try {
    response = await request(origin + '/desktop/v1/auth/redeem', {
      ...options,
      signal: AbortSignal.timeout(15000),
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key }),
    });
  } catch {
    throw new Error('连接企业服务器超时，请重试。');
  }
  if (response.status === 401 || response.status === 403) {
    throw new Error('密钥已失效、已销毁或账号不可用。请向管理员获取新密钥。');
  }
  if (!response.ok) throw new Error('企业服务器暂时无法完成登录，请稍后重试。');
  const bundle = await readBundle(response);
  if (bundle.user_id !== subject) throw new Error('密钥与登录账号不匹配。');
  return { origin, bundle, trust };
}

async function readBundle(response) {
  const bundle = await response.json().catch(() => null);
  if (typeof bundle?.access_token !== 'string' || !bundle.access_token ||
      typeof bundle.refresh_token !== 'string' || !bundle.refresh_token) {
    throw new Error('企业服务器返回的登录会话不完整。');
  }
  return bundle;
}

async function signInWithPassword({ enterpriseUrl, username, password } = {}, request = fetch, confirmHttp) {
  if (typeof username !== 'string' || !username.trim() || typeof password !== 'string' || !password) {
    throw new Error('请输入账号和密码。');
  }
  const origin = enterpriseOrigin(enterpriseUrl, '请输入企业服务器的 HTTP 或 HTTPS 根地址。');
  await checkTransport(origin, confirmHttp);
  let response;
  try {
    response = await request(origin + '/idp/v1/auth/token?surface=user', {
      method: 'POST',
      redirect: 'error',
      signal: AbortSignal.timeout(15000),
      body: new URLSearchParams({ username: username.trim(), password }),
    });
  } catch {
    throw new Error('无法连接企业服务器。请检查地址和网络连接。');
  }
  if (response.status === 401) throw new Error('账号或密码错误。');
  if (response.status === 403) throw new Error('账号不可用，请联系企业管理员。');
  if (!response.ok) throw new Error('企业服务器暂时无法完成登录，请稍后重试。');

  const bundle = await readBundle(response);
  try {
    const me = await request(origin + '/idp/v1/auth/me', {
      redirect: 'error',
      signal: AbortSignal.timeout(12000),
      headers: { Authorization: 'Bearer ' + bundle.access_token },
    });
    if (me.ok) {
      const { user_id } = await me.json();
      if (typeof user_id === 'string' && user_id) return { origin, bundle: { ...bundle, user_id } };
    }
  } catch {
    // The same enterprise server must confirm the user before assigning a local profile.
  }
  throw new Error('无法确认企业账号，请重新登录。');
}

module.exports = { parseDesktopKey, redeemDesktopKey, signInWithPassword };
