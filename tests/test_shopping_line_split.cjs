const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');

const source = fs.readFileSync('site/storefront/static/storefront/shopping.js', 'utf8');
const match = source.match(/const listLines = \(\) => list\.value\.split\((\/.*?\/)(?=\)\.map)/);
assert.ok(match, 'shopping.js should define the purchase line separator');
const separators = Function(`return ${match[1]}`)();

test('catalog line indices match the server for Unicode line separators', () => {
  const lines = 'Сок 500 мл\u2028Сок 500 мл\u2029Молоко 930 мл'.split(separators)
    .map(line => line.trim()).filter(Boolean);
  assert.deepEqual(lines, ['Сок 500 мл', 'Сок 500 мл', 'Молоко 930 мл']);
});
