const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('site/storefront/static/storefront/comparison.js', 'utf8');
function harness(response, { editing = false } = {}) {
  const listeners = {};
  const compositionListeners = {};
  const button = { disabled: false, textContent: 'Обновить', getAttribute: () => 'true', setAttribute() {} };
  const status = { hidden: true, textContent: '' };
  const form = {
    action: '/purchases/5/comparison/refresh/', dataset: { comparisonUrl: '/purchases/5/comparison/' },
    hidden: false, elements: { issues_only: { value: '0' } },
    addEventListener(name, fn) { listeners[name] = fn; },
    querySelector() { return button; }
  };
  const hideable = () => ({ hidden: false, setAttribute(name) { if (name === 'hidden') this.hidden = true; } });
  const table = hideable(), summary = hideable(), filter = hideable(), composition = hideable();
  const generated = { textContent: 'Тестовое сравнение сформировано 15.12.2026, 14:25:00 (МСК).' };
  const groups = [{ dataset: { unresolved: 'true' }, hidden: false }, { dataset: { unresolved: 'false' }, hidden: false }];
  const filterButton = { getAttribute: () => 'true', setAttribute() {}, addEventListener() {} };
  const filterStatus = { textContent: '' };
  const compositionDetails = { open: true };
  const compositionTarget = {
    focused: false, scrolled: false,
    focus() { this.focused = true; },
    scrollIntoView() { this.scrolled = true; }
  };
  const compositionLink = {
    hash: '#basket-action-right',
    closest: selector => selector === '.basket-composition-store' ? compositionDetails : null,
    addEventListener(name, fn) { compositionListeners[name] = fn; }
  };
  const elements = {
    '.demo-content': { dataset: {} }, '.refresh-comparison': form, '#refresh-status': status,
    '#issues-filter': filterButton, '.comparison-filter': filter, '#filter-status': filterStatus,
    '.common-summary': summary, '.compare-table': table,
    '.basket-composition': composition,
    '.comparison-generated': generated,
    '.comparison-edit': editing ? {} : null
  };
  const written = [];
  const history = [];
  const document = {
    querySelector: key => elements[key] || null,
    querySelectorAll: key => key === '.product-group' ? groups : key === '[data-composition-return]' ? [compositionLink] : [],
    getElementById: id => id === 'basket-action-right' ? compositionTarget : null,
    open() {}, write: html => written.push(html), close() {}
  };
  const fetchCalls = [];
  const parsedHtml = [];
  const context = {
    document, window: { location: { href: 'http://localhost/purchases/5/comparison/', origin: 'http://localhost' }, history: { replaceState: (...args) => history.push(args) } },
    URL, FormData: class { constructor(value) { this.form = value; } },
    DOMParser: class { parseFromString(html) {
      parsedHtml.push(html);
      return { querySelector: selector => {
        const marker = selector.startsWith('.') ? `class="${selector.slice(1)}"` : `id="${selector.slice(1)}"`;
        return html.includes(marker) ? {} : null;
      } };
    } },
    fetch: async (url, options) => { fetchCalls.push({ url, options }); return response; },
    requestAnimationFrame: callback => callback(),
    console
  };
  vm.runInNewContext(source, context);
  return { listeners, compositionListeners, compositionDetails, compositionTarget, button, status, form, table, summary, filter, composition, generated, groups, written, history, fetchCalls, parsedHtml };
}

test('failed refresh keeps old comparison visible and offers retry', async () => {
  const h = harness({ ok: false, status: 503 });
  await h.listeners.submit({ preventDefault() {} });
  assert.equal(h.status.textContent, 'Не удалось обновить тестовое сравнение. Показаны предыдущие тестовые данные.');
  assert.equal(h.button.disabled, false);
  assert.equal(h.button.textContent, 'Повторить обновление');
  assert.equal(h.table.hidden, false);
  assert.equal(h.written.length, 0);
  assert.equal(h.history.length, 0);
  assert.equal(h.form.elements.issues_only.value, '1');
  assert.equal(h.generated.textContent, 'Тестовое сравнение сформировано 15.12.2026, 14:25:00 (МСК).');
});

test('stale revision hides old comparison instead of presenting it as current', async () => {
  const h = harness({ ok: false, status: 409 });
  await h.listeners.submit({ preventDefault() {} });
  assert.equal(h.table.hidden, true);
  assert.equal(h.summary.hidden, true);
  assert.equal(h.composition.hidden, true);
  assert.equal(h.form.hidden, true);
  assert.match(h.status.textContent, /Предыдущие результаты скрыты/);
});

test('successful refresh installs the single checked response', async () => {
  const fresh = '<main class="demo-content"><h1 id="comparison-title"></h1><p class="comparison-generated">Тестовое сравнение сформировано 15.12.2026, 14:25:08 (МСК).</p><table id="comparison-products"></table><section class="basket-composition"></section><section class="common-summary"></section><form class="refresh-comparison"></form></main>';
  const h = harness({ ok: true, status: 200, url: 'http://localhost/purchases/5/comparison/?refresh_revision=4&issues_only=1&return_focus=1', headers: { get: () => 'text/html; charset=utf-8' }, text: async () => fresh });
  await h.listeners.submit({ preventDefault() {} });
  assert.deepEqual(h.written, [fresh]);
  assert.match(h.written[0], /Тестовое сравнение сформировано 15\.12\.2026, 14:25:08 \(МСК\)\./);
  assert.equal(h.history[0][2], 'http://localhost/purchases/5/comparison/?refresh_revision=4&issues_only=1&return_focus=1');
  assert.equal(h.fetchCalls[0].options.credentials, 'same-origin');
  assert.equal(h.fetchCalls[0].options.headers['X-Requested-With'], 'fetch');
});

test('refresh is blocked while an edit form could contain unsaved text', async () => {
  const h = harness({ ok: true, status: 200 }, { editing: true });
  await h.listeners.submit({ preventDefault() {} });
  assert.equal(h.fetchCalls.length, 0);
  assert.match(h.status.textContent, /сохраните изменения или отмените редактирование/);
});

test('returning from a basket closes it and restores focus without fragment navigation', () => {
  const h = harness({ ok: true, status: 200 });
  let prevented = false;
  h.compositionListeners.click({ preventDefault() { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(h.compositionDetails.open, false);
  assert.equal(h.compositionTarget.scrolled, true);
  assert.equal(h.compositionTarget.focused, true);
  assert.equal(h.history.length, 0);
});

test('unexpected URL, content type, or document keeps the old screen', async (t) => {
  const validHtml = '<main class="demo-content"><h1 id="comparison-title"></h1><p class="comparison-generated">Тестовое сравнение сформировано 15.12.2026, 14:25:08 (МСК).</p><table id="comparison-products"></table><section class="basket-composition"></section><section class="common-summary"></section><form class="refresh-comparison"></form></main>';
  const cases = [
    ['redirected to another path', 'http://localhost/home/', 'text/html', validHtml],
    ['returned non-HTML', 'http://localhost/purchases/5/comparison/', 'application/json', validHtml],
    ['returned incomplete HTML', 'http://localhost/purchases/5/comparison/', 'text/html', '<html><body>error</body></html>']
  ];
  for (const [label, url, contentType, html] of cases) await t.test(label, async () => {
    const h = harness({ ok: true, status: 200, url, headers: { get: () => contentType }, text: async () => html });
    await h.listeners.submit({ preventDefault() {} });
    assert.equal(h.written.length, 0);
    assert.equal(h.history.length, 0);
    assert.equal(h.table.hidden, false);
    assert.match(h.status.textContent, /Показаны предыдущие тестовые данные/);
  });
});
