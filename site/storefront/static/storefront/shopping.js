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

document.getElementById("catalog-open")?.addEventListener("click", () => {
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
    list.value += addition;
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
