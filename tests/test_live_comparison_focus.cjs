const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('site/storefront/static/storefront/live-comparison.js', 'utf8');

function harness({ dialogOpen }) {
  const listeners = {};
  const location = new URL('http://localhost/purchases/5/comparison/?live=1');
  const body = {};
  let activeElement;
  class Control {
    constructor() { this.disabled = false; this.isConnected = true; this.focused = false; }
    focus() { this.focused = true; activeElement = this; }
  }
  let opener = new Control();
  const submitter = new Control();
  activeElement = submitter;
  const headers = 'product-line1 store-vv';
  const currentCell = {
    getAttribute: name => name === 'headers' ? headers : null,
    querySelectorAll: () => [],
    querySelector(selector) {
      if (selector === ':scope > .missing') return {textContent: 'Старая карточка'};
      if (selector === '[data-substitute-open]') return opener;
      return null;
    },
    replaceChildren() { opener = new Control(); activeElement = body; },
    append(error) { this.error = error; }
  };
  const freshCell = {
    childNodes: ['new card'],
    getAttribute: name => name === 'headers' ? headers : null,
    querySelectorAll: () => [],
    querySelector: () => null
  };
  const group = {
    querySelector: selector => selector === '.product-heading th' ? heading : null,
    querySelectorAll: selector => selector === 'td[headers$=" store-vv"]' ? [currentCell] : []
  };
  const heading = {id: 'product-line1', querySelectorAll: () => []};
  const currentHeader = {replaceChildren() {}};
  const currentBasket = {open: false, replaceWith() {}};
  const summary = {replaceChildren() {}};
  const status = {textContent: ''};
  const refreshForm = {
    id: 'refresh-live-vv', dataset: {liveRefresh: 'vv', liveState: 'ready'},
    elements: {revision: {value: '1'}},
    querySelector: () => status,
    addEventListener() {}
  };
  const dialog = {close() { activeElement = body; }};
  const chooseForm = {
    elements: {line_id: {value: 'line1'}, store: {value: 'vv'}},
    matches(selector) { return selector === 'form[action$="/live/choose/"]'; },
    closest(selector) {
      if (selector === '.product-group') return group;
      if (selector === 'dialog') return dialogOpen ? dialog : null;
      return null;
    },
    contains: element => element === submitter,
    getAttribute: () => '/purchases/5/comparison/live/choose/',
    setAttribute() {}, removeAttribute() {},
    querySelector: () => null
  };
  const currentAction = {parentElement: currentBasket};
  const freshForm = {dataset: {liveState: 'ready'}, elements: {revision: {value: '1'}}, querySelector: () => ({textContent: ''})};
  const freshHeader = {id: 'store-vv', childNodes: []};
  const freshHeading = {id: heading.id, childNodes: []};
  const freshBasket = {open: false, parentElement: {}};
  const fresh = {
    getElementById(id) {
      return ({[refreshForm.id]: freshForm, [heading.id]: freshHeading, 'store-vv': freshHeader,
        'basket-action-right': {parentElement: freshBasket}})[id] || null;
    },
    querySelectorAll: selector => selector === 'td[headers$=" store-vv"]' ? [freshCell] : [],
    querySelector: selector => selector === '.common-summary' ? {childNodes: []} : null
  };
  const document = {
    body, documentElement: {},
    get activeElement() { return activeElement; },
    addEventListener(name, callback) { listeners[name] = callback; },
    createElement() { return {dataset: {}, setAttribute() {}}; },
    dispatchEvent() {},
    querySelectorAll(selector) {
      if (selector === '[data-live-refresh]') return [refreshForm];
      if (selector === 'td[headers$=" store-vv"]') return [currentCell];
      return [];
    },
    querySelector: selector => selector === '.common-summary' ? summary : null,
    getElementById(id) {
      if (id === refreshForm.id) return refreshForm;
      if (id === 'store-vv') return currentHeader;
      if (id === 'basket-action-right') return currentAction;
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
    fetch: async () => ({
      ok: true, url: location.href,
      headers: {get: () => 'text/html; charset=utf-8'}, text: async () => '<main></main>'
    })
  });
  return {listeners, chooseForm, submitter, currentCell, get opener() { return opener; }};
}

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
