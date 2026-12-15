const addLine = document.getElementById("add-line");
const list = document.getElementById("text");
const addressDialog = document.getElementById("address-book");
const deleteDialog = document.getElementById("delete-address-confirm");
const catalogDialog = document.getElementById("catalog-dialog");
const catalogSearch = document.getElementById("catalog-search");
const catalogProducts = [...document.querySelectorAll("[data-catalog-product]")];
let catalogCategory = "all";
document.getElementById("address-book-button")?.addEventListener("click", () => addressDialog?.showModal());
document.getElementById("address-book-open")?.addEventListener("click", (event) => { if (addressDialog?.showModal) { event.preventDefault(); addressDialog.showModal(); } });
document.getElementById("address-book-close")?.addEventListener("click", () => addressDialog?.close());
document.getElementById("catalog-open")?.addEventListener("click", () => {
  catalogDialog?.showModal();
  catalogSearch?.focus();
});
document.getElementById("catalog-close")?.addEventListener("click", () => catalogDialog?.close());
const refreshCatalog = () => {
  const query = (catalogSearch?.value || "").toLocaleLowerCase("ru-RU").replace(/ё/g, "е").trim().split(/\s+/).filter(Boolean);
  let count = 0;
  for (const product of catalogProducts) {
    const searchText = product.dataset.search.toLocaleLowerCase("ru-RU").replace(/ё/g, "е");
    const matches = (catalogCategory === "all" || product.dataset.category === catalogCategory)
      && query.every((term) => searchText.includes(term));
    product.hidden = !matches;
    if (matches) count += 1;
  }
  document.getElementById("catalog-count").textContent = `Найдено: ${count}`;
  document.getElementById("catalog-empty").hidden = count !== 0;
};
catalogSearch?.addEventListener("input", refreshCatalog);
document.querySelectorAll("[data-catalog-category]").forEach((button) => button.addEventListener("click", () => {
  catalogCategory = button.dataset.catalogCategory;
  document.querySelectorAll("[data-catalog-category]").forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
  refreshCatalog();
}));
document.querySelectorAll("[data-add-product]").forEach((button) => button.addEventListener("click", () => {
  const status = button.closest("[data-catalog-product]").querySelector("[data-product-add-status]");
  const line = button.dataset.addProduct;
  const entries = list.value.replace(/(\d),(?=\d)/g, "$1.").split(/[\n;,]+/).map((item) => item.trim()).filter(Boolean);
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
  status.textContent = `Добавили: ${line}`;
}));
refreshCatalog();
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
