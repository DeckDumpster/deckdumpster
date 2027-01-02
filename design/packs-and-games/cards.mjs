// Innistrad's cards, basic lands aside, read from Scryfall once and kept in .work/.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
const dir = new URL(".work/", import.meta.url), file = new URL("isd.json", dir);
export async function innistrad() {
  if (existsSync(file)) return JSON.parse(readFileSync(file));
  const out = [];
  let url = "https://api.scryfall.com/cards/search?q=" + encodeURIComponent("set:isd -t:basic");
  while (url) {
    const r = await fetch(url, { headers: { "user-agent": "table-trial/1.0", accept: "application/json" } });
    if (!r.ok) throw new Error(`Scryfall answered ${r.status}`);
    const page = await r.json();
    for (const c of page.data) {
      const [front, back] = c.card_faces ?? [];
      const face = c.image_uris ? c : front;
      out.push({ id: c.id, name: c.name, number: c.collector_number, rarity: c.rarity, type: c.type_line, cost: (c.mana_cost ?? front?.mana_cost) || "", value: c.cmc, colors: c.colors ?? front?.colors ?? [], picture: face.image_uris.normal, back: c.image_uris ? null : back.image_uris.normal });
    }
    url = page.has_more ? page.next_page : null;
    await new Promise((r) => setTimeout(r, 120));
  }
  mkdirSync(dir, { recursive: true });
  writeFileSync(file, JSON.stringify(out));
  return out;
}
