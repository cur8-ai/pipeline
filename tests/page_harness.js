// Runs the web page's script under Node with a tiny stand-in DOM, then draws the Conflicts and Review cards
// from sample API answers. Any JavaScript error (for example a variable used before it is declared, #4)
// makes this exit non-zero, so the build fails.
//   node page_harness.js <index.html> <answers.json>
// answers.json: {"api": {"/api/conflicts": {...}, ...}, "values": {"#cf-status": "pending", ...}}
"use strict";
const fs = require("fs");
const vm = require("vm");

const html = fs.readFileSync(process.argv[2], "utf8");
const fixture = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const m = html.match(/<script>([\s\S]*)<\/script>/);
if (!m) { console.error("no <script> in the page"); process.exit(2); }

const ELS = new Map();
function classList() {
  const s = new Set();
  return {add: (...c) => c.forEach(x => s.add(x)), remove: (...c) => c.forEach(x => s.delete(x)),
          toggle: (c, on) => { const v = on === undefined ? !s.has(c) : !!on; v ? s.add(c) : s.delete(c); return v; },
          contains: c => s.has(c)};
}
function el(sel) {
  if (sel && ELS.has(sel)) return ELS.get(sel);
  const e = {
    _sel: sel, value: (fixture.values || {})[sel] ?? "", checked: !!(fixture.checked || {})[sel], hidden: false,
    textContent: "", innerHTML: "", disabled: false, dataset: {}, style: {}, classList: classList(), options: [],
    children: [], files: [], open: false,
    querySelector: s => el(sel + " " + s), querySelectorAll: () => [], closest: s => el("closest:" + s),
    addEventListener() {}, removeEventListener() {}, scrollIntoView() {}, appendChild(c) { return c; }, append() {},
    prepend() {}, remove() {}, replaceWith() {}, focus() {}, blur() {}, click() {}, select() {}, setAttribute() {},
    getAttribute: () => null, removeAttribute() {}, insertAdjacentHTML() {}, getBoundingClientRect: () => ({top: 0, left: 0, width: 0, height: 0}),
    scrollTo() {}, showModal() {}, close() {}, reset() {},
  };
  if (sel) ELS.set(sel, e);
  return e;
}
const document = {
  querySelector: s => el(s), querySelectorAll: () => [], getElementById: id => el("#" + id),
  createElement: t => el(null), addEventListener() {}, body: el("body"), documentElement: el("html"),
  hidden: false, title: "",
};
const answer = path => {
  const key = Object.keys(fixture.api || {}).filter(k => path.startsWith(k)).sort((a, b) => b.length - a.length)[0];
  return key ? fixture.api[key] : {};
};
const errors = [];
const ctx = {
  document, console, URLSearchParams, JSON, Math, Date, Number, String, Object, Array, Set, Map, Promise, RegExp, Error,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {}, requestAnimationFrame: () => 0,
  confirm: () => true, alert() {}, prompt: () => null,
  location: {hash: "", search: "", pathname: "/", reload() {}}, history: {replaceState() {}, pushState() {}},
  localStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  navigator: {clipboard: {writeText: async () => {}}},
  fetch: async (path, opt) => ({ok: true, status: 200, statusText: "OK", json: async () => answer(String(path)),
                                text: async () => JSON.stringify(answer(String(path)))}),
  EventSource: function () { return {close() {}, addEventListener() {}}; },
  Image: function () { return el(null); },
};
ctx.addEventListener = () => {}; ctx.removeEventListener = () => {};
ctx.window = ctx; ctx.globalThis = ctx; ctx.self = ctx;
vm.createContext(ctx);
process.on("unhandledRejection", e => { errors.push(e); });

(async () => {
  try {
    vm.runInContext(m[1] + "\n;globalThis.__page = {loadConflicts, loadReviews, loadPeople};", ctx, {filename: "index.html"});
    await new Promise(r => setImmediate(r));
    for (const name of fixture.call || []) await ctx.__page[name](...((fixture.args || {})[name] || [0]));
  } catch (e) { errors.push(e); }
  await new Promise(r => setImmediate(r));
  if (errors.length) { errors.forEach(e => console.error(e && e.stack || e)); process.exit(1); }
  const out = {};
  for (const sel of fixture.report || []) out[sel] = ELS.has(sel) ? ELS.get(sel).innerHTML : null;
  process.stdout.write(JSON.stringify(out));
})();
