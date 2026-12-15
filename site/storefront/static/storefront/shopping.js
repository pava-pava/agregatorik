const addLine = document.getElementById("add-line");
const list = document.getElementById("text");
const addressDialog = document.getElementById("address-book");
document.getElementById("address-book-button")?.addEventListener("click", () => addressDialog?.showModal());
document.getElementById("address-book-open")?.addEventListener("click", (event) => { if (addressDialog?.showModal) { event.preventDefault(); addressDialog.showModal(); } });
document.getElementById("address-book-close")?.addEventListener("click", () => addressDialog?.close());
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
