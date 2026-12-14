const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

const source = fs.readFileSync('agregatorik/web/app.js', 'utf8');

function client({ sdk = true, responses = [] } = {}) {
  class Element {
    constructor() { this.hidden = false; this.children = []; this.events = {}; this.textContent = ''; }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    setAttribute() {}
    addEventListener(event, callback) { this.events[event] = callback; }
    removeEventListener(event) { delete this.events[event]; }
    querySelectorAll() {
      const walk = (item) => [item, ...item.children.flatMap(walk)];
      return this.children.flatMap(walk).filter((item) => item.tag === 'button' && !item.disabled);
    }
    async click() { return this.events.click(); }
  }
  const elements = Object.fromEntries(['status', 'purchase', 'reload', 'close', 'items', 'baskets', 'address', 'telegram-sdk'].map((id) => [id, new Element()]));
  const calls = [];
  const telegram = { initData: 'signed-launch', ready() { this.isReady = true; }, close() {} };
  const context = {
    window: sdk ? { Telegram: { WebApp: telegram } } : {},
    document: { getElementById: (id) => elements[id], createElement: (tag) => Object.assign(new Element(), { tag }) },
    fetch: async (path, options) => {
      calls.push({ path, options });
      const value = responses.shift();
      if (value instanceof Error) throw value;
      return { ok: value.status < 400, status: value.status, json: async () => value.body };
    },
    AbortController, setTimeout, clearTimeout, Intl,
  };
  vm.runInNewContext(source, context);
  return { elements, telegram, calls };
}

const tick = () => new Promise((resolve) => setImmediate(resolve));
const draft = { id: 1, revision: 1, address: 'Москва', items: [{ index: 0, name: 'молоко', quantity: '1 л', minus: 750, plus: 1250 }], baskets: [] };

test('Telegram login loads the draft and recovers after a failed read', async () => {
  const app = client({ responses: [
    { status: 200, body: { token: 'session' } },
    { status: 200, body: { draft } },
    new Error('offline'), new Error('offline'),
    { status: 200, body: { draft } },
  ] });
  await tick();
  assert.equal(app.telegram.isReady, true);
  assert.equal(app.calls[0].path, '/api/session');
  assert.equal(app.elements.purchase.hidden, false);
  const plus = app.elements.items.children[0].children[0].children[1].children[2];
  await plus.click();
  assert.equal(app.elements.reload.hidden, false);
  assert.match(app.elements.status.textContent, /Нет соединения/);
  await app.elements.reload.click();
  assert.equal(app.elements.reload.hidden, true);
  assert.equal(app.elements.status.textContent, 'Черновик перечитан.');
  assert.equal(app.calls.filter((call) => call.options.method === 'PATCH').length, 1);
});

test('SDK loading failure is distinguishable from missing launch data', async () => {
  const app = client({ sdk: false });
  app.elements['telegram-sdk'].events.error();
  await tick();
  assert.match(app.elements.status.textContent, /Не удалось подключиться к Telegram/);
  assert.equal(app.calls.length, 0);
});
