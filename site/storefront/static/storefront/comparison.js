(() => {
  const updatedTarget = document.querySelector('[data-updated-line]');
  if (updatedTarget) document.getElementById(updatedTarget.dataset.updatedLine)?.focus();

  const control = document.querySelector('.comparison-filter');
  const button = document.querySelector('#issues-filter');
  const status = document.querySelector('#filter-status');
  const groups = [...document.querySelectorAll('.product-group')];
  if (!control || !button || !status || !groups.length) return;
  control.hidden = false;
  button.addEventListener('click', () => {
    const filtered = button.getAttribute('aria-pressed') !== 'true';
    button.setAttribute('aria-pressed', String(filtered));
    groups.forEach(group => { group.hidden = filtered && group.dataset.unresolved !== 'true'; });
    const count = groups.filter(group => !group.hidden).length;
    status.textContent = filtered ? `Показано позиций: ${count}` : 'Показаны все позиции';
  });
})();
