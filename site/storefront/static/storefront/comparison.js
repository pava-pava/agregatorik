(() => {
  const updatedTarget = document.querySelector('[data-updated-line]');
  if (updatedTarget) document.getElementById(updatedTarget.dataset.updatedLine)?.focus();
  const content = document.querySelector('.demo-content');
  const restoreFocusId = content?.dataset.restoreFocus;

  const refreshForm = document.querySelector('.refresh-comparison');
  const refreshStatus = document.querySelector('#refresh-status');
  if (refreshForm && refreshStatus) {
    refreshForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (document.querySelector('.comparison-edit')) {
        refreshStatus.hidden = false;
        refreshStatus.textContent = 'Сначала сохраните изменения или отмените редактирование.';
        return;
      }
      const filterButton = document.querySelector('#issues-filter');
      refreshForm.elements.issues_only.value = filterButton?.getAttribute('aria-pressed') === 'true' ? '1' : '0';
      const submit = refreshForm.querySelector('button[type="submit"]');
      submit.disabled = true;
      submit.textContent = 'Обновляем тестовое сравнение';
      refreshStatus.hidden = false;
      refreshStatus.textContent = 'Обновляем тестовое сравнение. Предыдущий результат остаётся видимым.';
      try {
        const response = await fetch(refreshForm.action, {
          method: 'POST', body: new FormData(refreshForm), credentials: 'same-origin',
          headers: { 'X-Requested-With': 'fetch' }
        });
        if (response.status === 409) {
          document.querySelector('.common-summary')?.setAttribute('hidden', '');
          document.querySelector('.compare-table')?.setAttribute('hidden', '');
          document.querySelector('.comparison-filter')?.setAttribute('hidden', '');
          document.querySelector('.basket-composition')?.setAttribute('hidden', '');
          refreshForm.hidden = true;
          refreshStatus.textContent = 'Список или адрес изменился. Предыдущие результаты скрыты; откройте список и сравните его снова.';
          return;
        }
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const responseUrl = new URL(response.url, window.location.href);
        const expectedUrl = new URL(refreshForm.dataset.comparisonUrl, window.location.href);
        if (responseUrl.origin !== window.location.origin || responseUrl.pathname !== expectedUrl.pathname) {
          throw new Error('Unexpected refresh URL');
        }
        const contentType = response.headers?.get('content-type') || '';
        if (!/^text\/html(?:\s*;|$)/i.test(contentType)) throw new Error('Unexpected refresh content type');
        const html = await response.text();
        const refreshedDocument = new DOMParser().parseFromString(html, 'text/html');
        if (!refreshedDocument.querySelector('.demo-content')
            || !refreshedDocument.querySelector('#comparison-title')
            || !refreshedDocument.querySelector('#comparison-products')
            || !refreshedDocument.querySelector('.common-summary')
            || !refreshedDocument.querySelector('.comparison-generated')
            || !refreshedDocument.querySelector('.basket-composition')
            || !refreshedDocument.querySelector('.refresh-comparison')) {
          throw new Error('Incomplete comparison document');
        }
        window.history.replaceState(null, '', responseUrl.href);
        document.open();
        document.write(html);
        document.close();
      } catch (_) {
        submit.disabled = false;
        submit.textContent = 'Повторить обновление';
        refreshStatus.textContent = 'Не удалось обновить тестовое сравнение. Показаны предыдущие тестовые данные.';
      }
    });
  }

  document.querySelectorAll('[data-composition-return]').forEach((link) => {
    link.addEventListener('click', (event) => {
      const details = link.closest('.basket-composition-store');
      const target = document.getElementById(link.hash.slice(1));
      if (!details || !target) return;
      event.preventDefault();
      details.open = false;
      target.scrollIntoView({ block: 'center' });
      requestAnimationFrame(() => target.focus({ preventScroll: true }));
    });
  });

  document.querySelectorAll('.purchase-substitute-cancel').forEach((link) => {
    link.addEventListener('click', (event) => {
      const details = link.closest('.substitute-entry');
      if (!details) return;
      event.preventDefault();
      details.querySelector('form')?.reset();
      details.open = false;
      details.querySelector('summary')?.focus();
    });
  });

  const control = document.querySelector('.comparison-filter');
  const button = document.querySelector('#issues-filter');
  const status = document.querySelector('#filter-status');
  const groups = [...document.querySelectorAll('.product-group')];
  if (!control || !button || !status || !groups.length) {
    if (restoreFocusId) document.getElementById(restoreFocusId)?.focus();
    return;
  }
  control.hidden = false;
  const initiallyFiltered = button.getAttribute('aria-pressed') === 'true';
  groups.forEach(group => { group.hidden = initiallyFiltered && group.dataset.unresolved !== 'true'; });
  if (initiallyFiltered) status.textContent = `Показано позиций: ${groups.filter(group => !group.hidden).length}`;
  if (restoreFocusId) document.getElementById(restoreFocusId)?.focus();
  button.addEventListener('click', () => {
    const filtered = button.getAttribute('aria-pressed') !== 'true';
    button.setAttribute('aria-pressed', String(filtered));
    groups.forEach(group => { group.hidden = filtered && group.dataset.unresolved !== 'true'; });
    const count = groups.filter(group => !group.hidden).length;
    status.textContent = filtered ? `Показано позиций: ${count}` : 'Показаны все позиции';
  });
})();
