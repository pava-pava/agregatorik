const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('site/storefront/static/storefront/live-comparison.js', 'utf8');

function harness({ dialogOpen, feeValues = [], quantityAction = false }) {
  const listeners = {};
  const location = new URL('http://localhost/purchases/5/comparison/?live=1');
  const body = {};
  let activeElement;
  const feeDrafts = feeValues.map(value => ({value, defaultValue: ''}));
  const freshFees = feeValues.map(() => ({value: '', defaultValue: ''}));
  class Control {
    constructor() { this.disabled = false; this.isConnected = true; this.focused = false; }
    focus() { this.focused = true; activeElement = this; }
  }
  let opener = new Control();
  const submitter = new Control();
  const elsewhere = new Control();
  const basketSummary = Object.assign(new Control(), {id: 'basket-action-right'});
  activeElement = submitter;
  const headers = 'product-line1 store-vv';
  const lentaHeaders = 'product-line1 store-lenta';
  const currentCell = {
    getAttribute: name => name === 'headers' ? headers : null,
    querySelectorAll: () => [],
    querySelector(selector) {
      if (selector === ':scope > .missing') return {textContent: 'Старая карточка'};
      if (selector === '[data-substitute-open]') return opener;
      return null;
    },
    replaceChildren() { opener = new Control(); if (activeElement !== elsewhere) activeElement = body; },
    append(error) { this.error = error; }
  };
  const freshCell = {
    childNodes: ['new card'],
    getAttribute: name => name === 'headers' ? headers : null,
    querySelectorAll: () => [],
    querySelector: () => null
  };
  const lentaCell = {
    getAttribute: name => name === 'headers' ? lentaHeaders : null,
    querySelectorAll: () => [], querySelector: () => null,
    replaceChildren() { this.replaced = true; }
  };
  const freshLentaCell = {
    childNodes: ['new Lenta card'],
    getAttribute: name => name === 'headers' ? lentaHeaders : null,
    querySelectorAll: () => [], querySelector: () => null
  };
  const group = {
    querySelector: selector => selector === '.product-heading th' ? heading : null,
    querySelectorAll: selector => selector === 'td[headers$=" store-vv"]' ? [currentCell]
      : selector === 'td[headers$=" store-lenta"]' ? [lentaCell] : []
  };
  const heading = {id: 'product-line1', querySelectorAll: () => []};
  const currentHeader = {replaceChildren() {}};
  const currentBasket = {
    open: false,
    contains: element => element === basketSummary,
    querySelectorAll: selector => selector === '.delivery-fees-form input[name=fee]' ? feeDrafts : [],
    replaceWith() { if (activeElement === basketSummary) activeElement = body; }
  };
  const summary = {replaceChildren() {}};
  const status = {textContent: ''};
  const refreshForm = {
    id: 'refresh-live-vv', dataset: {liveRefresh: 'vv', liveState: 'ready'},
    elements: {revision: {value: '1'}},
    querySelector: () => status,
    addEventListener() {}
  };
  const refreshLentaForm = {
    id: 'refresh-live-lenta', dataset: {liveRefresh: 'lenta', liveState: 'ready'},
    elements: {revision: {value: '1'}}, querySelector: () => ({textContent: ''}), addEventListener() {}
  };
  const dialog = {close() { activeElement = body; }};
  const chooseForm = {
    elements: {line_id: {value: 'line1'}, store: {value: 'vv'}},
    matches(selector) { return quantityAction
      ? selector === '.quantity-form, .quantity-restore'
      : selector === 'form[action$="/live/choose/"]'; },
    closest(selector) {
      if (selector === '.product-group') return group;
      if (selector === 'dialog') return dialogOpen ? dialog : null;
      return null;
    },
    contains: element => element === submitter,
    getAttribute: () => quantityAction ? '/purchases/5/comparison/quantity/' : '/purchases/5/comparison/live/choose/',
    setAttribute() {}, removeAttribute() {},
    querySelector: () => null
  };
  const currentAction = {parentElement: currentBasket};
  const freshForm = {dataset: {liveState: 'ready'}, elements: {revision: {value: '1'}}, querySelector: () => ({textContent: ''})};
  const freshHeader = {id: 'store-vv', childNodes: []};
  const freshHeading = {id: heading.id, childNodes: []};
  const freshBasket = {
    open: false, parentElement: {},
    querySelector: selector => selector === '#basket-action-right' ? freshBasketSummary : null,
    querySelectorAll: selector => selector === '.delivery-fees-form input[name=fee]' ? freshFees : []
  };
  const freshBasketSummary = Object.assign(new Control(), {id: 'basket-action-right'});
  const fresh = {
    getElementById(id) {
      return ({[refreshForm.id]: freshForm,
        [refreshLentaForm.id]: {dataset: {liveState: 'ready'}, elements: {revision: {value: '1'}}, querySelector: () => ({textContent: ''})},
        [heading.id]: freshHeading, 'store-vv': freshHeader,
        'store-lenta': {id: 'store-lenta', childNodes: []},
        'basket-action-right': {parentElement: freshBasket},
        'basket-action-left': {parentElement: freshBasket}})[id] || null;
    },
    querySelectorAll: selector => selector === 'td[headers$=" store-vv"]' ? [freshCell]
      : selector === 'td[headers$=" store-lenta"]' ? [freshLentaCell] : [],
    querySelector: selector => selector === '.common-summary' ? {childNodes: []} : null
  };
  const document = {
    body, documentElement: {},
    get activeElement() { return activeElement; },
    addEventListener(name, callback) { listeners[name] = callback; },
    createElement() { return {dataset: {}, setAttribute() {}}; },
    dispatchEvent() {},
    querySelectorAll(selector) {
      if (selector === '[data-live-refresh]') return [refreshLentaForm, refreshForm];
      if (selector === 'td[headers$=" store-vv"]') return [currentCell];
      if (selector === 'td[headers$=" store-lenta"]') return [lentaCell];
      return [];
    },
    querySelector: selector => selector === '.common-summary' ? summary : null,
    getElementById(id) {
      if (id === refreshForm.id) return refreshForm;
      if (id === refreshLentaForm.id) return refreshLentaForm;
      if (id === 'store-vv') return currentHeader;
      if (id === 'store-lenta') return {replaceChildren() {}};
      if (id === 'basket-action-right') return currentAction;
      if (id === 'basket-action-left') return currentAction;
      return null;
    }
  };
  class FormData {
    constructor() {}
    get() { return null; }
  }
  class DOMParser { parseFromString() { return fresh; } }
  class CustomEvent { constructor(name, options) { this.name = name; this.detail = options.detail; } }
  vm.runInNewContext(source, {
    document, location, URL, FormData, DOMParser, CustomEvent,
    fetch: async () => {
      await new Promise(resolve => setImmediate(resolve));
      return {
        ok: true, url: location.href,
        headers: {get: () => 'text/html; charset=utf-8'}, text: async () => '<main></main>'
      };
    }
  });
  return {listeners, chooseForm, submitter, currentCell, lentaCell, elsewhere, basketSummary, freshBasketSummary, feeDrafts, freshFees,
    get activeElement() { return activeElement; }, get opener() { return opener; }};
}

