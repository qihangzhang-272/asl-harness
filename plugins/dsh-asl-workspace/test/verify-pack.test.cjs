const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawnSync} = require('node:child_process');

test('verify-pack rejects missing or empty dist/client.js and accepts a non-empty bundle', async () => {
  const {verifyClientBundle} = await import('../verify-pack.mjs');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asl-dsh-pack-'));
  try {
    assert.throws(() => verifyClientBundle(tmp), /missing.*dist[\\/]+client\.js/);
    fs.mkdirSync(path.join(tmp, 'dist'), {recursive: true});
    fs.writeFileSync(path.join(tmp, 'dist', 'client.js'), '');
    assert.throws(() => verifyClientBundle(tmp), /empty/);
    fs.writeFileSync(path.join(tmp, 'dist', 'client.js'), 'console.log("ok");\n');
    const result = verifyClientBundle(tmp);
    assert.ok(result.size > 0);
  } finally {
    fs.rmSync(tmp, {recursive: true, force: true});
  }
});

test('prepack hook is declared in package.json and CLI exits non-zero when bundle is absent', () => {
  const pkgDir = path.resolve(__dirname, '..');
  const pkg = JSON.parse(fs.readFileSync(path.join(pkgDir, 'package.json'), 'utf8'));
  assert.equal(pkg.scripts.prepack, 'node verify-pack.mjs');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asl-dsh-cli-'));
  try {
    fs.copyFileSync(path.join(pkgDir, 'verify-pack.mjs'), path.join(tmp, 'verify-pack.mjs'));
    const run = spawnSync(process.execPath, [path.join(tmp, 'verify-pack.mjs')], {encoding: 'utf8'});
    assert.equal(run.status, 1);
    assert.match(run.stderr, /Cannot pack dsh-asl-workspace/);
  } finally {
    fs.rmSync(tmp, {recursive: true, force: true});
  }
});
