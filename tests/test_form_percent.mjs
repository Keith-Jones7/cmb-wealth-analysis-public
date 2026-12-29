import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../src/cmb_wealth/webui_static/app.js", import.meta.url), "utf8");
const start = script.indexOf("function formPayload(");
const end = script.indexOf("function bindOptimizer(", start);
assert.ok(start >= 0 && end > start);

class SampleForm {
  constructor(value) { this.value = value; }
  entries() { return [["max_product_pct", this.value]]; }
  getAll() { return []; }
  get() { return null; }
}
const readForm = runInNewContext(script.slice(start, end) + "\nformPayload", { FormData: SampleForm });
for (const value of ["1", "30", "100"]) {
  assert.equal(Number(readForm(value).max_product_pct), Number(value) / 100);
}
assert.equal(readForm("").max_product_pct, "");
