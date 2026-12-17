(() => {
  const forms = [...document.querySelectorAll("[data-live-refresh]")];
  if (!forms.length) return;
  const original = new URL(location.href);
  const inFlight = new Set();
  let generation = 0;
  const columns = (root, store) => [...root.querySelectorAll(`td[headers$=" store-${store}"]`)];

  async function comparisonDocument(response) {
    const url = new URL(response.url);
    if (!response.ok || url.origin !== original.origin || url.pathname !== original.pathname
        || !response.headers.get("content-type")?.startsWith("text/html")) {
      throw new Error("Comparison unavailable");
    }
    return new DOMParser().parseFromString(await response.text(), "text/html");
  }

  function applyStore(form, fresh) {
    const store = form.dataset.liveRefresh;
    const freshForm = fresh.getElementById(form.id);
    const side = store === "lenta" ? "left" : "right";
    const basketId = `basket-action-${side}`;
    const currentBasket = document.getElementById(basketId)?.parentElement;
    const freshBasket = fresh.getElementById(basketId)?.parentElement;
    const currentCells = columns(document, store);
    const freshCells = new Map(columns(fresh, store).map(cell => [cell.getAttribute("headers"), cell]));
    const header = fresh.getElementById(`store-${store}`);
    if (!freshForm || freshForm.elements.revision.value !== form.elements.revision.value
        || !currentBasket || !freshBasket || !header || freshCells.size !== currentCells.length
        || currentCells.some(cell => !freshCells.has(cell.getAttribute("headers")))) {
      throw new Error("Comparison changed");
    }
    form.dataset.liveState = freshForm.dataset.liveState;
    form.querySelector("[role=status]").textContent = freshForm.querySelector("[role=status]").textContent;
    document.getElementById(header.id).replaceChildren(...header.childNodes);
    for (const cell of currentCells) {
      const replacement = freshCells.get(cell.getAttribute("headers"));
      cell.replaceChildren(...replacement.childNodes);
    }
    freshBasket.open = currentBasket.open;
    currentBasket.replaceWith(freshBasket);
    document.dispatchEvent(new CustomEvent("live-comparison-updated", {detail: [...currentCells, freshBasket]}));
  }

  async function updateCommon(version) {
    try {
      const fresh = await comparisonDocument(await fetch(original));
      if (version !== generation) return;
      const common = fresh.querySelector(".common-summary");
      if (common) document.querySelector(".common-summary").replaceChildren(...common.childNodes);
    } catch { /* The individual store results remain available. */ }
  }

  async function refresh(form, first = false) {
    if (inFlight.has(form)) return;
    const body = new FormData(form);
    if (first) body.set("first", "1");
    const status = form.querySelector("[role=status]");
    const store = form.dataset.liveRefresh;
    const submit = form.querySelector("button");
    const cells = columns(document, store);
    const waiting = cells.flatMap(cell => [...cell.querySelectorAll("[data-live-waiting]")]);
    waiting.forEach(label => label.textContent = "Идёт проверка…");
    status.textContent = "Идёт проверка…";
    submit.disabled = true;
    inFlight.add(form);
    generation += 1;
    try {
      const response = await fetch(form.action, {method: "POST", body});
      applyStore(form, await comparisonDocument(response));
    } catch {
      waiting.forEach(label => label.textContent = "Результат не получен");
      status.textContent = "Не удалось обновить выдачу. Повторите проверку.";
    } finally {
      inFlight.delete(form);
      submit.disabled = false;
      if (!inFlight.size) updateCommon(generation);
    }
  }

  for (const form of forms) {
    form.addEventListener("submit", event => {
      event.preventDefault();
      refresh(form);
    });
  }
  forms.filter(form => form.dataset.liveState === "idle").forEach(form => refresh(form, true));
})();
