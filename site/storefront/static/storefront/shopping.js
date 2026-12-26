const addLine = document.getElementById("add-line");
const list = document.getElementById("text");
const addressDialog = document.getElementById("address-book");
const deleteDialog = document.getElementById("delete-address-confirm");
const catalogDialog = document.getElementById("catalog-dialog");
const catalogSearch = document.getElementById("catalog-search");
const catalogStores = [...document.querySelectorAll("[data-catalog-store]")];
const demoPairs = document.getElementById("demo-catalog-pairs");
const demoResults = Object.fromEntries(catalogStores.map((section) => [section.dataset.catalogStore, {
  state: "idle",
  items: [],
  products: [...section.querySelectorAll("[data-catalog-product]")].map((node) => ({
    node, name: node.dataset.name, pack: node.dataset.pack,
  })),
}]));
const purchaseEditor = document.getElementById("purchase-editor");
const catalogChoices = [...document.querySelectorAll("[data-saved-catalog-choice]")].map(input => {
  const [index, store, key] = input.dataset.savedCatalogChoice.split(":");
  return {index: Number(index), line: input.dataset.savedCatalogLine, store, key};
});
let catalogCategory = "all";
let catalogRequest = 0;
const searchText = (value) => value.toLocaleLowerCase("ru-RU").replace(/ё/g, "е").trim();
const listLines = () => list.value.split(/[\r\n\v\f\x1c-\x1e\x85\u2028\u2029;]+|(?<!\d),|,(?!\d)/).map((line) => line.trim()).filter(Boolean);
const address = document.getElementById("address");
const savedEditorValues = {
  text: purchaseEditor?.dataset.savedText?.replace(/\r\n?/g, "\n") ?? list?.value,
  address: purchaseEditor?.dataset.savedAddress ?? address?.value,
};
const itemList = document.getElementById("home-list");
const itemTemplate = document.getElementById("home-item");
const textEditor = document.getElementById("home-text-editor");
const pasteButton = document.getElementById("home-paste");
const emptyList = document.getElementById("home-empty-list");
const loadSample = document.getElementById("home-load-sample");
const itemCount = document.getElementById("home-list-count");
const listStatus = document.getElementById("home-list-status");
const catalogOpen = document.getElementById("catalog-open");
const itemPhotos = new Map([
  ["молоко", "milk-liter"], ["яйца", "eggs"], ["бананы", "bananas"], ["хлеб", "bread"], ["гречка", "buckwheat"],
]);

function itemQuantity(line) {
  const match = /^(.*?\S)\s+(\d+(?:[.,]\d{1,3})?)\s*(кг|г|гр|л|мл|шт|уп)\.?$/iu.exec(line);
  if (!match) return null;
  const [, name, raw, unit] = match;
  const amount = Number(raw.replace(",", "."));
  const bulk = /^(кг|л)$/iu.test(unit);
  const small = /^(г|гр|мл)$/iu.test(unit);
  const limit = small ? 100000 : 100;
  if (amount <= 0 || amount > limit || (!bulk && !Number.isInteger(amount))) return null;
  const step = bulk ? .1 : 1;
  return {name, unit, raw, amount, step, limit};
}

function renderItems() {
  const entries = listLines();
  itemCount.textContent = entries.length;
  itemCount.hidden = !entries.length;
  itemList.hidden = !textEditor.hidden || !entries.length;
  emptyList.hidden = !textEditor.hidden || Boolean(entries.length);
  if (itemList.hidden) return;
  itemList.replaceChildren(...entries.map((line, index) => {
    const item = itemTemplate.content.firstElementChild.cloneNode(true);
    const quantity = itemQuantity(line);
    const name = quantity?.name ?? line;
    item.dataset.index = index;
    item.querySelector(".home-item-name").textContent = name;
    const photo = item.querySelector(".home-item-photo");
    const photoId = itemPhotos.get(searchText(name).split(/\s+/)[0]);
    if (photoId) photo.classList.add("catalog-product-image", `catalog-product-image--${photoId}`);
    else photo.textContent = [...name][0].toLocaleUpperCase("ru-RU");
    const buttonLabels = {edit: "Изменить", remove: "Удалить", less: "Уменьшить количество", more: "Увеличить количество"};
    for (const button of item.querySelectorAll("button")) {
      button.setAttribute("aria-label", `${buttonLabels[button.dataset.itemAction]} · ${line}`);
    }
    if (quantity) {
      item.querySelector(".home-item-amount").textContent = `${quantity.raw} ${quantity.unit}`;
      item.querySelector('[data-item-action="less"]').disabled = quantity.amount <= quantity.step;
      item.querySelector('[data-item-action="more"]').disabled = quantity.amount + quantity.step > quantity.limit;
    } else {
      item.querySelector(".home-stepper").hidden = true;
    }
    return item;
  }));
}

function showTextEditor(show) {
  textEditor.hidden = !show;
  pasteButton.setAttribute("aria-expanded", String(show));
  pasteButton.textContent = show ? "Готово" : "Вставить список";
  renderItems();
  if (show) list.focus();
}

function changeList(value) {
  list.value = value;
  renderItems();
}

