(() => {
  const dialog = document.getElementById("catalog-dialog");
  const editor = document.getElementById("purchase-editor");
  const demoButton = document.getElementById("demo-catalog-open");
  const liveButton = document.getElementById("vv-catalog-open");
  const demoPanel = document.getElementById("demo-catalog-panel");
  const livePanel = document.getElementById("vv-catalog-panel");
  const form = document.getElementById("vv-catalog-form");
  const query = document.getElementById("vv-catalog-query");
  const status = document.getElementById("vv-catalog-status");
  const results = document.getElementById("vv-catalog-results");
  const retry = document.getElementById("vv-catalog-retry");
  let latestRequest = 0;

  function resetResults() {
    latestRequest += 1;
    results.replaceChildren();
    status.textContent = "";
    retry.hidden = true;
  }

  function setMode(live) {
    resetResults();
    demoPanel.hidden = live;
    livePanel.hidden = !live;
    demoButton.setAttribute("aria-pressed", String(!live));
    liveButton.setAttribute("aria-pressed", String(live));
    if (live) dialog.removeAttribute("aria-describedby");
    else dialog.setAttribute("aria-describedby", "catalog-note");
    (live ? query : document.getElementById("catalog-search")).focus();
  }

  function productCard(item) {
    const card = document.createElement("article");
    card.dataset.productId = item.id;
    const name = document.createElement("h3");
    name.textContent = item.name;
    card.append(name);
    if (item.pack) {
      const pack = document.createElement("p");
      pack.textContent = item.pack;
      card.append(pack);
    }
    const price = document.createElement("strong");
    price.textContent = item.price || "Цена не подтверждена";
    card.append(price);
    if (item.condition) {
      const condition = document.createElement("p");
      condition.textContent = item.condition;
      card.append(condition);
    }
    const availability = document.createElement("p");
    availability.textContent = "Наличие по адресу неизвестно";
    card.append(availability);
    return card;
  }

  const editorVersion = () => ["purchase_id", "revision", "text", "address"]
    .map((field) => editor.elements.namedItem(field).value).join("\u0000");

  async function search() {
    resetResults();
    const term = query.value.trim();
    if (!term) {
      status.textContent = "Введите название товара.";
      query.focus();
      return;
    }
    const requestId = latestRequest;
    const version = editorVersion();
    const isCurrent = () => requestId === latestRequest && dialog.open && !livePanel.hidden
      && query.value.trim() === term && editorVersion() === version;
    const body = new URLSearchParams(new FormData(form));
    body.set("q", term);
    for (const field of ["purchase_id", "revision"]) {
      body.set(field, editor.elements.namedItem(field).value);
    }
    status.textContent = "Ищем в общем каталоге ВкусВилла…";
    try {
      const response = await fetch(form.action, {method: "POST", body});
      if (!isCurrent()) return;
      if (response.status === 409) {
        status.textContent = "Список изменился. Откройте актуальный список и повторите поиск.";
        return;
      }
      if (!response.ok) throw new Error("Запрос завершился ошибкой");
      const {items} = await response.json();
      if (!isCurrent()) return;
      results.replaceChildren(...items.map(productCard));
      status.textContent = items.length ? `Найдено: ${items.length}` : "Ничего не найдено.";
    } catch {
      if (!isCurrent()) return;
      status.textContent = "Не удалось загрузить каталог ВкусВилла.";
      retry.hidden = false;
    }
  }

  liveButton.addEventListener("click", () => setMode(true));
  demoButton.addEventListener("click", () => setMode(false));
  document.getElementById("catalog-open").addEventListener("click", () => {
    if (!livePanel.hidden) query.focus();
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    search();
  });
  retry.addEventListener("click", search);
  query.addEventListener("input", resetResults);
  editor.addEventListener("input", resetResults);
  dialog.addEventListener("close", resetResults);
  window.addEventListener("pagehide", resetResults);
})();
