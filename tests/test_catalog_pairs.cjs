const assert = require("node:assert/strict");
const test = require("node:test");
const {pairItems} = require("../site/storefront/static/storefront/catalog-pairs.js");

const milk = (name = "Молоко Марка 2,5%", pack = "1 л", ean = "") => ({name, pack, ean});

test("pairs an identical description and equivalent packaging across units", () => {
  const left = milk("Молоко Марка, 2,5%, 1000мл", "1000 мл");
  const right = milk("Молоко Марка 1 л, 2.5%", "");
  assert.deepEqual(pairItems([left], [right]), [[left, right]]);
});

test("keeps brands, fat content, unknown and different packages separate", () => {
  const left = milk();
  for (const right of [
    milk("Молоко Другая марка 2,5%"),
    milk("Молоко Марка 3,2%"),
    milk("Молоко Марка 2,5%", "930 мл"),
    milk("Молоко Марка 2,5%", ""),
    milk("Молоко Марка 2,5%, 900 мл", "1 л"),
    milk("Молоко Марка 2,5%", "2×500 мл"),
  ]) {
    assert.deepEqual(pairItems([left], [right]), [[left, undefined], [null, right]]);
  }
});

test("prefers a valid shared barcode but blocks conflicting barcodes", () => {
  const left = milk(undefined, undefined, "4601234567893");
  const same = milk("Другое написание", "", "04601234567893");
  const conflict = milk(undefined, undefined, "4006381333931");
  assert.deepEqual(pairItems([left], [same]), [[left, same]]);
  assert.deepEqual(pairItems([left], [conflict]), [[left, undefined], [null, conflict]]);
});

test("leaves ambiguous duplicates unmatched", () => {
  const a = milk();
  const b = milk();
  const c = milk();
  assert.deepEqual(pairItems([a, b], [c]), [[a, undefined], [b, undefined], [null, c]]);
});
