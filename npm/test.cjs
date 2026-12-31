'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { version } = require('./package.json');
const { ensureUv, toolArgs } = require('./krita-relay.cjs');

test('launch the matching PyPI release and keep CLI arguments intact', () => {
  const project = fs.readFileSync(path.join(__dirname, '..', 'pyproject.toml'), 'utf8');
  assert.equal(version, project.match(/^version = "([^"]+)"/m)[1]);
  const args = ['file', '+open', '图片 A & B.png', '--dry-run'];
  const command = toolArgs(args);
  assert.deepEqual(command.slice(command.indexOf('--from')), [
    '--from', 'krita-relay==' + version, 'krita-relay', ...args,
  ]);
});

test('reject unsupported platforms before downloading', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', () => assert.fail('unexpected download'));
  await assert.rejects(ensureUv('', 'win32-arm64'), /Windows x64/);
  assert.equal(fetch.mock.callCount(), 0);
});

test('reject corrupt archives before extracting or caching files', async t => {
  const cache = fs.mkdtempSync(path.join(os.tmpdir(), 'krita-relay-test-'));
  t.after(() => fs.rmSync(cache, { recursive: true, force: true }));
  t.mock.method(globalThis, 'fetch', async () => new Response('corrupt'));
  for (const platform of ['win32-x64', 'darwin-x64', 'darwin-arm64']) {
    await assert.rejects(ensureUv(cache, platform), /SHA-256/);
  }
  assert.deepEqual(fs.readdirSync(cache), []);
});
