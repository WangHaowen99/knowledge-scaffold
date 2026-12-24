'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { Arch, Platform, WinPackager, build } = require('app-builder-lib');
const { NsisTarget } = require('app-builder-lib/out/targets/nsis/NsisTarget');
const { AppPackageHelper, CopyElevateHelper, nsisTemplatesDir } = require('app-builder-lib/out/targets/nsis/nsisUtil');
const { hashFile } = require('app-builder-lib/out/util/hash');
const { packParts, unpackInstructions } = require('./windows-payload.cjs');
const { buildPortable } = require('./build-portable.cjs');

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
    const parts = packParts(root, this.outDir);
    // electron-builder deletes the first archive when the installer target finishes.
    if (this.packager.includePortable) await buildPortable(this.outDir, parts);
    this.parts = unpackInstructions(parts, '\\\\?\\$setupStage', 'stageFailed');
    const file = parts[0].archive;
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
  constructor(info, includePortable) {
    super(info);
    this.includePortable = includePortable;
  }

  createTargets(targets, mapper) {
    if (targets.length !== 1 || targets[0] !== 'nsis') throw new Error('Expected Windows Setup target');
    mapper('nsis', outDir => new SetupTarget(this, outDir, 'nsis', new AppPackageHelper(new CopyElevateHelper())));
  }
}

async function buildSetup(output, { includePortable = false, ...options } = {}) {
  return build({
    targets: Platform.WINDOWS.createTarget('nsis', Arch.x64),
    publish: 'never',
    platformPackagerFactory: info => new SetupPackager(info, includePortable),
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
  buildSetup(path.resolve(process.argv[2]), { includePortable: process.argv[3] === 'all' }).catch(error => {
    console.error(error.message);
    process.exitCode = 1;
  });
}

module.exports = { buildSetup, installSection };