if (itemList) {
  catalogOpen.hidden = false;
  pasteButton.hidden = false;
  showTextEditor(textEditor.hasAttribute("data-invalid"));
  list.addEventListener("input", renderItems);
  pasteButton.addEventListener("click", () => showTextEditor(textEditor.hidden));
  document.querySelectorAll("[data-edit-list]").forEach((link) => link.addEventListener("click", (event) => {
    event.preventDefault();
    showTextEditor(true);
  }));
  loadSample.addEventListener("click", () => {
    catalogChoices.length = 0;
    changeList(loadSample.value);
    listStatus.textContent = "Пример добавлен в список.";
    itemList.querySelector("button")?.focus();
  });
  itemList.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-item-action]");
    if (!button) return;
    const index = Number(button.closest(".home-item").dataset.index);
    const entries = listLines();
    const line = entries[index];
    const action = button.dataset.itemAction;
    if (action === "edit") {
      let end = 0;
      for (const entry of entries.slice(0, index + 1)) end = list.value.indexOf(entry, end) + entry.length;
      showTextEditor(true);
      list.setSelectionRange(end - line.length, end);
      return;
    }

    if (action === "remove") {
      const current = entries.map(searchText);
      for (let i = catalogChoices.length - 1; i >= 0; i--) {
        const choice = catalogChoices[i];
        const chosen = searchText(choice.line);
        const match = current.indexOf(chosen);
        const position = current[choice.index] === chosen ? choice.index : match;
        if (match < 0 || position === index) catalogChoices.splice(i, 1);
        else if (position > index) choice.index = position - 1;
      }
      entries.splice(index, 1);
      listStatus.textContent = `Удалено: ${line}.`;
    } else {
      const quantity = itemQuantity(line);
      const delta = action === "more" ? quantity.step : -quantity.step;
      const amount = Number((quantity.amount + delta).toFixed(3));
      entries[index] = `${quantity.name} ${String(amount).replace(".", ",")} ${quantity.unit}`;
      if (entries.join("\n").length > list.maxLength) {
        listStatus.textContent = "Список достиг предельной длины 4000 символов.";
        return;
      }
      listStatus.textContent = entries[index];
    }
    changeList(entries.join("\n"));
    const nextItem = itemList.children[Math.min(index, itemList.children.length - 1)];
    const nextButton = action !== "remove" && nextItem?.querySelector(`[data-item-action="${action}"]:enabled`);
    (nextButton || nextItem?.querySelector("button") || catalogOpen).focus();
  });
}

document.querySelectorAll(".line-form").forEach((form) => form.addEventListener("submit", (event) => {
  if ((list?.value !== savedEditorValues.text || address?.value !== savedEditorValues.address)
      && !window.confirm("В общем редакторе есть несохранённые изменения списка или адреса. Они будут потеряны при сохранении позиции. Продолжить?")) {
    event.preventDefault();
  }
}));

document.getElementById("address-book-button")?.addEventListener("click", () => addressDialog?.showModal());
document.getElementById("address-book-open")?.addEventListener("click", (event) => { if (addressDialog?.showModal) { event.preventDefault(); addressDialog.showModal(); } });
document.getElementById("address-book-close")?.addEventListener("click", () => addressDialog?.close());

function searchCatalogStore(section, request, retry = false) {
  const store = section.dataset.catalogStore;
  const status = section.querySelector("[data-catalog-status]");
  const retryButton = section.querySelector("[data-catalog-retry]");
  const result = demoResults[store];
  const query = searchText(catalogSearch.value);
  const category = catalogCategory;
  status.textContent = "Ищем…";
  retryButton.hidden = true;
  result.state = "pending";
  result.items = [];
  CatalogPairs.render(demoPairs, demoResults);

  window.setTimeout(() => {
    if (request !== catalogRequest) return;
    if (query === "сбой" && store === "lenta" && !retry) {
      status.textContent = "Не удалось загрузить товары.";
      retryButton.hidden = false;
      result.state = "error";
      CatalogPairs.render(demoPairs, demoResults);
      return;
    }
    const terms = (query === "сбой" ? "молоко" : query).split(/\s+/).filter(Boolean);
    result.items = result.products.filter(({node}) => (category === "all" || node.dataset.category === category)
      && terms.every((term) => searchText(node.dataset.search).includes(term)));
    for (const {node} of result.items) node.hidden = false;
    result.state = "ready";
    const count = result.items.length;
    status.textContent = count ? `Найдено: ${count}` : "Ничего не найдено.";
    CatalogPairs.render(demoPairs, demoResults);
  }, store === "lenta" ? 350 : 150);
}

function refreshCatalog() {
  const request = ++catalogRequest;
  for (const section of catalogStores) searchCatalogStore(section, request);
}
document.getElementById("catalog-pair-toggle")?.addEventListener("change", () => CatalogPairs.render(demoPairs, demoResults));

