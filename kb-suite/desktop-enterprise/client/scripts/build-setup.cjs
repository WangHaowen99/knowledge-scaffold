'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { Arch, Platform, WinPackager, build } = require('app-builder-lib');
const { NsisTarget } = require('app-builder-lib/out/targets/nsis/NsisTarget');
const { AppPackageHelper, CopyElevateHelper, nsisTemplatesDir } = require('app-builder-lib/out/targets/nsis/nsisUtil');
const { hashFile } = require('app-builder-lib/out/util/hash');
const { path7za } = require('7zip-bin');

const backend = 'resources/swarm-backend/';
const launchers = [backend + 'workswarm.exe', backend + 'openjiuwen-team-mcp.exe'];

// The two launchers carry almost identical embedded runtimes. Keep them in
// one solid block, with a dictionary big enough to reach across the first EXE.
function planParts(root) {
  const parts = [[], []];
  let bytes = 0;
  function visit(dir) {
    for (const entry of fs.readdirSync(path.join(root, dir), { withFileTypes: true })) {
      const name = dir + entry.name;
      if (/[$"*?\r\n]/.test(name) || entry.isSymbolicLink()) throw new Error('Unsupported setup path');
      if (entry.isDirectory()) {
        visit(name + '/');
        continue;
      }
      if (!entry.isFile()) throw new Error('Unexpected setup asset type');
      if (launchers.includes(name)) {
        parts[0].push(name);
        continue;
      }
      const size = fs.statSync(path.join(root, name)).size;
      // Limit the wait for cancellation on both large files and many small ones.
      if (parts.at(-1).length && (parts.at(-1).length >= 650 || bytes + size > 64 * 1024 * 1024)) {
        parts.push([]);
        bytes = 0;
      }
      parts.at(-1).push(name);
      bytes += size;
    }
  }
  visit('');
  if (parts[0].length !== 2 || !parts[1].length) throw new Error('Incomplete desktop runtime');
  return parts;
}

function packParts(root, outDir) {
  const parts = planParts(root);
  const instructions = [];
  for (const [index, files] of parts.entries()) {
    const archive = path.join(outDir, 'part-' + index + '.7z');
    const list = archive + '.lst';
    fs.writeFileSync(list, files.join('\n'), { flag: 'wx' });
    const options = index === 0 ? ['-mf=off', '-md=160m'] : ['-md=16m'];
    execFileSync(path7za, ['a', '-t7z', '-mx=5', '-ms=on', '-mmt=2', '-mtm=off', '-scsUTF-8',
      ...options, archive, '@' + list], { cwd: root, windowsHide: true });
    instructions.push('!insertmacro unpackPart "' + archive + '" ' + (index + 1) + ' ' + parts.length);
    for (const file of files) {
      instructions.push('IfFileExists "\\\\?\\$setupStage\\' + file.replaceAll('/', '\\') + '" +2 0', 'Goto stageFailed');
    }
  }
  return instructions.join('\n');
}

// Keep electron-builder's assisted UI, elevation, registration and uninstaller.
// Refuse a changed template rather than silently moving staging after uninstall.
function installSection(template) {
  const before = '!insertmacro setLinkVars';
  const start = 'SetOutPath $INSTDIR';
  const end = '!insertmacro installApplicationFiles';
  const pos = [before, '!insertmacro uninstallOldVersion SHELL_CONTEXT', start, end, '!insertmacro registryAddInstallInfo']
    .map(marker => template.indexOf(marker));
  if (pos.some((n, i) => n < 0 || (i && n <= pos[i - 1]))) throw new Error('Unsupported NSIS install template');
  const prepare = template.slice(0, pos[1]).replace(before, before + '\nCall prepareSetup');
  // For an in-place upgrade the previous program must survive until the
  // directory swap. Let the stock uninstaller handle changes of location.
  const uninstall = template.slice(pos[1], pos[2]).trim();
  return [prepare, 'Call checkDestination', 'StrCmp $replaceExisting 1 skipUninstall',
    uninstall, 'skipUninstall:', '!insertmacro publishSetup', template.slice(pos[3] + end.length)].join('\n');
}

class SetupTarget extends NsisTarget {
  async buildAppPackage(root) {
    this.parts = packParts(root, this.outDir);
    const file = path.join(this.outDir, 'part-0.7z');
    return { path: file, size: fs.statSync(file).size, sha512: await hashFile(file) };
  }

  async computeFinalScript(script, isInstaller, archs) {
    let base = await super.computeFinalScript(script, isInstaller, archs);
    // The pinned template reads a full NSIS buffer from a short Windows path.
    // Copy only up to the path's terminating NUL on first install.
    const modes = fs.readFileSync(path.join(nsisTemplatesDir, 'multiUser.nsh'), 'utf8')
      .replace('*$2(&w${NSIS_MAX_STRLEN} .s)', 'kernel32::lstrcpynW(w .s, p r2, i ${NSIS_MAX_STRLEN})');
    base = base.replace('!include "multiUser.nsh"', () => modes);
    if (!isInstaller) {
      const uninstall = fs.readFileSync(path.join(nsisTemplatesDir, 'uninstaller.nsh'), 'utf8')
        .replace('RMDir /r $INSTDIR', 'RMDir /r "\\\\?\\$INSTDIR"');
      return base.replace('!include "uninstaller.nsh"', () => uninstall);
    }
    const marker = '!include "installSection.nsh"';
    if (!base.includes(marker)) throw new Error('Unsupported NSIS installer template');
    const section = fs.readFileSync(path.join(nsisTemplatesDir, 'installSection.nsh'), 'utf8');
    return '!macro stageParts\n' + this.parts + '\n!macroend\n' + base.replace(marker, () => installSection(section));
  }
}

class SetupPackager extends WinPackager {
  createTargets(targets, mapper) {
    if (targets.length !== 1 || targets[0] !== 'nsis') throw new Error('Expected Windows Setup target');
    mapper('nsis', outDir => new SetupTarget(this, outDir, 'nsis', new AppPackageHelper(new CopyElevateHelper())));
  }
}

async function buildSetup(output, options = {}) {
  return build({
    targets: Platform.WINDOWS.createTarget('nsis', Arch.x64),
    publish: 'never',
    platformPackagerFactory: info => new SetupPackager(info),
    config: {
      directories: { output },
      nsis: { include: 'scripts/setup.nsh', differentialPackage: false, preCompressedFileExtensions: [] },
    },
    effectiveOptionComputed: async ([defines]) => {
      defines.ESTIMATED_SIZE = defines.APP_64_UNPACKED_SIZE;
      return false;
    },
    ...options,
  });
}

if (require.main === module) {
  buildSetup(path.resolve(process.argv[2])).catch(error => {
    console.error(error.message);
    process.exitCode = 1;
  });
}

module.exports = { buildSetup, packParts, planParts, installSection };
