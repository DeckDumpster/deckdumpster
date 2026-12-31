// Friends: the Cards tab (friends-cards.js) and People, which is the invite link, who
// is asking, and a switch for each friend. Every write there answers with the whole
// page, which is drawn again.

const main = document.querySelector('main');
const $ = id => document.getElementById(id);
const shown = p => DD.esc(p.name || 'No name');
const called = p => p.name || 'this person';
let view, link, cards;

function tab(name) {
  for (const b of main.querySelectorAll('[role="tab"]')) b.setAttribute('aria-selected', String(b.dataset.tab === name));
  $('cards').hidden = name !== 'cards';
  $('people').hidden = name !== 'people';
}

function showCards(mine, params) {
  tab('cards');
  cards.show(mine, params);
}

function showPeople() {
  tab('people');
  history.replaceState(null, '', '?tab=people');
}

async function send(method, url, body) {
  const res = await fetch(url, {
    method, headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error);
  return data;
}

// One write, then the page as it now stands. A refusal is said, and the page read again.
async function change(method, url, body) {
  try {
    view = await send(method, url, body);
  } catch (error) {
    DD.toast(error.message);
    view = await send('GET', '/api/friends');
  }
  draw();
}

function draw() {
  $('asking').hidden = !view.requests.length;
  main.querySelector('.tabs .dot').hidden = !view.requests.length;
  DD.waiting(view.requests.length);
  $('requests').innerHTML = view.requests.map(p => `<div class="person" data-id="${p.id}">
    <span class="who"><b>${shown(p)}</b><span class="small muted">${DD.esc(p.email)}</span>${p.you_see ? '<span class="small muted">Lets you see theirs</span>' : ''}</span>
    <button type="button" class="btn btn-ghost" data-do="ignore">Ignore</button>
    <button type="button" class="btn btn-primary" data-do="allow">Allow</button></div>`).join('');
  $('friends').hidden = !view.friends.length;
  $('none').hidden = !!view.friends.length;
  $('find').hidden = !view.friends.length;
  $('friends').innerHTML = view.friends.map(p => `<div class="person" data-id="${p.id}">
    <span class="who"><b>${shown(p)}</b>${p.you_see ? '<span class="small muted">You see theirs</span>'
      : p.asked ? '<span class="small muted">Asked</span>'
        : '<button type="button" class="askthem" data-do="ask">Ask to see theirs</button>'}</span>
    <span class="small muted">Sees yours</span>
    <button type="button" class="switch" role="switch" data-do="switch" aria-checked="${p.sees_yours}" aria-label="${DD.esc(called(p))} sees your cards"></button>
    <button type="button" class="btn btn-icon btn-ghost" data-do="more" aria-label="More for ${DD.esc(called(p))}" aria-haspopup="menu">⋯</button></div>`).join('');
  $('seen-as').textContent = view.name ? `Friends see you as ${view.name}.` : 'You have no name yet.';
  find();
}

function find() {
  const wanted = $('find').value.trim().toLowerCase();
  for (const row of $('friends').children) row.hidden = !row.querySelector('b').textContent.toLowerCase().includes(wanted);
}

// A sheet that asks before doing: Replace and Remove.
function confirm(title, text, verb, run) {
  const sheet = DD.sheet(`<h2>${DD.esc(title)}</h2><p>${DD.esc(text)}</p>
    <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="button" class="btn btn-primary" id="confirm">${DD.esc(verb)}</button></div>`);
  sheet.el.querySelector('#confirm').addEventListener('click', () => { sheet.close(); run(); });
}

// The first invite needs a name. `then` runs once there is one.
function askName(then) {
  const sheet = DD.sheet(`<form><h2>Choose a name</h2>
    <label><span class="label">Your name</span><input class="field" name="name" required autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="What friends call you"></label>
    <p class="small muted">Friends see this. 2 to 20 letters, numbers, - or _.</p>
    <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button class="btn btn-primary">Save</button></div></form>`);
  sheet.el.querySelector('form').addEventListener('submit', async e => {
    e.preventDefault();
    try {
      view.name = (await send('PUT', '/api/name', { name: e.target.elements.name.value.trim() })).name;
    } catch (error) {
      DD.toast(error.message);
      return;
    }
    sheet.close();
    draw();
    await then();
  });
}

// The link is read before the button is pressed: a browser copies only straight from a press.
async function readLink() {
  link = location.origin + '/invite/' + (await send('POST', '/api/friends/link')).token;
}

async function copy() {
  await navigator.clipboard.writeText(link);
  DD.toast('Link copied');
}

function replace() {
  confirm('Replace the link?', 'The old link stops working. Your friends and waiting requests stay.', 'Replace', async () => {
    link = location.origin + '/invite/' + (await send('POST', '/api/friends/link/replace')).token;
    DD.toast('Link replaced. Copy the new one.');
  });
}

function act(button) {
  const id = button.closest('.person').dataset.id;
  const person = [...view.requests, ...view.friends].find(p => p.id === id);
  const url = `/api/friends/${id}`;
  const does = {
    allow: () => change('POST', `${url}/allow`),
    ignore: () => change('POST', `${url}/ignore`),
    ask: () => (view.name ? change('POST', '/api/friends/ask', { id })
      : askName(() => change('POST', '/api/friends/ask', { id }))),
    switch: () => change('PUT', url, { sees_yours: button.getAttribute('aria-checked') !== 'true' }),
    more: () => DD.menu(button, [{
      label: 'Remove', danger: true,
      onSelect: () => confirm(`Remove ${called(person)}?`, 'Neither of you will see the other\'s cards.', 'Remove',
        () => change('DELETE', url)),
    }]),
  };
  does[button.dataset.do]();
}

async function start() {
  const res = await fetch('/api/friends');
  const data = await res.json();
  if (!res.ok) {
    $('refused').textContent = data.error;
    $('refused').hidden = false;
    return;
  }
  view = data;
  main.append($('page').content.cloneNode(true));
  draw();
  cards = DD.friendsCards($('cards'));
  const params = new URLSearchParams(location.search);
  const mine = params.get('see') === 'mine';
  // Cards first, once there is anyone's to see.
  const opens = params.get('tab') || (view.friends.some(f => f.you_see) ? 'cards' : 'people');
  if (mine || opens === 'cards') showCards(mine, params);
  else tab('people');
  main.querySelector('[data-tab="cards"]').addEventListener('click', () => showCards(false));
  main.querySelector('[data-tab="people"]').addEventListener('click', showPeople);
  $('preview').addEventListener('click', () => showCards(true));
  if (view.name) await readLink();
  $('copy').addEventListener('click', () => {
    if (link) copy();
    else if (!view.name) askName(async () => { await readLink(); DD.toast('Now copy your invite link.'); });
  });
  $('replace').addEventListener('click', () => (view.name ? replace() : askName(replace)));
  $('find').addEventListener('input', find);
  main.addEventListener('click', e => {
    const button = e.target.closest('.person [data-do]');
    if (button) act(button);
  });
}

start();