catalogOpen?.addEventListener("click", () => {
  catalogDialog.showModal();
  catalogSearch.focus();
  refreshCatalog();
});
document.getElementById("catalog-close")?.addEventListener("click", () => catalogDialog.close());
catalogSearch?.addEventListener("input", refreshCatalog);
for (const section of catalogStores) {
  section.querySelector("[data-catalog-retry]").addEventListener("click", () => {
    searchCatalogStore(section, catalogRequest, true);
  });
}
document.querySelectorAll("[data-catalog-category]").forEach((button) => button.addEventListener("click", () => {
  catalogCategory = button.dataset.catalogCategory;
  document.querySelectorAll("[data-catalog-category]").forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
  refreshCatalog();
}));

catalogDialog.addEventListener("click", (event) => {
  const button = event.target.closest("[data-add-product]");
  if (!button) return;
  const status = button.closest("[data-catalog-product]").querySelector("[data-product-add-status]");
  const line = button.dataset.addProduct;
  const store = button.closest("[data-pair-store]").dataset.pairStore;
  const entries = listLines();
  let index = entries.findIndex((entry) => searchText(entry) === searchText(line));
  if (index < 0) {
    if (entries.length >= 15) {
      status.textContent = "В списке уже 15 продуктов. Удалите строку, прежде чем добавлять ещё.";
      return;
    }
    const addition = `${list.value ? (list.value.endsWith("\n") ? "" : "\n") : ""}${line}`;
    if (list.value.length + addition.length > list.maxLength) {
      status.textContent = "Список достиг предельной длины 4000 символов.";
      return;
    }
    changeList(list.value + addition);
    index = entries.length;
  }
  const key = button.dataset.catalogKey;
  const live = key.startsWith("live-");
  const previous = catalogChoices.findIndex((choice) => choice.index === index && choice.store === store
    && choice.line === line && choice.key.startsWith("live-") === live);
  const choice = {index, line, store, key};
  if (previous < 0) catalogChoices.push(choice);
  else catalogChoices[previous] = choice;
  status.textContent = live ? "Добавлено в список." : "Выбрано для сравнения.";
});

purchaseEditor?.addEventListener("formdata", ({formData}) => {
  const entries = listLines().map(searchText);
  for (const {index, line, store, key} of catalogChoices) {
    const chosen = searchText(line);
    const currentIndex = entries.indexOf(chosen);
    if (entries[index] === chosen || (currentIndex >= 0 && currentIndex === entries.lastIndexOf(chosen))) {
      formData.append("catalog_choice", `${entries[index] === chosen ? index : currentIndex}:${store}:${key}`);
    }
  }
});
document.querySelectorAll("[data-delete-address]").forEach((button) => button.addEventListener("click", () => {
  document.getElementById("delete-address-label").textContent = button.dataset.deleteLabel;
  document.getElementById("delete-address-confirm-submit").value = button.dataset.deleteAddress;
  deleteDialog?.showModal();
}));
document.getElementById("delete-address-confirm-cancel")?.addEventListener("click", () => deleteDialog?.close());
const outside = (event, dialog) => {
  const rect = dialog.getBoundingClientRect();
  return event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom;
};
document.querySelectorAll("dialog[data-dismiss-on-backdrop]").forEach((dialog) => {
  let pressedOutside = false;
  dialog.addEventListener("pointerdown", (event) => {
    pressedOutside = event.isPrimary && (event.pointerType !== "mouse" || event.button === 0) && outside(event, dialog);
  });
  dialog.addEventListener("pointercancel", () => { pressedOutside = false; });
  dialog.addEventListener("click", (event) => {
    const dismiss = pressedOutside && event.detail > 0 && event.target === dialog && outside(event, dialog);
    pressedOutside = false;
    if (!dismiss) return;
    event.preventDefault();
    event.stopPropagation();
    dialog.close();
  });
});
document.querySelectorAll(".address-rename input").forEach((input) => input.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.isComposing) return;
  const submit = input.closest(".address-rename")?.querySelector('button[name="rename_address"]');
  if (submit && input.form) {
    event.preventDefault();
    input.form.requestSubmit(submit);
  }
}));
if (addressDialog?.dataset.error === "true") addressDialog.showModal();
const addressScrollKey = "agregatorik-address-scroll";
document.getElementById("purchase-editor")?.addEventListener("submit", (event) => {
  if (!event.submitter?.closest("#address-book")) return;
  try { sessionStorage.setItem(addressScrollKey, String(window.scrollY)); } catch { /* Storage can be disabled. */ }
});
window.addEventListener("pageshow", () => {
  let saved;
  try {
    saved = sessionStorage.getItem(addressScrollKey);
    sessionStorage.removeItem(addressScrollKey);
  } catch { return; }
  if (!saved) return;
  if (location.hash) return;
  try {
    const y = Number(saved);
    if (!Number.isFinite(y)) return;
    requestAnimationFrame(() => requestAnimationFrame(() => window.scrollTo(0, y)));
  } catch { /* Ignore a malformed one-shot position. */ }
}, {once: true});
if (addLine && list) {
  addLine.hidden = false;
  addLine.addEventListener("click", () => {
    if (list.value && !list.value.endsWith("\n") && list.value.length < list.maxLength) {
      list.value += "\n";
    }
    list.focus();
    list.setSelectionRange(list.value.length, list.value.length);
  });
}
