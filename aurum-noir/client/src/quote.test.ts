import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { computeQuote, formatMoney, type Catalog } from "./quote.js";

const catalog = JSON.parse(
  readFileSync(new URL("../../server/catalog.json", import.meta.url), "utf8"),
) as Catalog;

test("base configuration matches the page", () => {
  const q = computeQuote(catalog, { collection: "nocturne", finish: "rose-gold", strap: "alligator" });
  assert.equal(q.total, 14200);
});

test("options add up, including a negative strap adjustment", () => {
  const q = computeQuote(catalog, { collection: "nocturne", finish: "platinum", strap: "calfskin" });
  assert.equal(q.total, 14200 + 5300 - 300);
  assert.equal(q.lines.length, 3);
});

test("unknown keys are rejected, including prototype names", () => {
  assert.throws(() => computeQuote(catalog, { collection: "nope", finish: "rose-gold", strap: "alligator" }), RangeError);
  assert.throws(() => computeQuote(catalog, { collection: "nocturne", finish: "constructor", strap: "alligator" }), RangeError);
});

test("money formatting", () => {
  assert.equal(formatMoney(15800, "USD"), "$15,800");
});
