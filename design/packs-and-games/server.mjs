// A mock-up of deckdumpster's drafts, packs and deck history, on its own stylesheets and site header, with Innistrad's
// cards and an invented draft. Nothing is saved. Usage: node server.mjs DECKDUMPSTER_CHECKOUT HOST PORT
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { join, normalize, extname } from "node:path";
import { innistrad } from "./cards.mjs";
import { invent } from "./data.mjs";
const [checkout, host, port] = process.argv.slice(2);
const data = JSON.stringify(invent(await innistrad()));
const TYPES = { ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png", ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf" };
const here = (name) => readFile(new URL(name, import.meta.url));
createServer(async (q, r) => {
  const path = new URL(q.url, "http://x").pathname;
  const send = (type, body) => r.writeHead(200, { "content-type": `${type}; charset=utf-8`, "cache-control": "no-store" }).end(body);
  try {
    if (path === "/data.json") return send("application/json", data);
    if (path === "/mock.js") return send("text/javascript", await here("mock.js"));
    if (path.startsWith("/static/")) {
      const file = normalize(path.slice(8));
      if (file.startsWith("..")) throw new Error("outside");
      r.writeHead(200, { "content-type": TYPES[extname(file)] ?? "application/octet-stream" });
      return r.end(await readFile(join(checkout, "mtg_collector/static", file)));
    }
    if (path === "/") return r.writeHead(302, { location: "/cubes/1" }).end();
    if (/^\/(cubes|drafts|decks)(\/\d+)?$/.test(path)) return send("text/html", await here("page.html"));
    r.writeHead(404).end("Not in the mock-up.");
  } catch { r.writeHead(404).end("Not found."); }
}).listen(Number(port), host, () => console.log(`ready: http://${host}:${port}/`));