test('substitution keeps focus on another control reached while the request is pending', async () => {
  const h = harness({dialogOpen: true});
  const pending = h.listeners.submit({target: h.chooseForm, submitter: h.submitter, preventDefault() {}});
  h.elsewhere.focus();
  await pending;
  assert.equal(h.elsewhere.focused, true);
  assert.equal(h.activeElement, h.elsewhere);
  assert.equal(h.opener.focused, false);
});

test('one store quantity change syncs both columns and keeps unsaved fee fields', async () => {
  const h = harness({dialogOpen: false, feeValues: ['250', '99', '500'], quantityAction: true});
  await h.listeners.submit({target: h.chooseForm, submitter: h.submitter, preventDefault() {}});
  assert.equal(h.lentaCell.replaced, true);
  assert.deepEqual(h.freshFees.map(input => input.value), ['250', '99', '500']);
});

for (const action of ['select', 'undo']) {
  test(`substitution ${action} returns focus to the row action after replacing its card`, async () => {
    const h = harness({dialogOpen: action === 'select'});
    await h.listeners.submit({
      target: h.chooseForm,
      submitter: h.submitter,
      preventDefault() {}
    });
    assert.equal(h.opener.focused, true);
    assert.notEqual(h.opener, h.submitter);
    assert.equal(h.currentCell.error, undefined);
  });
}
