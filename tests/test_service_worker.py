from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')

HARNESS = r'''
const assert = require('node:assert/strict');
const handlers = {};
const stored = new Map();
globalThis.self = { addEventListener: (name, handler) => { handlers[name] = handler; } };
globalThis.caches = {
  open: async name => ({ addAll: async urls => { stored.set(name, [...(stored.get(name) || []), ...urls]); } }),
  match: async request => [...stored.values()].flat().includes(request.url) ? 'cached ' + request.url : undefined,
};
require('./app/static/sw.js');
const dispatch = async (name, extra) => {
  let pending;
  handlers[name]({ ...extra, waitUntil: p => { pending = p; }, respondWith: p => { pending = p; } });
  assert.ok(pending, name + ' was left unhandled');
  return pending;
};
'''


def run(body):
    assert NODE, 'Node is required to run the UI tests'
    script = HARNESS + '\n(async()=>{\n' + body + '\n})().catch(e=>{console.error(e);process.exitCode=1;});'
    result = subprocess.run([NODE, '-'], input=script, cwd=ROOT, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_install_stores_the_app_shell_for_offline_use():
    run('''
await dispatch('install');
assert.deepEqual([...stored], [['soundtouch-v1', ['/', '/app-static/manifest.json', '/app-static/icon.png', '/app-static/theme.js']]]);
''')


def test_network_is_preferred_and_the_cached_shell_is_used_only_when_it_fails():
    run('''
await dispatch('install');
const request = { url: '/' };
globalThis.fetch = async asked => 'live ' + asked.url;
assert.equal(await dispatch('fetch', { request }), 'live /');
globalThis.fetch = async () => { throw new Error('offline'); };
assert.equal(await dispatch('fetch', { request }), 'cached /');
''')
