(() => {
  const dialog = document.getElementById("catalog-dialog");
  const editor = document.getElementById("purchase-editor");
  const demoButton = document.getElementById("demo-catalog-open");
  const liveButton = document.getElementById("live-catalog-open");
  const demoPanel = document.getElementById("demo-catalog-panel");
  const livePanel = document.getElementById("live-catalog-panel");
  const form = document.getElementById("live-catalog-form");
  const input = document.getElementById("live-catalog-query");
  const pairs = document.getElementById("live-catalog-pairs");
  const toggle = document.getElementById("catalog-pair-toggle");
  const sections = Object.fromEntries([...livePanel.querySelectorAll("[data-live-store]")].map((element) => [element.dataset.liveStore, {
    store: element.dataset.liveStore,
    endpoint: element.dataset.endpoint,
    address: element.querySelector("[data-live-address]"),
    status: element.querySelector("[data-live-status]"),
    items: [],
    state: "idle",
    retry: element.querySelector("[data-live-retry]"),
    sequence: 0,
  }]));
  const storeSections = Object.values(sections);
  const lenta = sections.lenta;
  const addressInput = editor.elements.namedItem("address");
  const editorVersion = () => ["purchase_id", "revision"]
    .map((field) => editor.elements.namedItem(field).value).join("\u0000");
  let submittedQuery = "";

  function resetSection(section) {
    section.sequence += 1;
    section.items = [];
    section.state = "idle";
    section.status.textContent = "";
    section.retry.hidden = true;
    if (section.address) {
      section.address.textContent = addressInput.value.trim();
      section.address.hidden = !section.address.textContent;
    }
  }

  function resetAll() {
    submittedQuery = "";
    storeSections.forEach(resetSection);
    CatalogPairs.render(pairs, sections);
  }

  function setMode(live) {
    resetAll();
    demoPanel.hidden = live;
    livePanel.hidden = !live;
    document.getElementById(live ? "live-catalog-options" : "demo-catalog-options").append(toggle.parentElement);
    demoButton.setAttribute("aria-pressed", String(!live));
    liveButton.setAttribute("aria-pressed", String(live));
    if (live) dialog.removeAttribute("aria-describedby");
    else dialog.setAttribute("aria-describedby", "catalog-note");
    (live ? input : document.getElementById("catalog-search")).focus();
  }

  function productCard(item, store) {
    const card = document.createElement("article");
    card.dataset.productId = item.id;
    card.dataset.catalogProduct = "";
    const photo = document.createElement("div");
    photo.className = "catalog-product-photo";
    const placeholder = document.createElement("span");
    placeholder.textContent = "Нет фото";
    photo.append(placeholder);
    if (item.image) {
      const image = document.createElement("img");
      image.alt = "";
      image.loading = "lazy";
      image.referrerPolicy = "no-referrer";
      image.addEventListener("load", () => {
        photo.classList.add("has-photo");
        photo.classList.toggle("landscape-photo", image.naturalWidth > image.naturalHeight);
        placeholder.hidden = true;
      }, {once: true});
      image.addEventListener("error", () => image.remove(), {once: true});
      photo.append(image);
      image.src = item.image;
    }
    card.append(photo);
    function append(tag, text) {
      const field = document.createElement(tag);
      field.textContent = text;
      card.append(field);
    }
    append("strong", item.price || "Цена не подтверждена");
    append("h4", item.name);
    if (item.pack) append("p", item.pack);
    if (item.condition) append("p", item.condition);
    let availability = "Наличие по адресу неизвестно";
    if (store === "lenta" && item.stock != null) {
      availability = item.stock === 0 ? "Нет в наличии" : `Остаток по каталогу: ${item.stock}`;
    }
    append("p", availability);
    const select = document.createElement("button");
    select.type = "button";
    select.textContent = "Выбрать";
    select.dataset.addProduct = item.line;
    select.dataset.catalogKey = `live-${item.id}`;
    select.disabled = !item.line || store === "lenta" && item.stock === 0;
    select.setAttribute("aria-label", `Выбрать ${item.name} в ${store === "lenta" ? "Ленте" : "ВкусВилле"}`);
    const result = document.createElement("span");
    result.dataset.productAddStatus = "";
    result.setAttribute("role", "status");
    if (!item.line) result.textContent = "Добавьте название вручную.";
    card.append(select, result);
    return card;
  }

  async function searchSection(section, term) {
    resetSection(section);
    const sequence = section.sequence;
    const version = editorVersion();
    const isLenta = section.store === "lenta";
    const address = isLenta ? addressInput.value.trim() : "";
    if (isLenta && !address) {
      section.status.textContent = "Укажите московский адрес доставки в списке.";
      CatalogPairs.render(pairs, sections);
      return;
    }
    const isCurrent = () => sequence === section.sequence && dialog.open && !livePanel.hidden
      && submittedQuery === term && input.value.trim() === term && editorVersion() === version
      && (!isLenta || addressInput.value.trim() === address);
    const body = new URLSearchParams(new FormData(form));
    body.set("q", term);
    for (const field of ["purchase_id", "revision"]) {
      body.set(field, editor.elements.namedItem(field).value);
    }
    if (isLenta) body.set("address", address);
    section.status.textContent = "Ищем…";
    section.state = "pending";
    CatalogPairs.render(pairs, sections);

    try {
      const response = await fetch(section.endpoint, {method: "POST", body});
      if (!isCurrent()) return;
      if (response.status === 409) {
        section.status.textContent = "Список изменился. Откройте актуальный список и повторите поиск.";
        section.state = "error";
        CatalogPairs.render(pairs, sections);
        return;
      }
      if (response.status === 422) {
        section.status.textContent = "Лента не подтвердила магазин. Проверьте адрес доставки в списке.";
        section.state = "error";
        CatalogPairs.render(pairs, sections);
        return;
      }
      if (!response.ok) throw new Error("Запрос завершился ошибкой");
      const result = await response.json();
      if (!isCurrent()) return;
      section.items = result.items.map((item) => ({...item, node: productCard(item, section.store)}));
      section.state = "ready";
      CatalogPairs.render(pairs, sections);
      if (isLenta) {
        section.address.textContent = `Поиск по адресу: ${result.address}`;
        section.address.hidden = false;
      }
      section.status.textContent = result.items.length ? `Найдено: ${result.items.length}` : "Ничего не найдено.";
    } catch {
      if (!isCurrent()) return;
      section.status.textContent = "Не удалось загрузить каталог.";
      section.retry.hidden = false;
      section.state = "error";
      CatalogPairs.render(pairs, sections);
    }
  }

  liveButton.addEventListener("click", () => setMode(true));
  toggle.addEventListener("change", () => CatalogPairs.render(pairs, sections));
  demoButton.addEventListener("click", () => setMode(false));
  document.getElementById("catalog-open").addEventListener("click", () => {
    if (!livePanel.hidden) {
      resetAll();
      input.focus();
    }
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    submittedQuery = input.value.trim();
    if (!submittedQuery) {
      input.focus();
      return;
    }
    for (const section of storeSections) searchSection(section, submittedQuery);
  });
  for (const section of storeSections) {
    section.retry.addEventListener("click", () => searchSection(section, submittedQuery));
  }
  input.addEventListener("input", resetAll);
  editor.addEventListener("input", (event) => {
    if (event.target !== addressInput) {
      resetAll();
      return;
    }
    resetSection(lenta);
    CatalogPairs.render(pairs, sections);
    if (!dialog.open || livePanel.hidden || !submittedQuery) return;
    const sequence = lenta.sequence;
    window.setTimeout(() => {
      if (lenta.sequence === sequence) searchSection(lenta, submittedQuery);
    }, 250);
  });
  dialog.addEventListener("close", resetAll);
  window.addEventListener("pagehide", resetAll);
})();
