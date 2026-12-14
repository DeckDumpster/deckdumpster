// Theme: dark by default; the user may choose light or system in Settings.
// Load in <head> before the stylesheet paints, so a light-theme user never sees a dark flash.
(function () {
  const KEY = 'dd-theme';
  const media = matchMedia('(prefers-color-scheme: light)');
  function apply() {
    const pref = localStorage.getItem(KEY) || 'dark';
    const light = pref === 'light' || (pref === 'system' && media.matches);
    if (light) document.documentElement.setAttribute('data-theme', 'light');
    else document.documentElement.removeAttribute('data-theme');
  }
  media.addEventListener('change', apply);
  apply();
  window.ddTheme = {
    get: () => localStorage.getItem(KEY) || 'dark',
    set: v => { localStorage.setItem(KEY, v); apply(); },
  };
})();
