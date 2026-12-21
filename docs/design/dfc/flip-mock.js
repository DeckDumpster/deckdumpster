// Flip button mock: paste into the console on a double-faced card's page (/card/fin/398), or with
// its modal open. The button is relabelled again after each flip. Nothing is saved.
(async () => {
  const css = await fetch('https://raw.githubusercontent.com/DeckDumpster/deckdumpster/' + (window.MOCK_REF || 'design/cube-tweaks') + '/docs/design/dfc/marker.css').then(r => r.text());
  document.head.insertAdjacentHTML('beforeend', `<style>${css}</style>`);
  const label = () => {
    const button = document.querySelector('.flip');
    if (!button || button.querySelector('.dfc')) return;
    const title = button.closest('.cardsheet')?.querySelector('.ctitle h2') || document.querySelector('#name span');
    const faces = (window.MOCK_NAME || document.title.replace(/ — deckdumpster$/, '')).split(' // ');
    const back = title.textContent.trim() === faces[1];
    const other = document.createElement('span');
    other.textContent = faces[back ? 0 : 1];
    button.innerHTML = `<i class="ms ms-dfc-${back ? 'front' : 'back'} dfc" aria-hidden="true"></i>`;
    button.append(other);
    button.setAttribute('aria-label', `Show ${other.textContent}`);
  };
  label();
  new MutationObserver(label).observe(document.body, {childList: true, subtree: true});
})();
