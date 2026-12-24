'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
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
      if (/[$"*?\r\n]/.test(name) || entry.isSymbolicLink()) throw new Error('Unsupported desktop asset path');
      if (entry.isDirectory()) {
        visit(name + '/');
        continue;
      }
      if (!entry.isFile()) throw new Error('Unexpected desktop asset type');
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
  const archives = [];
  for (const [index, files] of parts.entries()) {
    const archive = path.join(outDir, 'part-' + index + '.7z');
    const list = archive + '.lst';
    fs.writeFileSync(list, files.join('\n'), { flag: 'wx' });
    const options = index === 0 ? ['-mf=off', '-md=160m'] : ['-md=16m'];
    execFileSync(path7za, ['a', '-t7z', '-mx=5', '-ms=on', '-mmt=2', '-mtm=off', '-scsUTF-8',
      ...options, archive, '@' + list], { cwd: root, windowsHide: true });
    archives.push({ archive, files });
  }
  return archives;
}

function unpackInstructions(parts, destination, failureLabel) {
  const lines = [];
  for (const [index, { archive, files }] of parts.entries()) {
    lines.push('!insertmacro unpackPart "' + archive + '" ' + (index + 1) + ' ' + parts.length);
    for (const file of files) {
      lines.push('IfFileExists "' + destination + '\\' + file.replaceAll('/', '\\') + '" +2 0', 'Goto ' + failureLabel);
    }
  }
  return lines.join('\n');
}

module.exports = { planParts, packParts, unpackInstructions };
