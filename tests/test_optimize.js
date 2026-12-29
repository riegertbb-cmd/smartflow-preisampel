// Optimieren: Gewinnmarge mindestens Verlustausgleich, Kosten aus dem Ladepreis
// der Akkufuellung, Ladebedingung je BSFAI-Modus. Aufruf: node tests/test_optimize.js
const fs = require("fs"), path = require("path"), vm = require("vm"), assert = require("assert");

const file = path.join(__dirname, "..", "custom_components", "smartflow_preisampel", "www", "smartflow-preisampel-card.js");
let Card = null;
const ctx = vm.createContext({
  console: { info() {}, warn() {} }, setTimeout() {}, Date, Math,
  HTMLElement: class {}, customElements: { get: () => true, define() {} },
});
ctx.window = { customElements: { get: () => true }, customCards: [] };
vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
Card = vm.runInContext("SmartflowPreisampelCard", ctx);
const paLadder = vm.runInContext("paLadder", ctx);

// Zwei Tage: nachts billig, abends teuer
const day = [0.26, 0.25, 0.24, 0.24, 0.25, 0.27, 0.31, 0.36, 0.38, 0.35, 0.31, 0.29, 0.28, 0.29, 0.30, 0.33, 0.37, 0.41, 0.43, 0.40, 0.35, 0.31, 0.29, 0.27];
const prices = [...day, ...day].flatMap((p) => [p, p, p, p]);

function card({ mode = "automatic", margin = 10, eff = 0.88, fill = 0.243, avg = 0.402 } = {}) {
  const s = { valley_factor: 0.85, peak_factor: 1.35, margin_pct: margin, very_cheap: 0, very_expensive: 0, expensive_threshold: 0.35, avg_charge_price: avg, feed_in: 0.08 };
  const ladder = { ...paLadder(prices, s), ...s, p: prices, n: prices.length, start: new Date(Date.now() - 60000).toISOString(), step_min: 15, currency: "EUR",
    efficiency: eff, cost_charge_price: fill, ai_mode: mode,
    battery: { capacity_kwh: 13.92, soc: 50, soc_min: 10, soc_max: 85, max_charge_w: 2400, max_discharge_w: 2400, base_load_w: 400 } };
  const inputs = {
    discount: { min: "0", max: "50", step: "1", value: "15" }, markup: { min: "0", max: "100", step: "1", value: "35" },
    margin: { min: "0", max: "100", step: "1", value: String(margin) },
  };
  const c = Object.create(Card.prototype);
  Object.assign(c, {
    _sim: { on: true, discount: 15, markup: 35, margin, very_cheap: 0, very_expensive: 0 },
    _cfg: {}, _state: () => ({ attributes: { ladder } }), _t: () => vm.runInContext("PA_TEXT.de", ctx), _loc: () => "de",
    _showValue() {}, _markDirty() {}, _update() {},
    shadowRoot: { querySelector: (q) => { const m = /data-key="(\w+)"/.exec(q); return m ? inputs[m[1]] : { classList: { remove() {} } }; } },
  });
  return { c, inputs, ladder };
}

// Kosten: Ladepreis der Fuellung geteilt durch Wirkungsgrad, nicht das Mittel seit Beginn
{
  const { c } = card();
  const V = c._view();
  assert.ok(Math.abs(V.costOut - 0.243 / 0.88) < 1e-9);
  assert.strictEqual(V.fill, true);
}
// Ohne Ladepreis der Fuellung (aeltere Integration): Mittel seit Beginn
{
  const { c, ladder } = card();
  delete ladder.cost_charge_price;
  assert.ok(Math.abs(c._view().costOut - 0.402 / 0.88) < 1e-9);
}
// Automatik: 88 % -> mindestens 14 %
{
  const { c, inputs } = card();
  c._optimize();
  assert.strictEqual(c._sim.margin, 14);
  assert.strictEqual(inputs.margin.value, 14);
  assert.ok(c._optNote.includes("10 % → 14 %"), c._optNote);
}
// Hoehere Marge bleibt, sie wird nie gesenkt
{
  const { c } = card({ margin: 20 });
  c._optimize();
  assert.strictEqual(c._sim.margin, 20);
  assert.ok(!c._optNote.includes("Gewinnmarge"));
}
// Wirtschaftlich zieht Verluste selbst ab, Autarkie und Manuell laden nicht nach Preis - Marge unveraendert
for (const mode of ["economic", "summer", "manual"]) {
  const { c } = card({ mode });
  c._optimize();
  assert.strictEqual(c._sim.margin, 10, mode);
}
// Kein Wirkungsgrad bekannt: keine Untergrenze
{
  const { c } = card({ eff: null });
  c._optimize();
  assert.strictEqual(c._sim.margin, 10);
}
// Wirtschaftlich laedt nur, wenn die spaetere Spitze x 0,81 die Marge schafft
{
  const p = [0.30, 0.30, 0.34, 0.34], valley = [1, 1, 0, 0], effective = [9, 9, 0.33, 0.33];
  const B = { capacity_kwh: 10, soc: 10, soc_min: 10, soc_max: 90, max_charge_w: 2000, max_discharge_w: 2000, base_load_w: 2000 };
  const { c } = card();
  const later = c._laterMax(p);
  const auto = c._estimate(p, valley, effective, 10, { nowIndex: 0, eff: 0.88, costOut: 0.3, mode: "automatic" }, B, later);
  const eco = c._estimate(p, valley, effective, 10, { nowIndex: 0, eff: 0.88, costOut: 0.3, mode: "economic" }, B, later);
  assert.ok(auto !== 0, "Automatik laedt (0,34 >= 0,30 x 1,10) - hier mit Verlust");
  assert.ok(auto < 0, "... und die Schaetzung zeigt den Verlust");
  assert.strictEqual(eco, 0);
}
console.log("ok");
