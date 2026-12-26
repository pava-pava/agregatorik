(() => {
  const updatedTarget = document.querySelector('[data-updated-line]');
  if (updatedTarget) document.getElementById(updatedTarget.dataset.updatedLine)?.focus();
  const content = document.querySelector('.demo-content');
  const restoreFocusId = content?.dataset.restoreFocus;
  document.addEventListener?.('click', event => {
    const link = event.target.closest?.('[data-composition-open]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const target = document.getElementById(link.hash.slice(1));
    const basket = target?.closest('details');
    if (basket) {
      basket.open = true;
      target.focus({preventScroll: true});
    }
  });
  const fourStoreScroll = document.querySelector('.demo-four-scroll');
  if (fourStoreScroll) {
    const saved = sessionStorage.getItem('demo-comparison-scroll');
    if (saved !== null) {
      fourStoreScroll.scrollLeft = Number(saved);
      sessionStorage.removeItem('demo-comparison-scroll');
    }
    content.addEventListener('submit', () => {
      sessionStorage.setItem('demo-comparison-scroll', String(fourStoreScroll.scrollLeft));
    });
  }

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
          document.querySelector('.comparison-costs')?.setAttribute('hidden', '');
          document.querySelector('.comparison-price-key')?.setAttribute('hidden', '');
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

  function bindControls(scope) {
    scope.querySelectorAll('[data-substitute-open]').forEach((button) => {
      button.addEventListener('click', () => {
        const dialog = button.nextElementSibling;
        if (dialog?.showModal) {
          dialog.showModal();
          if (dialog.dataset.refreshAnalog === "true") {
            delete dialog.dataset.refreshAnalog;
            dialog.querySelector('[data-analog-search]')?.requestSubmit();
          }
        }
      });
    });
    scope.querySelectorAll('[data-substitute-dialog]').forEach((dialog) => {
      const query = dialog.querySelector('[data-substitute-query]');
      const empty = dialog.querySelector('[data-substitute-empty]');
      const search = dialog.querySelector('[data-analog-search]');
      const results = dialog.querySelector('[data-analog-results]');
      if (search && results) {
        const input = search.querySelector('input[name=q]');
        const button = search.querySelector('button');
        const status = search.querySelector('[data-analog-status]');
        let generation = 0;
        function invalidate(message, refresh = false) {
          generation += 1;
          button.disabled = false;
          results.replaceChildren();
          status.textContent = message;
          delete dialog.dataset.refreshAnalog;
          if (refresh && input.value.trim()) dialog.dataset.refreshAnalog = "true";
        }
        input.addEventListener('input', () => invalidate('Нажмите «Найти в магазине», чтобы обновить результаты.'));
        dialog.addEventListener('analog-search-invalidated', () => invalidate('Состав изменился. Поиск будет обновлён.', true));
        search.addEventListener('submit', async event => {
          event.preventDefault();
          if (button.disabled) return;
          const body = new FormData(search);
          const version = ++generation;
          const current = () => version === generation && input.value.trim() === String(body.get('q')).trim()
            && search.elements.request_id.value === body.get('request_id')
            && search.elements.revision.value === body.get('revision');
          delete dialog.dataset.refreshAnalog;
          button.disabled = true;
          results.replaceChildren();
          status.textContent = 'Ищем в магазине…';
          try {
            const response = await fetch(search.action, {method: 'POST', body});
            if (!response.ok) throw new Error();
            const fragment = new DOMParser().parseFromString(await response.text(), 'text/html');
            if (!current()) return;
            const cards = [...fragment.querySelectorAll('article[data-substitute-option]')];
            results.replaceChildren(...cards);
            status.textContent = cards.length ? `Найдено: ${cards.length}` : 'Подходящих товаров не найдено.';
          } catch {
            if (current()) status.textContent = 'Не удалось выполнить поиск. Повторите запрос.';
          } finally {
            if (version === generation) button.disabled = false;
          }
        });
      }
      dialog.querySelector('[data-substitute-close]')?.addEventListener('click', () => dialog.close());
      dialog.addEventListener('click', event => { if (event.target === dialog) dialog.close(); });
      query?.addEventListener('input', () => {
        const term = query.value.trim().toLocaleLowerCase('ru');
        let count = 0;
        dialog.querySelectorAll('[data-substitute-option]').forEach(option => {
          option.hidden = Boolean(term) && !option.dataset.name.includes(term);
          if (!option.hidden) count += 1;
        });
        if (empty) empty.hidden = count > 0;
      });
    });
    scope.querySelectorAll('[data-composition-return]').forEach((link) => {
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

    scope.querySelectorAll('.purchase-substitute-form').forEach((form) => {
      const more = form.querySelector('[data-substitute-more]');
      const search = form.querySelector('[data-substitute-search]');
      const query = form.querySelector('[data-substitute-query]');
      const empty = form.querySelector('[data-substitute-empty]');
      const confirm = form.querySelector('button[type="submit"]');
      const options = [...form.querySelectorAll('[data-substitute-option]')];
      if (!more || !search || !query) return;
      const update = () => {
        const expanded = !search.hidden;
        more.hidden = expanded;
        const term = query.value.trim().toLocaleLowerCase('ru');
        let count = 0;
        options.forEach((option, index) => {
          const visible = (expanded || index < 4) && (!term || option.dataset.name.includes(term));
          option.hidden = !visible;
          const radio = option.querySelector('input[type="radio"]');
          if (radio) radio.disabled = !visible;
          if (!visible && radio) radio.checked = false;
          if (visible) count += 1;
        });
        if (empty) empty.hidden = !term || count > 0;
        if (confirm) confirm.disabled = count === 0;
      };
      more.addEventListener('click', () => { search.hidden = false; update(); query.focus(); });
      query.addEventListener('input', update);
      query.addEventListener('keydown', (event) => { if (event.key === 'Enter') event.preventDefault(); });
      form.addEventListener('reset', () => queueMicrotask(() => { query.value = ''; search.hidden = true; update(); }));
      update();
    });

    scope.querySelectorAll('.purchase-substitute-cancel').forEach((link) => {
      link.addEventListener('click', (event) => {
        const details = link.closest('.substitute-entry');
        if (!details) return;
        event.preventDefault();
        details.querySelector('form')?.reset();
        details.open = false;
        details.querySelector('summary')?.focus();
      });
    });
  }

  bindControls(document);
  const fitPhoto = image => {
    const frame = image.closest('.catalog-product-photo');
    frame.classList.add('has-photo');
    frame.classList.toggle('portrait-photo', image.naturalHeight > image.naturalWidth);
  };
  const photoSelector = '.offer-card-photo img, .substitute-options .catalog-product-photo img';
  document.addEventListener?.('load', event => {
    if (event.target.matches?.(photoSelector)) fitPhoto(event.target);
  }, true);
  document.querySelectorAll(photoSelector).forEach(image => {
    if (image.complete && image.naturalWidth) fitPhoto(image);
  });
  document.addEventListener?.('error', event => {
    const image = event.target;
    if (!image.matches?.(photoSelector)) return;
    const lookup = image.dataset.photoLookup;
    if (lookup) {
      delete image.dataset.photoLookup;
      image.src = lookup;
    } else {
      image.closest('.catalog-product-photo').classList.remove('has-photo', 'portrait-photo');
      image.remove();
    }
  }, true);

  const control = document.querySelector('.comparison-filter');
  const button = document.querySelector('#issues-filter');
  const status = document.querySelector('#filter-status');
  const groups = [...document.querySelectorAll('.product-group')];
  const priceKey = document.querySelector('.comparison-price-key');
  function updateLowestPrices() {
    if (!priceKey) return;
    let hasMinimum = false;
    for (const group of groups) {
      const offers = [...group.querySelectorAll('[data-comparable-cost]')];
      const costs = offers.map(offer => Number(offer.dataset.comparableCost));
      const minimum = Math.min(...costs);
      const comparable = costs.some(cost => cost > minimum);
      offers.forEach((offer, index) => {
        const lowest = comparable && costs[index] === minimum;
        offer.querySelector('.lowest-price-label').hidden = !lowest;
        if (lowest && !group.hidden) hasMinimum = true;
      });
    }
    priceKey.hidden = !hasMinimum;
  }
  if (!control || !button || !status || !groups.length) {
    if (restoreFocusId) document.getElementById(restoreFocusId)?.focus();
    return;
  }
  control.hidden = false;
  const initiallyFiltered = button.getAttribute('aria-pressed') === 'true';
  groups.forEach(group => { group.hidden = initiallyFiltered && group.dataset.unresolved !== 'true'; });
  updateLowestPrices();
  if (initiallyFiltered) status.textContent = `Показано позиций: ${groups.filter(group => !group.hidden).length}`;
  if (restoreFocusId) document.getElementById(restoreFocusId)?.focus();
  document.addEventListener?.('live-comparison-updated', ({detail}) => {
    detail.forEach(bindControls);
    for (const group of groups) {
      const needsAttention = Boolean(group.querySelector('.product-offers .missing'));
      group.dataset.unresolved = String(needsAttention);
      group.hidden = button.getAttribute('aria-pressed') === 'true' && !needsAttention;
      const label = group.querySelector('.issue-label');
      if (label && !needsAttention) label.remove();
      if (!label && needsAttention) {
        const indicator = document.createElement('span');
        indicator.className = 'issue-label';
        indicator.textContent = 'Требует внимания';
        group.querySelector('.comparison-product-actions, .product-heading th').append(indicator);
      }
    }
    button.textContent = `Требуют выбора: ${groups.filter(group => group.dataset.unresolved === 'true').length}`;
    updateLowestPrices();
    if (button.getAttribute('aria-pressed') === 'true') {
      status.textContent = `Показано позиций: ${groups.filter(group => !group.hidden).length}`;
    }
  });
  button.addEventListener('click', () => {
    const filtered = button.getAttribute('aria-pressed') !== 'true';
    button.setAttribute('aria-pressed', String(filtered));
    groups.forEach(group => { group.hidden = filtered && group.dataset.unresolved !== 'true'; });
    updateLowestPrices();
    const count = groups.filter(group => !group.hidden).length;
    status.textContent = filtered ? `Показано позиций: ${count}` : 'Показаны все позиции';
  });
})();
