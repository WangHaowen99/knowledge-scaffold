'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { Data, NtExecutable, NtExecutableResource, Resource } = require('resedit');
const { nsisTemplatesDir } = require('app-builder-lib/out/targets/nsis/nsisUtil');
const { build } = require('../package.json');
const { installSection } = require('../scripts/build-setup.cjs');
const { planParts, unpackInstructions } = require('../scripts/windows-payload.cjs');
const setWindowsIcon = require('../scripts/windows-icon.cjs');

// Only synthetic installer inputs are written to the disposable directory.
function fixture(t) {
  const dist = path.resolve(__dirname, '../dist');
  fs.mkdirSync(dist, { recursive: true });
  const root = fs.mkdtempSync(path.join(dist, 'setup-test-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  return root;
}

test('Windows packages keep both launchers together and include each remaining file once across batches', t => {
  const root = fixture(t);
  const backend = 'resources/swarm-backend/';
  fs.mkdirSync(path.join(root, backend), { recursive: true });
  const launchers = ['workswarm.exe', 'openjiuwen-team-mcp.exe'].map(name => backend + name);
  fs.writeFileSync(path.join(root, launchers[0]), 'synthetic');
  fs.writeFileSync(path.join(root, 'main.exe'), 'synthetic');
  assert.throws(() => planParts(root), /Incomplete desktop runtime/);
  fs.writeFileSync(path.join(root, launchers[1]), 'synthetic');
  const assets = Array.from({ length: 651 }, (_, i) => backend + i + '.txt');
  for (const filename of assets) fs.writeFileSync(path.join(root, filename), 'synthetic');

  const [first, ...rest] = planParts(root);
  assert.deepEqual(first.sort(), launchers.sort());
  assert.ok(rest.length > 1);
  assert.deepEqual(rest.flat().sort(), ['main.exe', ...assets].sort());
});

test('both launchers check the files in each part before extracting the next one', () => {
  const parts = [
    { archive: 'part-0.7z', files: ['resources/swarm-backend/workswarm.exe'] },
    { archive: 'part-1.7z', files: ['resources/app.asar', 'Desktop Client.exe'] },
  ];
  for (const [dir, failure] of [['$INSTDIR', 'failed'], ['\\\\?\\$setupStage', 'stageFailed']]) {
    const script = unpackInstructions(parts, dir, failure);
    const split = script.indexOf('!insertmacro unpackPart "part-1.7z" 2 2');
    assert.ok(split > 0);
    assert.ok(script.slice(0, split).includes('IfFileExists "' + dir + '\\resources\\swarm-backend\\workswarm.exe"'));
    assert.ok(script.slice(split).includes('IfFileExists "' + dir + '\\Desktop Client.exe"'));
    assert.equal(script.split('Goto ' + failure).length - 1, 3);
  }
});

test('setup finishes cancellable extraction before uninstall and registers only after publication', () => {
  const template = fs.readFileSync(path.join(nsisTemplatesDir, 'installSection.nsh'), 'utf8');
  const section = installSection(template);
  assert.match(section, /Call prepareSetup[\s\S]+uninstallOldVersion SHELL_CONTEXT[\s\S]+publishSetup[\s\S]+registryAddInstallInfo/);
  assert.doesNotMatch(section, /!insertmacro installApplicationFiles/);
  assert.throws(() => installSection(template.replace('!insertmacro registryAddInstallInfo', '')), /Unsupported/);
});

test('Windows packaging replaces the existing icon group and preserves other executable resources', async t => {
  const root = fixture(t);
  const exe = NtExecutable.createEmpty(false, false);
  const resources = NtExecutableResource.from(exe);
  const logo = fs.readFileSync(path.resolve(__dirname, '..', build.win.icon));
  const images = Data.IconFile.from(logo).icons.map(item => item.data);
  Resource.IconGroupEntry.replaceIconsForResource(resources.entries, 1, 1033, [images[0]]);
  const marker = Buffer.from('synthetic integrity metadata');
  resources.entries.push({ type: 'INTEGRITY', id: 'ELECTRONASAR', lang: 1033, codepage: 0, bin: marker });
  resources.outputResource(exe);
  const file = path.join(root, 'demo.exe');
  fs.writeFileSync(file, Buffer.from(exe.generate()));
  fs.mkdirSync(path.join(root, 'resources'));
  const icon = build.extraResources.find(item => item.from === build.win.icon);
  fs.writeFileSync(path.join(root, 'resources', icon.to), logo);

  await setWindowsIcon({ electronPlatformName: 'win32', appOutDir: root, packager: { appInfo: { productFilename: 'demo' } } });
  const { entries } = NtExecutableResource.from(NtExecutable.from(fs.readFileSync(file)));
  const groups = Resource.IconGroupEntry.fromEntries(entries);
  assert.equal(groups.length, 1);
  const actual = groups[0].getIconItemsFromEntries(entries);
  assert.deepEqual(actual.map(item => item.bin), images.map(item => item.bin));
  assert.deepEqual(Buffer.from(entries.find(item => item.type === 'INTEGRITY').bin), marker);
});
