const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('site/storefront/static/storefront/address-search.js', 'utf8');

function harness() {
  const control = () => ({
    listeners: {}, attributes: {},
    addEventListener(name, fn) { this.listeners[name] = fn; },
    setAttribute(name, value) { this.attributes[name] = value; },
    removeAttribute(name) { delete this.attributes[name]; },
    scrollIntoView() {}, click() { this.listeners.click(); },
  });
  const input = {...control(), value: '', focus() {}, dispatchEvent(event) { this.listeners[event.type](); }};
  const status = {};
  const results = {
    id: 'address-options', hidden: true, children: [],
    replaceChildren() { this.children = []; }, append(child) { this.children.push(child); },
    querySelectorAll() { return this.children; }, contains(child) { return this.children.includes(child); },
  };
  const elements = {'input': input, '[data-address-status]': status, '[data-address-results]': results};
  const group = {...control(), dataset: {addressSearch: '/addresses/search/'}, querySelector(selector) { return elements[selector]; }, contains(child) { return Object.values(elements).includes(child); }};
  const document = {...control(), querySelectorAll: () => [group], querySelector: () => ({value: 'csrf'}), createElement: control};
  const requests = [], timers = new Map();
  let serial = 0;
  vm.runInNewContext(source, {
    document, URLSearchParams, Event,
    setTimeout(fn, delay) { assert.equal(delay, 550); timers.set(++serial, fn); return serial; },
    clearTimeout(id) { timers.delete(id); },
    fetch: (_, options) => new Promise(resolve => requests.push({resolve, options})),
  });
  return {
    input, status, results, requests, timers,
    type(value) { input.value = value; input.listeners.input(); },
    runTimer() { const [id, fn] = timers.entries().next().value; timers.delete(id); return fn(); },
    reply(index, addresses) { requests[index].resolve({ok: true, json: async () => ({addresses})}); },
    key(key) { const event = {key, prevented: false, preventDefault() { this.prevented = true; }, stopPropagation() {}}; input.listeners.keydown(event); return event; },
  };
}

test('search waits for a house number and debounces changes', async () => {
  const page = harness();
  page.type('Байкальская');
  assert.equal(page.timers.size, 0);
  page.type('Байкальская 4');
  page.type('Байкальская 41');
  assert.equal(page.timers.size, 1);
  assert.equal(page.requests.length, 0);
  const pending = page.runTimer();
  assert.equal(page.requests[0].options.body.get('address'), 'Байкальская 41');
  page.reply(0, ['Москва, Байкальская улица, 41, корпус 1']);
  await pending;
  assert.equal(page.input.attributes['aria-expanded'], 'true');
  page.results.children[0].click();
  assert.equal(page.input.value, 'Москва, Байкальская улица, 41, корпус 1');
  assert.equal(page.results.hidden, true);
  assert.equal(page.timers.size, 0);
  assert.equal(page.status.textContent, 'Адрес выбран');
});

test('changing or dismissing the address discards pending and displayed choices', async () => {
  const page = harness();
  page.type('Байкальская 41');
  const previous = page.runTimer();
  page.type('Тверская 13');
  const current = page.runTimer();
  page.reply(1, ['Москва, Тверская улица, 13']);
  await current;
  page.reply(0, ['Москва, Байкальская улица, 41, корпус 1']);
  await previous;
  assert.equal(page.results.children.length, 1);
  assert.equal(page.results.children[0].textContent, 'Москва, Тверская улица, 13');
  assert.equal(page.key('ArrowDown').prevented, true);
  assert.equal(page.input.attributes['aria-activedescendant'], 'address-options-0');
  assert.equal(page.key('Enter').prevented, true);
  assert.equal(page.input.value, 'Москва, Тверская улица, 13');
  assert.equal(page.input.attributes['aria-expanded'], 'false');
  assert.equal(page.input.attributes['aria-activedescendant'], undefined);
  page.type('Арбат 1');
  const cancelled = page.runTimer();
  assert.equal(page.key('Escape').prevented, true);
  page.reply(2, ['Москва, Арбат, 1']);
  await cancelled;
  assert.equal(page.results.hidden, true);
  assert.equal(page.results.children.length, 0);
});
