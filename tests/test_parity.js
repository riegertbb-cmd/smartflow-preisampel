// Karte und Integration muessen beim Optimieren dasselbe liefern.
// Aufruf: node tests/test_parity.js  (startet python3 tests/parity_py.py)
const fs = require("fs"), path = require("path"), vm = require("vm"), assert = require("assert"), { execFileSync } = require("child_process");

const file = path.join(__dirname, "..", "custom_components", "smartflow_preisampel", "www", "smartflow-preisampel-card.js");
const ctx = vm.createContext({ console: { info() {}, warn() {} }, setTimeout() {}, Date, Math,
  HTMLElement: class {}, customElements: { get: () => true, define() {} } });
ctx.window = { customElements: { get: () => true }, customCards: [] };
vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
const Card = vm.runInContext("SmartflowPreisampelCard", ctx), paLadder = vm.runInContext("paLadder", ctx);

// Zufall mit festem Startwert, damit der Test immer dieselben Faelle rechnet
let seed = 12345;
const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
const r5 = (x) => Math.round(x * 1e5) / 1e5;

function scenario(i) {
  const n = 96 + Math.floor(rnd() * 97), level = 0.15 + rnd() * 0.25, swing = 0.02 + rnd() * 0.15;
  const prices = Array.from({ length: n }, (_, j) => r5(level + swing * Math.sin(j / 96 * 2 * Math.PI + rnd()) + (rnd() - 0.5) * 0.02));
  const eff = i % 4 === 0 ? null : r5(0.75 + rnd() * 0.2);
  const fill = r5(level * (0.7 + rnd() * 0.5));
  return {
    prices, now_index: Math.floor(rnd() * 40), margin: Math.round(rnd() * 30), efficiency: eff,
    avg_charge_price: i % 5 === 0 ? null : r5(level * (0.8 + rnd() * 0.6)), cost_charge_price: fill,
    feed_in: i % 3 === 0 ? null : 0.08, expensive_threshold: 0.35, mode: ["automatic", "economic", "summer"][i % 3],
    discount: Math.round(rnd() * 40), markup: Math.round(rnd() * 80),
    load_w: i % 2 ? Array.from({ length: n }, () => Math.round(150 + rnd() * 1500)) : null,
    battery: { capacity_kwh: 5 + Math.round(rnd() * 10), soc: 10 + Math.round(rnd() * 80), soc_min: 10, soc_max: 90,
      max_charge_w: 2400, max_discharge_w: 800 + Math.round(rnd() * 1600), base_load_w: 200 + Math.round(rnd() * 500) },
    ranges: { discount: [0, 50, 1], markup: [0, 100, 1] },
  };
}

function viaCard(sc) {
  const s = { valley_factor: 1 - sc.discount / 100, peak_factor: 1 + sc.markup / 100, margin_pct: sc.margin, very_cheap: 0, very_expensive: 0,
    expensive_threshold: sc.expensive_threshold, avg_charge_price: sc.avg_charge_price, feed_in: sc.feed_in };
  const t0 = Date.now() - sc.now_index * 900000 - 60000;
  const ladder = { ...paLadder(sc.prices, s), ...s, p: sc.prices, n: sc.prices.length, start: new Date(t0).toISOString(), step_min: 15, currency: "EUR",
    efficiency: sc.efficiency, cost_charge_price: sc.cost_charge_price, ai_mode: sc.mode, battery: sc.battery, load_w: sc.load_w };
  const input = ([min, max, step], value) => ({ min: String(min), max: String(max), step: String(step), value: String(value) });
  const inputs = { discount: input(sc.ranges.discount, sc.discount), markup: input(sc.ranges.markup, sc.markup), margin: input([0, 100, 1], sc.margin) };
  const c = Object.create(Card.prototype);
  Object.assign(c, { _sim: { on: true, discount: sc.discount, markup: sc.markup, margin: sc.margin, very_cheap: 0, very_expensive: 0 },
    _cfg: {}, _state: () => ({ attributes: { ladder } }), _t: () => vm.runInContext("PA_TEXT.de", ctx), _loc: () => "de", _showValue() {}, _markDirty() {}, _update() {},
    shadowRoot: { querySelector: (q) => { const m = /data-key="(\w+)"/.exec(q); return m ? inputs[m[1]] : { classList: { remove() {} } }; } } });
  c._optimize();
  const V = c._view(), L = ladder, B = sc.battery;
  const r = paLadder(L.p, { ...s, margin_pct: c._sim.margin, valley_factor: 1 - c._sim.discount / 100, peak_factor: 1 + c._sim.markup / 100 });
  return { discount: c._sim.discount, markup: c._sim.markup, margin: c._sim.margin,
    save: c._estimate(L.p, r.valley, r.effective, c._sim.margin, V, B, c._laterMax(L.p)) };
}

const cases = Array.from({ length: 24 }, (_, i) => scenario(i));
const tmp = path.join(require("os").tmpdir(), `parity-${process.pid}.json`);
fs.writeFileSync(tmp, JSON.stringify(cases));
const py = JSON.parse(execFileSync("python3", [path.join(__dirname, "parity_py.py"), tmp], { encoding: "utf8" }));
fs.unlinkSync(tmp);
cases.forEach((sc, i) => {
  const js = viaCard(sc), p = py[i];
  assert.strictEqual(p.margin, js.margin, `Fall ${i}: Marge ${p.margin} != ${js.margin}`);
  assert.strictEqual(p.discount, js.discount, `Fall ${i}: Abschlag ${p.discount} != ${js.discount}`);
  assert.strictEqual(p.markup, js.markup, `Fall ${i}: Aufschlag ${p.markup} != ${js.markup}`);
  assert.ok(Math.abs(p.save - js.save) < 1e-9, `Fall ${i}: Ersparnis ${p.save} != ${js.save}`);
});
console.log(`ok, ${cases.length} Faelle gleich`);
