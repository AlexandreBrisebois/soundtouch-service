import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / 'app' / 'templates' / 'index.html'
NODE = shutil.which('node')

HARNESS = r'''
const assert = require('node:assert/strict');
const vm = require('node:vm');
function page({ stored = null, systemDark = false, meta = true, matchMedia = true,
                storage = true, buttons = false } = {}) {
  const attrs = {}, store = {}, metaContent = {}, listeners = {}, clicks = [];
  if (stored !== null) store['wisp-theme'] = stored;
  const inPage = [];
  const themeButtons = (buttons ? ['light', 'dark'] : []).map(choice => ({
    dataset: { themeChoice: choice }, classes: {}, attrs: {},
    classList: { toggle(name, on) { this.owner.classes[name] = on; } },
    setAttribute(name, value) { this.attrs[name] = value; },
    addEventListener(name, handler) { if (name === 'click') clicks.push(handler); },
  }));
  themeButtons.forEach(button => { button.classList.owner = button; });
  const system = { matches: systemDark, addEventListener: (name, handler) => { listeners[name] = handler; } };
  const context = vm.createContext({
    process,
    document: {
      documentElement: {
        setAttribute: (name, value) => { attrs[name] = value; },
        removeAttribute: name => { delete attrs[name]; },
      },
      querySelector: selector => (meta && selector === 'meta[name="theme-color"]'
        ? { setAttribute: (name, value) => { metaContent[name] = value; } } : null),
      querySelectorAll: selector => (selector === '.theme-btn[data-theme-choice]' ? inPage : []),
    },
    window: matchMedia ? { matchMedia: query => {
      assert.equal(query, '(prefers-color-scheme: dark)');
      return system;
    } } : {},
    localStorage: storage ? {
      getItem: key => (key in store ? store[key] : null),
      setItem: (key, value) => { store[key] = value; },
    } : undefined,
  });
  return { context, attrs, store, metaContent, listeners, clicks, system, themeButtons,
           render: () => inPage.push(...themeButtons),
           run: code => vm.runInContext(code, context) };
}
const load = options => { const p = page(options); p.run(SOURCE); p.render(); return p; };
const pressed = p => p.themeButtons.map(b => [b.attrs['aria-pressed'], b.classes.active]);
const LIGHT = '#F8F5F0', DARK = '#161513';
'''


def run(body, source):
    assert NODE, 'Node is required to run the UI tests'
    script = f'const SOURCE = {json.dumps(source)};\n' + HARNESS + body
    result = subprocess.run([NODE, '-'], input=script, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def source():
    return (ROOT / 'app' / 'static' / 'theme.js').read_text()


BOOT = r'''
for (const [options, attribute, color] of [
  [{}, undefined, LIGHT],
  [{ systemDark: true }, undefined, DARK],
  [{ stored: 'dark' }, 'dark', DARK],
  [{ stored: 'light', systemDark: true }, 'light', LIGHT],
  [{ stored: 'sepia', systemDark: true }, undefined, DARK],
  [{ matchMedia: false }, undefined, LIGHT],
]) {
  const p = load(options);
  assert.equal(p.attrs['data-theme'], attribute, JSON.stringify(options));
  assert.equal(p.metaContent.content, color, JSON.stringify(options));
  assert.equal(p.store['wisp-theme'], options.stored ?? undefined, 'loading never saves');
}
'''


def test_stored_or_system_theme_is_applied_as_the_page_loads():
    run(BOOT, source())


def test_blocked_storage_or_a_missing_color_tag_still_applies_and_saves():
    run(r'''
const blocked = load({ storage: false, systemDark: true });
assert.equal(blocked.metaContent.content, DARK);
blocked.run("applyThemePreference('light')");
assert.equal(blocked.attrs['data-theme'], 'light');
const untagged = load({ meta: false });
untagged.run("applyThemePreference('dark')");
assert.equal(untagged.store['wisp-theme'], 'dark');
''', source())


def test_an_explicit_choice_is_saved_and_auto_follows_the_system_again():
    run(r'''
const p = load({ stored: 'dark' });
p.run("applyThemePreference('nonsense')");
assert.equal(p.store['wisp-theme'], 'auto');
assert.equal(p.attrs['data-theme'], undefined);
assert.equal(p.metaContent.content, LIGHT);
''', source())


def test_buttons_show_the_effective_theme_and_choose_it():
    run(r'''
const p = load({ buttons: true, systemDark: true });
p.run('bindThemeControls()');
assert.deepEqual(pressed(p), [['false', false], ['true', true]]);
assert.equal(p.store['wisp-theme'], undefined, 'binding never saves');
assert.equal(p.clicks.length, 2);
p.clicks[0]();
assert.equal(p.store['wisp-theme'], 'light');
assert.deepEqual(pressed(p), [['true', true], ['false', false]]);
''', source())


@pytest.mark.parametrize('stored,expected,saved', [(None, '#161513', None), ('light', '#F8F5F0', 'light')])
def test_a_system_change_is_followed_only_on_auto(stored, expected, saved):
    run(f'''
const p = load({{ stored: {json.dumps(stored)} }});
p.run('bindThemeControls()');
p.system.matches = true;
p.listeners.change();
assert.equal(p.metaContent.content, {json.dumps(expected)});
assert.equal(p.store['wisp-theme'], {json.dumps(saved)} ?? undefined);
''', source())


def test_a_system_without_change_events_still_binds():
    run(r'''
const p = load({ matchMedia: false, buttons: true });
p.run('bindThemeControls()');
assert.equal(p.clicks.length, 2);
''', source())


def test_the_page_applies_the_theme_before_the_styles_load():
    head = TEMPLATE.read_text().split('</head>')[0]
    tag = '<script src="/app-static/theme.js"></script>'
    assert re.search(re.escape(tag), head)
    assert head.index('name="theme-color"') < head.index(tag) < head.index('rel="stylesheet"')
