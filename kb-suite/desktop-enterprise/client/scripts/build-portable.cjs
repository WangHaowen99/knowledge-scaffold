'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { getBinFromUrl } = require('app-builder-lib/out/binDownload');
const { NSIS_PATH, NsisTargetOptions } = require('app-builder-lib/out/targets/nsis/nsisUtil');
const { version, build } = require('../package.json');
const { packParts, unpackInstructions } = require('./windows-payload.cjs');

async function buildPortable(release, sharedParts) {
  const client = path.resolve(__dirname, '..');
  const app = path.join(release, 'win-unpacked');
  const output = path.join(release, 'WorkSwarm-Enterprise-Desktop-Portable-' + version + '.exe');
  for (const file of [build.productName + '.exe', 'resources/app.asar', 'resources/swarm-backend/workswarm.exe']) {
    if (!fs.statSync(path.join(app, file)).isFile()) throw new Error('Incomplete desktop bundle');
  }
  // Match the Unicode plug-in and release checksum used by electron-builder's NSIS target.
  NsisTargetOptions.resolve(build.nsis);
  const nsis = await NSIS_PATH();
  const resources = await getBinFromUrl('nsis-resources', '3.4.1',
    'Dqd6g+2buwwvoG1Vyf6BHR1b+25QMmPcwZx40atOT57gH27rkjOei1L0JTldxZu4NFoEmW4kJgZ3DlSWVON3+Q==');
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'portable-'));
  try {
    const parts = sharedParts ?? packParts(app, temp);
    const list = path.join(temp, 'parts.nsh');
    fs.writeFileSync(list, '\uFEFF' + unpackInstructions(parts, '$INSTDIR', 'failed') + '\n', { flag: 'wx' });
    execFileSync(path.join(nsis, 'Bin', 'makensis.exe'), [
      '/V2', '/WX', '/NOCD', '/INPUTCHARSET', 'UTF8', '/DVERSION=' + version,
      '/DOUTPUT=' + output, '/DPRODUCT=' + build.productName, '/DPART_LIST=' + list,
      '/DPLUGIN_DIR=' + path.join(resources, 'plugins', 'x86-unicode'),
      '/DICON_FILE=' + path.join(client, build.win.icon), path.join(__dirname, 'portable.nsi'),
    ], { cwd: temp, stdio: 'inherit', windowsHide: true, env: { ...process.env, NSISDIR: nsis } });
  } finally {
    fs.rmSync(temp, { recursive: true, force: true });
  }
}

if (require.main === module) {
  const release = process.argv[2] ? path.resolve(process.argv[2]) : path.resolve(__dirname, '..', 'dist', 'windows-' + version);
  buildPortable(release).catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
  });
}

module.exports = { buildPortable };
