#!/usr/bin/env node
'use strict';

const { execFileSync, spawnSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { version } = require('./package.json');

// SHA-256 digests of the archives published in astral-sh/uv's GitHub release.
const uvVersion = '0.14.0';
const builds = {
  'win32-x64': ['uv-x86_64-pc-windows-msvc.zip', '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f'],
  'darwin-x64': ['uv-x86_64-apple-darwin.tar.gz', '07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45'],
  'darwin-arm64': ['uv-aarch64-apple-darwin.tar.gz', '9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1'],
};

async function ensureUv(cache, platform) {
  const build = builds[platform];
  if (!build) throw new Error('KritaRelay requires Windows x64 or macOS (Intel or Apple silicon).');
  const [archive, digest] = build;
  const windows = platform === 'win32-x64';
  const name = windows ? 'uv.exe' : 'uv';
  const dir = path.join(cache, uvVersion, platform);
  const executable = path.join(dir, name);
  if (fs.existsSync(executable)) return executable;

  console.error('KritaRelay: preparing uv and Python for the first run…');
  const url = 'https://releases.astral.sh/github/uv/releases/download/' + uvVersion + '/' + archive;
  const response = await fetch(url, { signal: AbortSignal.timeout(120000) });
  if (!response.ok) throw new Error('Cannot download uv (' + response.status + ') from ' + url);
  const bytes = Buffer.from(await response.arrayBuffer());
  if (createHash('sha256').update(bytes).digest('hex') !== digest) {
    throw new Error('uv download failed SHA-256 verification.');
  }

  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  const staging = fs.mkdtempSync(path.join(dir, 'install-'));
  try {
    const file = path.join(staging, archive);
    fs.writeFileSync(file, bytes);
    const tar = windows ? path.join(process.env.SystemRoot, 'System32', 'tar.exe') : '/usr/bin/tar';
    const member = windows ? name : archive.replace(/\.tar\.gz$/, '') + '/uv';
    execFileSync(tar, ['-xf', file, '-C', staging, member], { windowsHide: true });
    // Publish only the verified executable, even when two agents start at once.
    try {
      fs.renameSync(path.join(staging, member), executable);
    } catch (error) {
      if (!fs.existsSync(executable)) throw error;
    }
  } finally {
    fs.rmSync(staging, { recursive: true, force: true });
  }
  return executable;
}

function toolArgs(args) {
  return ['tool', 'run', '--isolated', '--no-config', '--no-env-file', '--managed-python',
    '--python', '3.13', '--from', 'krita-relay==' + version, 'krita-relay', ...args];
}

async function main() {
  const base = process.platform === 'win32' ? process.env.LOCALAPPDATA : path.join(os.homedir(), 'Library', 'Caches');
  if (!base || !path.isAbsolute(base)) throw new Error('Cannot locate the user cache directory.');
  const cache = path.join(base, 'krita-relay-npm');
  const uv = await ensureUv(cache, process.platform + '-' + process.arch);
  const result = spawnSync(uv, toolArgs(process.argv.slice(2)), {
    stdio: 'inherit',
    env: {
      ...process.env,
      UV_CACHE_DIR: path.join(cache, 'cache'),
      UV_PYTHON_INSTALL_DIR: path.join(cache, 'python'),
      UV_PYTHON_NO_REGISTRY: '1',
    },
  });
  if (result.error) throw result.error;
  process.exitCode = result.status ?? 1;
}

if (require.main === module) {
  main().catch(error => {
    console.error('KritaRelay:', error.message, error.cause?.message ?? '');
    process.exitCode = 1;
  });
}

module.exports = { ensureUv, toolArgs };
