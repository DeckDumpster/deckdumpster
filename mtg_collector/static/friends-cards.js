// Friends, Cards: one line a printing with its owners' lines under it, read from
// /api/friends/cards. With `mine` it is what friends see of your own cards.
// The search, the sort and the filters are kept in the URL.

(function () {
  const esc = DD.esc;
  const FILTERS = ['q', 'sort', 'friend', 'finish', 'condition', 'language', 'min_free'];
  const title = word => word[0].toUpperCase() + word.slice(1);

  function cardsTab(host) {
    let mine = false, state = {}, answer = null, shown = [], asked = 0, timer = null;

    host.innerHTML = `<div class="controls">
        <p id="mine" hidden>What friends see: your own cards.</p>
        <form role="search"><input class="field" name="q" type="search" aria-label="Search friends' cards" placeholder="Search (t:creature c:r)" autocomplete="off" autocapitalize="off" spellcheck="false"></form>
        <div class="chips wrap">
          <button type="button" class="chip" data-chip="friend" aria-haspopup="menu"></button>
          <button type="button" class="chip" data-chip="free" aria-pressed="false">Free</button>
          <button type="button" class="chip" data-chip="least"></button>
          <button type="button" class="chip" data-chip="finish" aria-haspopup="menu"></button>
          <button type="button" class="chip" data-chip="more" aria-haspopup="menu"></button>
        </div>
        <div class="sortrow"><span class="muted">Sort by</span><span class="seg" role="group" aria-label="Sort by">
          <button type="button" data-sort="name">Name</button><button type="button" data-sort="price">Price</button></span></div>
      </div>
      <div id="waiting"></div>
      <p class="muted" id="said" role="status"></p>
      <div class="people" id="results"></div>
      <button type="button" class="btn" id="showmore" hidden>Show more</button>`;
    const $ = id => host.querySelector('#' + id);
    const chip = name => host.querySelector(`[data-chip="${name}"]`);
    const box = host.querySelector('input[name="q"]');

    function address() {
      const url = new URLSearchParams(mine ? { see: 'mine' } : { tab: 'cards' });
      for (const key of FILTERS) if (state[key]) url.set(key, state[key]);
      history.replaceState(null, '', '?' + url);
    }

    function query(more) {
      const params = new URLSearchParams(mine ? { mine: '1' } : {});
      for (const key of FILTERS) if (state[key]) params.set(key, state[key]);
      if (more) params.set('offset', shown.length);
      return params;
    }

    function drawControls() {
      $('mine').hidden = !mine;
      const free = Number(state.min_free || 0);
      const sort = answer?.sort ?? state.sort ?? 'name';
      for (const b of host.querySelectorAll('[data-sort]')) b.setAttribute('aria-pressed', String(b.dataset.sort === sort));
      const friend = answer?.friends.find(f => f.id === state.friend);
      chip('friend').hidden = mine;
      const label = (name, text, pressed) => {
        chip(name).textContent = text;
        if (pressed !== undefined) chip(name).setAttribute('aria-pressed', String(pressed));
      };
      label('friend', `${friend ? friend.name || 'No name' : 'Everyone'} ▾`, !!state.friend);
      label('free', free === 1 ? '✓ Free' : 'Free', free === 1);
      label('least', free > 1 ? `At least ${free}` : 'At least…', free > 1);
      label('finish', `${state.finish ? title(state.finish) : 'Finish'} ▾`, !!state.finish);
      label('more', `${[state.condition, state.language].filter(Boolean).join(', ') || 'More'} ▾`, !!(state.condition || state.language));
    }

    // One owner's line: what the copies are, how many, and how many of them are free.
    function ownerLine(line) {
      const what = [line.condition, ['nonfoil', 'proxy'].includes(line.finish) ? '' : line.finish,
        line.language === 'English' ? '' : line.language].filter(Boolean).join(', ');
      const proxy = line.finish === 'proxy' ? ' <span class="badge">Proxy</span>' : '';
      const listed = line.listed ? ` <span class="badge badge-warn">${line.listed < line.count ? `${line.listed} ` : ''}Listed</span>` : '';
      return `<span class="own"><b>${esc(line.name || 'No name')}</b> ${esc(what)}${proxy}${listed}</span>
        <span class="num own">${line.count} · <span class="${line.free ? 'free' : 'muted'}">${line.free} free</span></span>`;
    }

    const result = (card, i) => `<div class="fcard" data-i="${i}">
      <button type="button" class="open">${DD.cardName(card)}</button><span class="num">${DD.money(card.price)}</span>
      <span class="small muted">${esc(card.set_code.toUpperCase())} ${esc(card.collector_number)} · ${esc(title(card.rarity || ''))}</span><span></span>
      ${card.owners.map(ownerLine).join('')}</div>`;

    // Whose cards are not all here, of the people being shown.
    function waiting() {
      const people = answer.friends.filter(f => !state.friend || f.id === state.friend);
      const who = f => esc(f.name || 'No name');
      return people.filter(f => f.state !== 'ready').map(f => `<p>${f.state === 'copying'
        ? `${mine ? 'Your' : `${who(f)}'s`} cards are copying.`
        : `${mine ? 'You have' : `${who(f)} has`} no cards here yet.`}</p>`).join('');
    }

    function drawResults() {
      $('waiting').innerHTML = waiting();
      $('results').innerHTML = shown.map(result).join('');
      $('results').hidden = !shown.length;
      $('showmore').hidden = !answer.more;
      $('said').textContent = shown.length ? ''
        : !mine && !answer.friends.length ? 'Nobody lets you see their cards yet.'
          : answer.friends.some(f => f.state === 'ready') ? 'No cards match.' : '';
    }

    async function load(more = false) {
      clearTimeout(timer);
      const turn = ++asked;
      address();
      drawControls();
      let got;
      try {
        got = await DD.fetchJson('/api/friends/cards?' + query(more), undefined, "friends' cards");
      } catch (error) {
        if (turn !== asked) return;
        // Someone switched off since the page was opened: back to everyone.
        if (state.friend && !answer?.friends.some(f => f.id === state.friend && f.state === 'ready')) {
          delete state.friend;
          DD.toast(error.message);
          load();
          return;
        }
        shown = [];
        $('results').hidden = true;
        $('showmore').hidden = true;
        $('waiting').innerHTML = '';
        $('said').textContent = error.message;
        return;
      }
      if (turn !== asked) return;
      answer = got;
      shown = more ? [...shown, ...got.cards] : got.cards;
      drawControls();
      drawResults();
    }

    function set(key, value) {
      if (value) state[key] = value;
      else delete state[key];
      load();
    }

    const radios = (key, any, values, say = title) => [['', any], ...values.map(v => [v, say(v)])]
      .map(([value, label]) => ({ label, checked: (state[key] || '') === value, onSelect: () => set(key, value) }));

    async function filterMenu(anchor, items) {
      let options;
      try {
        options = await DD.fetchJson(`/api/friends/cards/options${mine ? '?mine=1' : ''}`, undefined, 'the filters');
      } catch (error) {
        DD.toast(error.message);
        return;
      }
      DD.menu(anchor, items(options));
    }

    function atLeast(anchor) {
      const sheet = DD.sheet(`<form class="sheet-form"><h2>At least so many free</h2>
        <label><span class="label">Copies one friend has free</span><input class="field num" name="n" type="number" min="1" max="999" step="1" required value="${Number(state.min_free) > 1 ? Number(state.min_free) : 2}"></label>
        <div class="foot"><button type="button" class="btn btn-ghost" data-any>Any number</button><button type="submit" class="btn btn-primary">Show</button></div></form>`, anchor);
      const done = value => { sheet.close(); set('min_free', value); };
      sheet.el.querySelector('[data-any]').addEventListener('click', () => done(''));
      sheet.el.querySelector('form').addEventListener('submit', e => { e.preventDefault(); done(e.target.elements.n.value); });
    }

    const chips = {
      friend: b => DD.menu(b, radios('friend', 'Everyone', (answer?.friends ?? []).map(f => f.id),
        id => answer.friends.find(f => f.id === id).name || 'No name')),
      free: () => set('min_free', state.min_free === '1' ? '' : '1'),
      least: atLeast,
      finish: b => filterMenu(b, o => radios('finish', 'Any finish', o.finishes)),
      more: b => filterMenu(b, o => [
        { heading: 'Condition' }, ...radios('condition', 'Any condition', o.conditions),
        { heading: 'Language' }, ...radios('language', 'Any language', o.languages),
      ]),
    };

    host.addEventListener('click', e => {
      const button = e.target.closest('button');
      const card = e.target.closest('.fcard');
      if (button?.dataset.chip) chips[button.dataset.chip](button);
      else if (button?.dataset.sort) set('sort', button.dataset.sort === 'name' ? '' : button.dataset.sort);
      else if (button?.id === 'showmore') load(true);
      else if (card) {
        const c = shown[card.dataset.i];
        DD.card.modal({ ...c, set: c.set_code.toUpperCase(), cn: c.collector_number }, null, { opener: card.querySelector('.open') });
      }
    });
    host.querySelector('form').addEventListener('submit', e => { e.preventDefault(); set('q', box.value.trim()); });
    box.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(() => set('q', box.value.trim()), 300);
    });

    return {
      // Show the tab, with `own` for what friends see, over the filters in `params`.
      show(own, params = new URLSearchParams()) {
        mine = own;
        state = Object.fromEntries(FILTERS.filter(k => params.get(k)).map(k => [k, params.get(k)]));
        box.value = state.q || '';
        answer = null;
        shown = [];
        $('results').innerHTML = $('waiting').innerHTML = '';
        $('results').hidden = $('showmore').hidden = true;
        $('said').textContent = 'Loading…';
        load();
      },
    };
  }

  DD.friendsCards = cardsTab;
})();
