'use strict';

const fs = require('node:fs/promises');
const path = require('node:path');
const { Data, NtExecutable, NtExecutableResource, Resource } = require('resedit');

// Keep icon editing independent of signing. The Windows shortcuts and Apps
// list both use the first icon group embedded in the installed executable.
module.exports = async function setWindowsIcon({ electronPlatformName, appOutDir, packager }) {
  if (electronPlatformName !== 'win32') return;
  const file = path.join(appOutDir, packager.appInfo.productFilename + '.exe');
  const logo = Data.IconFile.from(await fs.readFile(path.join(appOutDir, 'resources', 'logo.ico')));
  const exe = NtExecutable.from(await fs.readFile(file));
  const resources = NtExecutableResource.from(exe);
  const groups = Resource.IconGroupEntry.fromEntries(resources.entries);
  if (!groups.length || !logo.icons.length) throw new Error('Missing Windows application icon');
  const icons = logo.icons.map(item => item.data);
  for (const { id, lang } of groups) {
    Resource.IconGroupEntry.replaceIconsForResource(resources.entries, id, lang, icons);
  }
  resources.outputResource(exe);
  await fs.writeFile(file, Buffer.from(exe.generate()));
};
