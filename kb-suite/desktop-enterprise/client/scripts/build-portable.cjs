'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { NSIS_PATH, NsisTargetOptions } = require('app-builder-lib/out/targets/nsis/nsisUtil');
const { version, build } = require('../package.json');

// File /r changes the Windows working directory for every subfolder. That
// fails for some bundled Agent paths over MAX_PATH even with a long-path prefix.
function writeFileList(source, list) {
  const lines = [];
  function visit(dir) {
    for (const entry of fs.readdirSync(path.join(source, dir), { withFileTypes: true })) {
      const file = path.join(dir, entry.name);
      if (/[$"\r\n]/.test(file) || entry.isSymbolicLink()) throw new Error('Unsupported portable asset path');
      if (entry.isDirectory()) {
        lines.push('CreateDirectory "$INSTDIR\\' + file + '"');
        visit(file);
      } else if (entry.isFile()) {
        lines.push('File "/oname=' + file + '" "' + file + '"');
      } else {
        throw new Error('Unexpected portable asset type');
      }
    }
  }
  visit('');
  fs.writeFileSync(list, '\uFEFF' + lines.join('\n') + '\n', { flag: 'wx' });
}

async function buildPortable() {
  const client = path.resolve(__dirname, '..');
  const release = process.argv[2] ? path.resolve(process.argv[2]) : path.join(client, 'dist', 'windows-' + version);
  const app = path.join(release, 'win-unpacked');
  const output = path.join(release, 'WorkSwarm-Enterprise-Desktop-Portable-' + version + '.exe');
  for (const file of [build.productName + '.exe', 'resources/app.asar', 'resources/swarm-backend/workswarm.exe']) {
    if (!fs.statSync(path.join(app, file)).isFile()) throw new Error('Incomplete desktop bundle');
  }
  // Use the same pinned compiler and download checks as electron-builder.
  NsisTargetOptions.resolve(build.nsis);
  const nsis = await NSIS_PATH();
  // makensis opens some deeply nested Agent assets with legacy Windows paths.
  // A junction keeps the paths short without staging a second copy of the app.
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'w'));
  const source = path.join(temp, 's');
  const list = path.join(temp, 'files.nsh');
  try {
    fs.symlinkSync(app, source, 'junction');
    try {
      writeFileList(source, list);
      execFileSync(path.join(nsis, 'Bin', 'makensis.exe'), [
        '/V2', '/WX', '/NOCD', '/INPUTCHARSET', 'UTF8', '/DVERSION=' + version,
        '/DOUTPUT=' + output, '/DPRODUCT=' + build.productName, '/DFILE_LIST=' + list,
        '/DICON_FILE=' + path.join(client, build.win.icon), path.join(__dirname, 'portable.nsi'),
      ], { cwd: source, stdio: 'inherit', windowsHide: true, env: { ...process.env, NSISDIR: nsis } });
    } finally {
      fs.unlinkSync(source);
    }
  } finally {
    fs.rmSync(list, { force: true });
    fs.rmdirSync(temp);
  }
}

buildPortable().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
