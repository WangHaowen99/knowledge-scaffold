// Exercise the shipped workbench code with synthetic Identity responses.
// Input and output are private subprocess pipes. Never run against a live session.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const esbuild = require(require.resolve('esbuild', { paths: [process.cwd()] }));
const code = esbuild.buildSync({
  stdin: {
    contents: `
      export {AuthApi} from './src/auth/manager/userLogin';
      export {buildRuntimeIdentityHeaders} from './src/services/runtimeScope';
      export {managerAuthenticatedFetch, clearManagerTokens} from './src/auth/manager/authSession';
    `,
    resolveDir: process.cwd(),
  },
  bundle: true, platform: 'node', format: 'cjs', write: false,
}).outputFiles[0].text;
const web = { exports: {} };
Function('module', 'exports', code)(web, web.exports);
const { AuthApi, buildRuntimeIdentityHeaders, managerAuthenticatedFetch, clearManagerTokens } = web.exports;
const saved = new Map();
globalThis.localStorage = {
  getItem: key => saved.get(key) ?? null,
  setItem: (key, value) => saved.set(key, value),
  removeItem: key => saved.delete(key),
};

async function check({ userId, bundle }) {
  let sent;
  globalThis.fetch = async (url, init) => {
    if (url.includes('/federation/exchange')) return Response.json(bundle);
    if (url === '/chat/completions') sent = Object.fromEntries(new Headers(init.headers));
    return Response.json({});
  };
  await AuthApi.exchangeFederationCode('synthetic');
  const headers = id => buildRuntimeIdentityHeaders('sample', {}, { userId: id, groupId: 'org_a' });
  assert(!headers('different-user')['X-User-Token']);
  await managerAuthenticatedFetch('/chat/completions', { method: 'POST', headers: headers(userId) });
  assert(sent.authorization === 'Bearer ' + bundle.access_token);
  assert(sent['x-user-id'] === userId);
  if (bundle.federation) {
    assert(sent['x-user-token'] === 'Bearer ' + bundle.federation.access_token);
    const now = Date.now;
    Date.now = () => (bundle.federation_expires_at + 1) * 1000;
    try {
      assert.throws(() => headers(userId), {name: 'AbortError'});
    } finally {
      Date.now = now;
    }
  } else {
    assert(!sent['x-user-token']);
  }
  clearManagerTokens();
  assert(!headers(userId)['X-User-Token']);
  return sent;
}

check(JSON.parse(fs.readFileSync(0, 'utf8')))
  .then(headers => process.stdout.write(JSON.stringify(headers)))
  .catch(error => { console.error('Workbench handoff check failed', error.name, error.stack.split('\n').find(l => l.startsWith('    at '))); process.exitCode = 1; });
