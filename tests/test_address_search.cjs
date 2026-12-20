const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('site/storefront/static/storefront/address-search.js', 'utf8');

test('changing the address discards pending and displayed choices', async () => {
  const control = () => ({listeners: {}, addEventListener(name, fn) { this.listeners[name] = fn; }});
  const input = {...control(), value: 'Байкальская 41', focus() {}, dispatchEvent(event) { this.listeners[event.type](); }};
  const button = control();
  const status = {};
  const results = {children: [], replaceChildren() { this.children = []; }, append(child) { this.children.push(child); }};
  const elements = {'input': input, '[data-find-address]': button, '[data-address-status]': status, '[data-address-results]': results};
  const group = {dataset: {addressSearch: '/addresses/search/'}, querySelector(selector) { return elements[selector]; }};
  const requests = [];
  const document = {querySelectorAll: () => [group], querySelector: () => ({value: 'csrf'}), createElement: control};
  vm.runInNewContext(source, {document, URLSearchParams, Event, fetch: (_, options) => new Promise(resolve => requests.push({resolve, options}))});

  const previous = button.listeners.click();
  input.value = 'Тверская 13';
  input.listeners.input();
  const current = button.listeners.click();
  requests[1].resolve({ok: true, json: async () => ({addresses: ['Москва, Тверская улица, 13']})});
  await current;
  requests[0].resolve({ok: true, json: async () => ({addresses: ['Москва, Байкальская улица, 41, корпус 1']})});
  await previous;
  assert.equal(results.children.length, 1);
  assert.equal(results.children[0].textContent, 'Москва, Тверская улица, 13');
  results.children[0].listeners.click();
  assert.equal(input.value, 'Москва, Тверская улица, 13');
  assert.equal(results.hidden, true);
  assert.equal(status.textContent, 'Адрес выбран');
});
