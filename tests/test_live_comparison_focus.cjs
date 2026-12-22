const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('site/storefront/static/storefront/live-comparison.js', 'utf8');

function harness({ dialogOpen, feeValues = [], quantityAction = false, actionStore = 'vv',
  staleInlineError = false, freshLentaChanged = true, freshLentaProductId = 'lenta-milk' }) {
  const listeners = {};
  const location = new URL('http://localhost/purchases/5/comparison/?live=1');
  const body = {};
  let activeElement;
  const feeDrafts = feeValues.map((value, index) => ({id: String(index), value, defaultValue: ''}));
  const freshFees = feeValues.map((_, index) => ({id: String(index), value: '', defaultValue: ''}));
  class Control {
    constructor() { this.disabled = false; this.isConnected = true; this.focused = false; }
    focus() { this.focused = true; activeElement = this; }
  }
  let opener = new Control();
  const submitter = new Control();
  const elsewhere = new Control();
  const basketSummaryLeft = Object.assign(new Control(), {id: 'basket-action-left'});
  const basketSummaryRight = Object.assign(new Control(), {id: 'basket-action-right'});
  activeElement = submitter;
  const headers = 'product-line1 store-vv';
  const lentaHeaders = 'product-line1 store-lenta';
  let hasInlineError = staleInlineError;
  let hasLentaInlineError = staleInlineError;
  let currentLentaQuantity;
  const currentCell = {
    getAttribute: name => name === 'headers' ? headers : null,
    querySelectorAll: selector => selector === '[role="alert"]' && hasInlineError ? [{textContent: 'Старая ошибка'}] : [],
    querySelector(selector) {
      if (selector === ':scope > .missing') return {textContent: 'Старая карточка'};
      if (selector === '[data-substitute-open]') return opener;
      return null;
    },
    replaceChildren() { this.replaced = true; hasInlineError = false; opener = new Control(); if (activeElement !== elsewhere) activeElement = body; },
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
    querySelectorAll: selector => selector === 'input[name="quantity"]' ? [currentLentaQuantity]
      : selector === '[role="alert"]' && hasLentaInlineError ? [{textContent: 'Старая ошибка'}] : [],
    querySelector: () => null,
    replaceChildren() { this.replaced = true; hasLentaInlineError = false; currentLentaQuantity = freshLentaQuantity; }
  };
  const freshLentaCell = {
    childNodes: ['new Lenta card'],
    getAttribute: name => name === 'headers' ? lentaHeaders : null,
    querySelectorAll: selector => selector === 'input[name="quantity"]' ? [freshLentaQuantity]
      : selector === '[role="alert"]' && freshLentaChanged ? [{textContent: 'Изменилось'}] : [], querySelector: () => null
  };
  const group = {
    querySelector: selector => selector === '.product-heading th' ? heading : null,
    querySelectorAll: selector => selector === 'td[headers$=" store-vv"]' ? [currentCell]
      : selector === 'td[headers$=" store-lenta"]' ? [lentaCell] : []
  };
  const heading = {
    id: 'product-line1', querySelectorAll: () => [], replaceChildren() {},
    querySelector: selector => selector === 'input[name="revision"]' ? {value: '1'} : null
  };
  const currentHeader = {replaceChildren() {}};
  const leftBasket = {
    open: false,
    contains: element => element === basketSummaryLeft,
    querySelectorAll: selector => selector === '.delivery-fees-form input[name=fee]' ? feeDrafts : [],
    replaceWith() { this.replaced = true; if (activeElement === basketSummaryLeft) activeElement = body; }
  };
  const rightBasket = {
    open: false,
    contains: element => element === basketSummaryRight,
    querySelectorAll: selector => selector === '.delivery-fees-form input[name=fee]' ? feeDrafts : [],
    replaceWith() { this.replaced = true; if (activeElement === basketSummaryRight) activeElement = body; }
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
    elements: {line_id: {value: 'line1'}, store: {value: actionStore}},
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
  const freshForm = {dataset: {liveState: 'ready'}, elements: {revision: {value: '1'}}, querySelector: () => ({textContent: ''})};
  const freshHeader = {id: 'store-vv', childNodes: []};
  const freshHeading = {id: heading.id, childNodes: [], querySelector: () => null};
  const freshLeftBasket = {
    open: false, parentElement: {},
    querySelector: selector => selector === '#basket-action-left' ? freshLeftBasketSummary : null,
    querySelectorAll: selector => selector === '.delivery-fees-form input[name=fee]' ? freshFees : []
  };
  const freshRightBasket = {
    open: false, parentElement: {},
    querySelector: selector => selector === '#basket-action-right' ? freshRightBasketSummary : null,
    querySelectorAll: selector => selector === '.delivery-fees-form input[name=fee]' ? freshFees : []
  };
  const freshLeftBasketSummary = Object.assign(new Control(), {id: 'basket-action-left'});
  const freshRightBasketSummary = Object.assign(new Control(), {id: 'basket-action-right'});
  const lentaQuantityForm = {elements: {product_id: {value: 'lenta-milk'}}};
  const freshLentaQuantityForm = {elements: {product_id: {value: freshLentaProductId}}};
  const quantityInput = (form, value) => ({
    value, defaultValue: '2',
    closest: selector => selector === 'form' ? form
      : selector === '.quantity-stepper-value' ? {querySelector: () => ({textContent: 'шт'})} : null
  });
  const lentaQuantity = quantityInput(lentaQuantityForm, '7');
  const freshLentaQuantity = quantityInput(freshLentaQuantityForm, '2');
  currentLentaQuantity = lentaQuantity;
  const costs = {contains: () => false, querySelectorAll: () => feeDrafts, replaceWith() {}};
  const freshCosts = {querySelectorAll: () => freshFees};
  const fresh = {
    getElementById(id) {
      return ({'costs-left': freshCosts, 'costs-right': freshCosts, [refreshForm.id]: freshForm,
        [refreshLentaForm.id]: {dataset: {liveState: 'ready'}, elements: {revision: {value: '1'}}, querySelector: () => ({textContent: ''})},
        [heading.id]: freshHeading, 'store-vv': freshHeader,
        'store-lenta': {id: 'store-lenta', childNodes: []},
        'basket-action-right': {parentElement: freshRightBasket},
        'basket-action-left': {parentElement: freshLeftBasket}})[id] || null;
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
      if (id === 'costs-left' || id === 'costs-right') return costs;
      if (id === refreshForm.id) return refreshForm;
      if (id === refreshLentaForm.id) return refreshLentaForm;
      if (id === 'store-vv') return currentHeader;
      if (id === 'store-lenta') return {replaceChildren() {}};
      if (id === 'basket-action-right') return {parentElement: rightBasket};
      if (id === 'basket-action-left') return {parentElement: leftBasket};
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
  return {listeners, chooseForm, submitter, currentCell, lentaCell, elsewhere, basketSummaryLeft, basketSummaryRight,
    leftBasket, rightBasket, freshLeftBasketSummary, freshRightBasketSummary, feeDrafts, freshFees,
    lentaQuantity, freshLentaQuantity,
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

test('one store quantity change updates that basket and preserves the other store draft', async () => {
  const h = harness({dialogOpen: false, feeValues: ['250', '99', '500', 'Card', '5', '100'], quantityAction: true});
  await h.listeners.submit({target: h.chooseForm, submitter: h.submitter, preventDefault() {}});
  assert.equal(h.currentCell.replaced, true);
  assert.equal(h.lentaCell.replaced, true);
  assert.equal(h.freshLentaQuantity.value, '7');
  assert.equal(h.leftBasket.replaced, true);
  assert.equal(h.rightBasket.replaced, true);
  assert.deepEqual(h.freshFees.map(input => input.value), ['250', '99', '500', 'Card', '5', '100']);
});

test('common quantity update clears an inline error with unchanged store content', async () => {
  const h = harness({dialogOpen: false, quantityAction: true, actionStore: 'all',
    staleInlineError: true, freshLentaChanged: false});
  await h.listeners.submit({target: h.chooseForm, submitter: h.submitter, preventDefault() {}});
  assert.equal(h.lentaCell.replaced, true);
  assert.deepEqual(h.lentaCell.querySelectorAll('[role="alert"]'), []);
});

test('quantity draft is not copied to a different product in the other store', async () => {
  const h = harness({dialogOpen: false, quantityAction: true, freshLentaProductId: 'lenta-juice'});
  await h.listeners.submit({target: h.chooseForm, submitter: h.submitter, preventDefault() {}});
  assert.equal(h.lentaCell.replaced, true);
  assert.equal(h.freshLentaQuantity.value, '2');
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
