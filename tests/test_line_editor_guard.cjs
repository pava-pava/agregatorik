const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

function harness({savedText = 'Молоко 1 л', savedAddress = 'Тверская, 13', choices = []} = {}) {
  const handlers = {};
  const list = {value: 'Молоко 1 л'};
  const address = {value: 'Тверская, 13'};
  const lineForm = {addEventListener: (name, callback) => { handlers[name] = callback; }};
  const dialog = {addEventListener() {}};
  const editor = {
    dataset: {savedText, savedAddress},
    addEventListener(name, callback) { if (name === 'formdata') handlers.formdata = callback; },
  };
  const confirms = [];
  let answer = false;
  const document = {
    getElementById(id) {
      return ({
        text: list,
        address,
        'catalog-dialog': dialog,
        'purchase-editor': editor,
      })[id] || null;
    },
    querySelectorAll(selector) {
      if (selector === '[data-saved-catalog-choice]') return choices;
      return selector === '.line-form' ? [lineForm] : [];
    },
  };
  vm.runInNewContext(fs.readFileSync('site/storefront/static/storefront/shopping.js', 'utf8'), {
    document,
    window: {confirm: message => { confirms.push(message); return answer; },
      setTimeout() {}, addEventListener() {}},
    location: {hash: ''},
    sessionStorage: {getItem: () => null, removeItem() {}},
    requestAnimationFrame() {},
    CatalogPairs: {},
  });
  return {handlers, list, address, confirms, setAnswer: value => { answer = value; }};
}

test('a restored catalog choice follows its draft line and never attaches to a new product', () => {
  const h = harness({choices: [{
    dataset: {savedCatalogChoice: '0:lenta:live-33', savedCatalogLine: 'Молоко 500 мл'},
  }]});
  function selections(text) {
    h.list.value = text;
    const formData = new URLSearchParams();
    h.handlers.formdata({formData});
    return formData.getAll('catalog_choice');
  }
  assert.deepEqual(selections('Молоко 500 мл'), ['0:lenta:live-33']);
  assert.deepEqual(selections('Сок 500 мл'), []);
  assert.deepEqual(selections('Сок 500 мл\nМолоко 500 мл'), ['1:lenta:live-33']);
  assert.deepEqual(selections('Сок 500 мл\nМолоко 500 мл\nМолоко 500 мл'), []);
});

test('a live article loaded from a saved list is not submitted as a new selection', () => {
  const h = harness({choices: [{
    dataset: {savedCatalogChoice: '0:lenta:live-33', savedCatalogLine: 'Молоко 1 л', catalogSavedLive: 'true'},
  }]});
  const formData = new URLSearchParams();
  h.handlers.formdata({formData});
  assert.deepEqual(formData.getAll('catalog_choice'), []);
});

test('individual line save is cancelled when the bulk editor has an unsaved draft', () => {
  const h = harness();
  h.list.value = 'Молоко 1 л\nЯйца 10 шт';
  let prevented = false;
  h.handlers.submit({preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  assert.match(h.confirms[0], /несохранённые изменения списка или адреса/);
});

test('individual line save is also guarded when only the address has changed', () => {
  const h = harness();
  h.address.value = 'Арбат, 1';
  let prevented = false;
  h.handlers.submit({preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  assert.equal(h.confirms.length, 1);
});

test('individual line save proceeds without warning when the bulk editor is unchanged', () => {
  const h = harness();
  let prevented = false;
  h.handlers.submit({preventDefault() { prevented = true; }});
  assert.equal(prevented, false);
  assert.equal(h.confirms.length, 0);
});

test('individual line save is guarded against the server-retained draft after an address-book action', () => {
  const h = harness({savedText: 'Молоко 2 л'});
  let prevented = false;
  h.handlers.submit({preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  assert.match(h.confirms[0], /несохранённые изменения списка или адреса/);
});

test('individual line save has no warning for matching text with CRLF normalized by textarea', () => {
  const h = harness({savedText: 'Молоко 1 л\r\nЯйца 10 шт'});
  h.list.value = 'Молоко 1 л\nЯйца 10 шт';
  let prevented = false;
  h.handlers.submit({preventDefault() { prevented = true; }});
  assert.equal(prevented, false);
  assert.equal(h.confirms.length, 0);
});
