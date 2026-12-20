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
    ...control(), id: 'address-options', hidden: true, children: [],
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
    replyStreets(index, streets) { requests[index].resolve({ok: true, json: async () => ({addresses: [], streets})}); },
    focus() { input.listeners.focus(); },
    key(key) { const event = {key, prevented: false, preventDefault() { this.prevented = true; }, stopPropagation() {}}; input.listeners.keydown(event); return event; },
  };
}

test('street search starts before house number, then house search debounces changes', async () => {
  const page = harness();
  page.type('Бай');
  page.type('Байкал');
  assert.equal(page.timers.size, 1);
  assert.equal(page.requests.length, 0);
  const streetPending = page.runTimer();
  assert.equal(page.requests[0].options.body.get('address'), 'Байкал');
  page.replyStreets(0, ['Москва, Байкальская улица']);
  await streetPending;
  assert.equal(page.status.textContent, 'Выберите улицу');
  page.results.children[0].click();
  assert.equal(page.input.value, 'Москва, Байкальская улица, ');
  assert.equal(page.status.textContent, 'Загружаем дома и корпуса…');
  assert.equal(page.results.hidden, false);
  assert.equal(page.results.attributes['aria-busy'], 'true');
  assert.equal(page.timers.size, 0);
  assert.equal(page.requests[1].options.body.get('street'), 'Москва, Байкальская улица');
  page.reply(1, ['Москва, Байкальская улица, 4', 'Москва, Байкальская улица, 41, корпус 1', 'Москва, Байкальская улица, 41, корпус 2']);
  await new Promise(setImmediate);
  assert.equal(page.results.children.length, 3);
  page.type('Москва, Байкальская улица, 4');
  page.type('Москва, Байкальская улица, 41');
  assert.equal(page.timers.size, 1);
  assert.equal(page.requests.length, 2);
  assert.equal(page.results.children.length, 2);
  page.type('Москва, Байкальская улица, 41к2');
  assert.equal(page.results.children.length, 1);
  assert.equal(page.results.children[0].textContent, 'Москва, Байкальская улица, 41, корпус 2');
  assert.equal(page.input.attributes['aria-expanded'], 'true');
  page.results.children[0].click();
  assert.equal(page.input.value, 'Москва, Байкальская улица, 41, корпус 2');
  assert.equal(page.results.hidden, true);
  assert.equal(page.timers.size, 0);
  assert.equal(page.status.textContent, 'Адрес выбран');
});

const street1905 = 'Москва, улица 1905 года';
const houses1905 = [1, 3, 4].map(number => `${street1905}, 7, строение ${number}`);

async function selectStreet1905(page) {
  page.type('1905 года');
  const search = page.runTimer();
  page.replyStreets(0, [street1905]);
  await search;
  page.results.children[0].click();
}

test('street house list and exact lookup merge in both response orders', async () => {
  for (const exactFirst of [true, false]) {
    const page = harness();
    await selectStreet1905(page);
    page.type(`${street1905}, 7`);
    const exact = page.runTimer();
    if (exactFirst) {
      page.reply(2, houses1905.slice(1));
      await exact;
      assert.equal(page.results.children.length, 2);
      page.reply(1, houses1905);
      await new Promise(setImmediate);
    } else {
      page.reply(1, houses1905);
      await new Promise(setImmediate);
      assert.equal(page.results.children.length, 3);
      page.reply(2, houses1905.slice(1));
      await exact;
    }
    assert.deepEqual(page.results.children.map(child => child.textContent), houses1905);
  }
});

test('late street list never reopens dismissed or selected suggestions', async () => {
  for (const choose of [false, true]) {
    const page = harness();
    await selectStreet1905(page);
    page.type(`${street1905}, 7`);
    const exact = page.runTimer();
    page.reply(2, houses1905.slice(1));
    await exact;
    if (choose) page.results.children[0].click();
    else page.key('Escape');
    page.reply(1, houses1905);
    await new Promise(setImmediate);
    assert.equal(page.results.hidden, true);
    assert.equal(page.results.children.length, 0);
    if (choose) assert.equal(page.input.value, houses1905[1]);
    else {
      page.focus();
      assert.deepEqual(page.results.children.map(child => child.textContent), houses1905);
    }
  }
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
  assert.equal(page.key('Escape').prevented, true);
  assert.equal(page.results.hidden, true);
  page.focus();
  assert.equal(page.results.children[0].textContent, 'Москва, Тверская улица, 13');
  assert.equal(page.key('Escape').prevented, true);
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
