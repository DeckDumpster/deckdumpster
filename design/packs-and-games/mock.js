// The mock-up's pages: a cube's drafts, one draft, a deck with its games, and the decks searched by them.
(async () => {
  const D = await (await fetch("/data.json")).json(), app = document.querySelector("#app"), esc = DD.esc;
  const [, page, id] = location.pathname.split("/");
  const S = JSON.parse(sessionStorage.getItem("mock") ?? "null") ?? { stage: "over" };
  const keep = () => sessionStorage.setItem("mock", JSON.stringify(S));
  const V = { pack: 1, seat: "all", tab: id === "201" || id === "202" ? "cards" : "games", q: new URLSearchParams(location.search).get("q") ?? "" };
  document.querySelector(".site").dataset.current = page === "cubes" || page === "drafts" ? "/cubes" : "/decks";
  const STAGES = [["picking", "Drafting"], ["building", "Bo still building"], ["over", "Over"], ["pulled", "Pulled"], ["back", "Put back"]];
  const PLAYERS = ["You", "Bo"], BADGE = ["badge-accent", "badge-friend"];
  const crop = (c) => c.picture.replace("/normal/", "/art_crop/");
  const pips = (colors) => `<span class="cost">${[...colors].map((c) => `<i class="ms ms-${c.toLowerCase()} ms-cost" aria-label="${c}"></i>`).join("")}</span>`;
  const badge = (words, kind) => `<span class="badge ${kind}">${esc(words)}</span>`;
  const at = (...stages) => stages.includes(S.stage);

  // A deck's state in the draft, by the stage the mock-up is at.
  const state = (seat) => at("picking") ? ["Drafting", "badge-warn"] : at("building") ? (seat ? ["Building", "badge-warn"] : ["Ready", "badge-ok"]) : at("pulled") ? (S.only != null && S.only !== seat ? ["Ready", "badge-ok"] : ["Pulled", "badge-other"]) : at("back") ? ["Put back", "badge-plain"] : ["Ready", "badge-ok"];
  const out = () => 23 * [0, 1].filter((s) => state(s)[0] === "Pulled").length;
  const sealed = () => at("picking", "building");
  function track(steps) { return `<ol class="track">${steps.map(([words, when]) => `<li class="${when}">${esc(words)}</li>`).join("")}</ol>`; }
  const ORDER = { Drafting: 0, Building: 1, Ready: 2, Pulled: 3, "Put back": 4 };
  const DATES = ["Drafted 28 Dec", "Built 28 Dec", "Ready", "Pulled 30 Dec", "Put back 31 Dec"], TODO = ["Drafting", "Building", "Ready", "Pulled", "Put back"];
  const deckTrack = (now) => track(TODO.map((words, i) => [i < ORDER[now] ? DATES[i] : words, i < ORDER[now] ? "" : i === ORDER[now] ? "now" : "later"]).filter(([w], i) => !(i === 2 && ORDER[now] > 2)));

  const GAMES = [
    { date: "1 Jan", mine: "Your Innistrad deck", deck: 201, vs: "Bo", with: "Bo’s Innistrad deck", link: "/decks/202", state: "Going on", where: "draft" },
    { date: "29 Dec", mine: "Your Innistrad deck", deck: 201, vs: "Bo", with: "Bo’s Innistrad deck", link: "/decks/202", state: "1 h 10 min", where: "draft" },
    { date: "2 Jan", mine: "Ritual + Fang", deck: 301, vs: "Bo", with: "Avarice + Shamble", state: "48 min", where: "packs" },
    { date: "20 Dec", mine: "Ritual + Fang", deck: 301, vs: "Cy", with: "Carnage + Pact", state: "35 min", where: "packs" },
    { date: "12 Dec", mine: "Ritual + Haunt", deck: 302, vs: "Bo", with: "Hollow + Fang", state: "52 min", where: "packs" },
  ];
  const games = (list, mine) => list.length ? `<ul class="rows games panel">${list.map((g) => `<li><a class="row" href="${g.state === "Going on" ? "#" : g.link ?? "#"}"><span class="num">${g.date}</span><span class="what">against <b>${esc(g.vs)}</b></span><span class="wide">${mine ? `<b>${esc(g.mine)}</b> against ` : ""}${esc(g.with)}</span><span class="end">${g.state === "Going on" ? badge("Going on", "badge-ok") : `<span class="muted num">${g.state}</span>`}</span></a></li>`).join("")}</ul>` : `<div class="empty"><p>Not played at the table yet.</p></div>`;

  const head = (title, stats, actions, more = "") => `<div class="phead"><div class="titles"><h1>${title}</h1><div class="stats">${stats.filter(Boolean).map((s) => `<span>${s}</span>`).join("")}</div>${more}</div><div class="actions">${actions}</div></div>`;
  const tabs = (list, on) => `<div class="tabs" role="tablist">${list.map(([key, words, n]) => `<button type="button" role="tab" data-tab="${key}" aria-selected="${key === on}">${words}${n == null ? "" : ` <span class="num">${n}</span>`}</button>`).join("")}</div>`;

  function cube() {
    const away = at("pulled") ? `<a href="/drafts/12">${out()} out with ${out() > 23 ? "two drafted decks" : "a drafted deck"}</a>` : "";
    const rows = [
      ["/drafts/13", "Quick draft", "2 Jan", [["You", "Ready", "badge-ok"], ["Bo", "Booster 2 of 3", "badge-warn"]], "12 packs", "sealed", ["", ""]],
      ["/drafts/12", "Pick-2 draft", "28 Dec", [["You", ...state(0)], ["Bo", ...state(1)]], "6 packs", sealed() ? "sealed" : "", sealed() ? ["", ""] : ["2 games", "one going on"]],
      ["#", "Solomon draft", "14 Dec", [["You", "Put back", "badge-plain"], ["Cy", "Put back", "badge-plain"]], "6 packs", "", ["3 games", ""]],
      ["#", "Booster draft", "2 Dec", [["Nobody finished", "Abandoned", "badge-plain"]], "9 packs", "unused", ["", ""]],
    ];
    const say = (who, words, kind) => `<span>${esc(who)} ${badge(words, kind)}</span>`;
    return head("Innistrad (Set)", ["<b>456</b> cards", "<b>441</b> held", "<b>15</b> on order", away], `<a class="btn btn-primary" href="#">Draft this cube</a><button type="button" class="btn">Edit</button><button type="button" class="btn btn-icon" aria-label="More actions">⋯</button>`)
      + tabs([["cards", "Cards", 249], ["drafts", "Drafts", 4], ["history", "History"]], "drafts")
      + `<main class="body"><ul class="rows drafts panel">${rows.map(([to, kind, day, who, packs, seal, [n, going]]) => `<li><a class="row" href="${to}"><span><b>${kind}</b><small>${day}</small></span><span class="badges wide" style="gap:var(--space-1) var(--space-4)">${who.map((w) => say(...w)).join("")}</span><span>${packs}${seal ? `<small>${seal}</small>` : ""}</span><span class="end">${n}${going ? `<small>${going}</small>` : ""}</span></a></li>`).join("")}</ul></main>`;
  }

  function deckbox(seat) {
    const deck = D.one.decks[seat], [words, kind] = state(seat), hidden = seat === 1 && sealed(), name = seat ? "Bo’s deck" : "Your deck";
    const body = at("picking") ? `<p>${seat ? "27" : "30"} of 45 cards taken.</p>`
      : hidden ? `<p>Cutting 45 cards to 23. It opens here when the draft is over.</p>`
        : `<div class="faces">${deck.main.filter((c) => c.rarity !== "common").slice(0, 6).map((c) => `<img src="${crop(c)}" alt="${esc(c.name)}" title="${esc(c.name)}">`).join("")}</div>
          <p>40 cards: 23 drafted, ${deck.lands.map(([l, n]) => `${n} ${l}`).join(", ")}. 22 left out.</p>
          <div class="acts"><a class="btn" href="/decks/${201 + seat}">Open</a>${words === "Ready" && !sealed() ? `<button type="button" class="btn" data-stage="pulled" data-only="${seat}">Pull</button>` : ""}</div>`;
    return `<section class="panel deckbox"><header><h3>${name}</h3>${hidden || at("picking") ? "" : pips(deck.colors)}${badge(words, kind)}</header>${body}</section>`;
  }

  function packTile(p) {
    const rare = p.cards.find((c) => c.rarity === "rare" || c.rarity === "mythic");
    if (sealed()) return `<button type="button" class="panel packt" disabled><span class="seal">Sealed</span><span><b>Pack ${p.id}</b><small>15 cards, round ${p.round}</small></span></button>`;
    return `<button type="button" class="panel packt" data-pack="${p.id}" aria-pressed="${p.id === V.pack}"><img src="${crop(rare)}" alt=""><span><b>Pack ${p.id}</b><small>${esc(rare.name.split(" // ")[0])}</small><small>Opened by ${p.seat ? "Bo" : "you"}, round ${p.round}</small></span></button>`;
  }
  function openPack() {
    const p = D.one.packs.find((x) => x.id === V.pack), main = D.one.decks.map((d) => new Set(d.main.map((c) => `${c.id}:${c.pick}`)));
    return `<section class="panel openp"><h2>Pack ${p.id} <span class="muted">in the order it was taken</span></h2><div class="cards">${[...p.cards].sort((a, b) => a.pick - b.pick).map((c) => { const played = main[c.by].has(`${c.id}:${c.pick}`); return `<figure class="${played ? "" : "out"}"><img src="${c.picture}" alt="${esc(c.name)}" loading="lazy"><figcaption>${badge(`${c.pick}. ${PLAYERS[c.by]}${played ? "" : ", left out"}`, BADGE[c.by])}</figcaption></figure>`; }).join("")}</div></section>`;
  }

  function draft() {
    const act = at("over") ? `<button type="button" class="btn btn-primary" data-stage="pulled">Pull both decks</button>` : at("pulled") ? `<button type="button" class="btn btn-primary" data-stage="back">Put everything back</button>` : "";
    const said = { picking: "Going on at the table. The packs stay sealed until everyone has finished.", building: "Bo is still building. The packs stay sealed until everyone has finished.", over: "Every card is in the cube.", pulled: `${out()} cards are out of the cube. The basic lands are your own.`, back: "Every card is back in the cube." }[S.stage];
    return head("Innistrad pick-2 draft", ["28 Dec 2026", `<a href="/cubes/1">Innistrad (Set)</a>`, "You and Bo", said], `${act}<a class="btn" href="#">${at("picking", "building") ? "Go to the draft" : "Play again"}</a>`)
      + `<main class="body"><div class="pair">${deckbox(0)}${deckbox(1)}</div>
        <h2>Packs <span class="muted">6, dealt from the cube on 28 Dec</span></h2><div class="packs">${D.one.packs.map(packTile).join("")}</div>${sealed() ? "" : openPack()}
        ${sealed() ? "" : `<h2>Games</h2>${games(GAMES.filter((g) => g.where === "draft"))}`}</main>`;
  }

  const TYPES = ["Creature", "Planeswalker", "Instant", "Sorcery", "Artifact", "Enchantment", "Land"];
  function list(deck) {
    const by = new Map();
    for (const c of deck.main) { const t = TYPES.find((x) => c.type.split(" // ")[0].includes(x)) ?? "Other"; (by.get(t) ?? by.set(t, []).get(t)).push(c); }
    const lines = (cards) => { const n = new Map(); for (const c of cards) n.set(c.name, [(n.get(c.name)?.[0] ?? 0) + 1, c]); return [...n.values()].sort((a, b) => a[1].value - b[1].value).map(([k, c]) => `<div><span class="num muted">${k}</span><span${DD.peek.attr({ name: c.name, rarity: c.rarity, image: c.picture, finish: "nonfoil" })}>${esc(c.name.split(" // ")[0])}</span>${DD.cost ? DD.cost(c.cost) : ""}</div>`).join(""); };
    const sect = (title, n, html) => `<section><h3>${title} · ${n}</h3>${html}</section>`;
    return `<div class="panel lst">${TYPES.filter((t) => by.has(t)).map((t) => sect(t === "Sorcery" ? "Sorceries" : `${t}s`, by.get(t).length, lines(by.get(t)))).join("")}${sect("Basic lands, not from the cube", 17, deck.lands.map(([l, n]) => `<div><span class="num muted">${n}</span><span>${l}</span></div>`).join(""))}${sect("Left out", deck.side.length, lines(deck.side))}</div>`;
  }

  function deck() {
    const mine = GAMES.filter((g) => g.deck === Number(id));
    if (id === "201" || id === "202") {
      const seat = Number(id) - 201, d = D.one.decks[seat], now = state(seat)[0], list2 = seat ? GAMES.filter((g) => g.deck === 201).map((g) => ({ ...g, vs: "you", with: "Your Innistrad deck", link: "/decks/201" })) : mine;
      if (seat && sealed() || now === "Drafting") return head(seat ? "Bo’s Innistrad deck" : "Your Innistrad deck", [`<a href="/drafts/12">Innistrad pick-2 draft</a>`, "28 Dec 2026"], "", deckTrack(now)) + `<main class="body"><div class="empty"><p>${seat ? "Bo’s deck opens here when the draft is over." : "You are still drafting this deck at the table."}</p></div></main>`;
      const act = now === "Ready" && !sealed() ? `<button type="button" class="btn btn-primary" data-stage="pulled" data-only="${seat}">Pull the cards</button>` : now === "Pulled" ? `<button type="button" class="btn btn-primary" data-stage="back">Put it back</button>` : "";
      const where = now === "Pulled" ? "23 cards out of the cube" : "The cards are in the cube";
      return head(seat ? "Bo’s Innistrad deck" : "Your Innistrad deck", [`<b>40</b> cards`, pips(d.colors), `<a href="/drafts/12">Innistrad pick-2 draft</a>`, where], `${act}<a class="btn" href="#">Play this deck</a><button type="button" class="btn btn-icon" aria-label="More actions">⋯</button>`, deckTrack(now))
        + tabs([["cards", "Cards", 40], ["games", "Games", sealed() ? 0 : list2.length], ["stats", "Stats"]], V.tab) + `<main class="body">${V.tab === "games" ? games(sealed() ? [] : list2) : list(d)}</main>`;
    }
    if (id === "301") return head("Ritual + Fang", ["<b>40</b> cards", pips("B"), "Two half-decks", `<a href="#">Monoblack (Jumpstart)</a>`, S.pair ? "Both out of the cube" : "Both in the cube"], `<button type="button" class="btn btn-primary" data-pair>${S.pair ? "Put both halves back" : "Pull both halves"}</button><a class="btn" href="#">Play this deck</a><button type="button" class="btn btn-icon" aria-label="More actions">⋯</button>`, track([["Drafted 20 Dec", ""], ["Ready", S.pair ? "" : "now"], ["Pulled", S.pair ? "now" : "later"], ["Put back", "later"]]))
      + tabs([["cards", "Cards", 40], ["games", "Games", mine.length], ["stats", "Stats"]], V.tab)
      + `<main class="body">${V.tab === "games" ? games(mine) : ""}<div class="halves">${[["Ritual", "/decks/19", D.art.ritual, "Played in 3 games"], ["Fang", "#", D.art.fang, "Played in 3 games"]].map(([n, to, img, says]) => `<a class="panel" href="${to}"><img src="${img.replace("/normal/", "/art_crop/")}" alt=""><span><b>${n}</b><small class="muted"> 20 cards, ${S.pair ? "out of the cube" : "in the cube"}. ${says}.</small></span></a>`).join("")}</div></main>`;
    const all = GAMES.filter((g) => g.where === "packs");
    return head("Ritual", ["<b>20</b> cards", pips("B"), "Half-deck", `<a href="#">Monoblack (Jumpstart)</a>`, S.pair ? `Out with <a href="/decks/301">Ritual + Fang</a>` : "In the cube"], `<button type="button" class="btn">Edit</button><a class="btn" href="#">Play this deck</a><button type="button" class="btn btn-icon" aria-label="More actions">⋯</button>`)
      + tabs([["cards", "Cards", 20], ["games", "Games", all.length], ["stats", "Stats"]], V.tab)
      + `<main class="body">${V.tab === "games" ? `<p class="note">Most often with <a href="/decks/301">Fang</a>, 2 of 3 games.</p>${games(all, true)}` : `<p class="note">The cards, as now.</p>`}</main>`;
  }

  const DECKS = [
    { name: "Your Innistrad deck", to: "/decks/201", about: "From a pick-2 draft", state: () => state(0), vs: ["bo"], games: 2, last: "1 Jan" },
    { name: "Ritual + Fang", to: "/decks/301", about: "Two half-decks", state: () => S.pair ? ["Pulled", "badge-other"] : ["Ready", "badge-ok"], vs: ["bo", "cy"], games: 2, last: "2 Jan" },
    { name: "Ritual", to: "/decks/19", about: "Half-deck in Monoblack (Jumpstart)", state: () => S.pair ? ["Out", "badge-other"] : ["In the cube", "badge-plain"], vs: ["bo", "cy"], games: 3, last: "2 Jan" },
    { name: "Dominion", to: "#", about: "Half-deck in Monoblack (Jumpstart)", state: () => ["In the cube", "badge-plain"], vs: [], games: 0, last: null },
    { name: "Cloud", to: "#", about: "Standard", state: () => ["Constructed", "badge-accent"], vs: ["cy"], games: 4, last: "27 Dec" },
    { name: "Sauron", to: "#", about: "Standard", state: () => ["Constructed", "badge-accent"], vs: [], games: 0, last: null },
  ];
  function found() {
    const terms = V.q.toLowerCase().split(/\s+/).filter(Boolean);
    return DECKS.filter((d) => terms.every((t) => { const not = t.startsWith("-"), w = not ? t.slice(1) : t, yes = w === "is:played" ? d.games > 0 : w === "is:pulled" ? d.state()[0] === "Pulled" : w.startsWith("vs:") ? d.vs.some((x) => x.startsWith(w.slice(3))) : d.name.toLowerCase().includes(w); return yes !== not; }));
  }
  const rows = () => { const hits = found(); return hits.length ? `<ul class="rows decklist panel">${hits.map((d) => `<li><a class="row" href="${d.to}"><span><b>${d.name}</b></span><span class="muted wide">${d.about}</span><span>${badge(...d.state())}</span><span class="end not-phone">${d.games ? `${d.games} games<small>last ${d.last}</small>` : `<span class="muted">Not played</span>`}</span></a></li>`).join("")}</ul>` : `<div class="empty"><p>No deck matches.</p></div>`; };
  const decks = () => head("Decks", ["Only a few, for the mock-up"], `<button type="button" class="btn btn-primary">New deck</button>`) + `<main class="body"><div class="search" style="max-width:480px"><input class="field" id="q" placeholder="Search decks (try is:played, vs:bo, -is:played)" aria-label="Search decks" value="${esc(V.q)}"></div><div id="found">${rows()}</div></main>`;

  function draw() {
    const bar = `<div class="mockbar"><b>Mock-up.</b> The pick-2 draft is: <span class="seg">${STAGES.map(([key, words]) => `<button type="button" data-stage="${key}" aria-pressed="${key === S.stage}">${words}</button>`).join("")}</span><a href="/cubes/1">Cube</a><a href="/drafts/12">Draft</a><a href="/decks/201">Drafted deck</a><a href="/decks/301">Pair</a><a href="/decks/19">Half-deck</a><a href="/decks">Deck search</a></div>`;
    app.innerHTML = bar + (page === "cubes" ? cube() : page === "drafts" ? draft() : id ? deck() : decks());
  }
  app.addEventListener("click", (event) => {
    const b = event.target.closest("button,a[href='#']");
    if (!b) return;
    if (b.matches("a") || !Object.keys(b.dataset).length || b.dataset.tab === "stats" || b.dataset.tab === "history" || (page === "cubes" && b.dataset.tab === "cards")) { event.preventDefault(); return DD.toast("Not in the mock-up."); }
    if (b.dataset.stage) { S.stage = b.dataset.stage; S.only = b.dataset.only === undefined ? null : Number(b.dataset.only); keep(); }
    if (b.dataset.pair !== undefined) { S.pair = !S.pair; keep(); }
    if (b.dataset.pack) V.pack = Number(b.dataset.pack);
    if (b.dataset.tab) V.tab = b.dataset.tab;
    draw();
  });
  app.addEventListener("input", (event) => { if (event.target.id === "q") { V.q = event.target.value; document.querySelector("#found").innerHTML = rows(); } });
  draw();
})();
