const THEME_STORAGE_KEY = 'wisp-theme';
const THEME_COLORS = { dark: '#161513', light: '#F8F5F0' };
const THEME_BUTTONS = '.theme-btn[data-theme-choice]';
const DARK_SCHEME = '(prefers-color-scheme: dark)';
let currentThemePref;

function storedThemePreference() {
  let saved;
  try {
    saved = localStorage.getItem(THEME_STORAGE_KEY);
  } catch {}
  return saved;
}

function prefersDarkScheme() {
  let matches = false;
  try {
    matches = window.matchMedia(DARK_SCHEME).matches;
  } catch {}
  return matches;
}

function applyThemePreference(pref, persist = true) {
  currentThemePref = pref === 'light' || pref === 'dark' ? pref : 'auto';
  const dark = currentThemePref === 'dark' || (currentThemePref === 'auto' && prefersDarkScheme());
  const effective = dark ? 'dark' : 'light';
  try {
    const root = document.documentElement;
    if (currentThemePref === 'auto') root.removeAttribute('data-theme');
    else root.setAttribute('data-theme', currentThemePref);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', THEME_COLORS[effective]);
    if (persist) localStorage.setItem(THEME_STORAGE_KEY, currentThemePref);
  } catch {}
  document.querySelectorAll(THEME_BUTTONS).forEach(btn => {
    const active = btn.dataset.themeChoice === effective;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', String(active));
  });
}

function bindThemeControls() {
  applyThemePreference(storedThemePreference(), false);
  document.querySelectorAll(THEME_BUTTONS).forEach(btn => {
    btn.addEventListener('click', () => applyThemePreference(btn.dataset.themeChoice));
  });
  try {
    window.matchMedia(DARK_SCHEME).addEventListener('change', () => {
      applyThemePreference(currentThemePref, false);
    });
  } catch {}
}

applyThemePreference(storedThemePreference(), false);
