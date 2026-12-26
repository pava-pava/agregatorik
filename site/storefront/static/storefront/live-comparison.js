(() => {
  const forms = [...document.querySelectorAll("[data-live-refresh]")];
  const original = new URL(location.href);
  const refreshAll = document.getElementById("refresh-live-all");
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

  function cellComposition(cell) {
    const cards = [...cell.querySelectorAll(".offer-card")].map(card => [
      card.querySelector('input[name="expected_product_id"], input[name="product_id"]')?.value,
      card.querySelector('input[name="quantity"]')?.defaultValue,
      card.querySelector(".offer-card-title")?.textContent,
      card.querySelector(".offer-card-price")?.textContent,
      card.querySelector(".offer-price-basis")?.textContent,
      card.querySelector(".offer-card-facts")?.textContent,
      ...[...card.querySelectorAll(".offer-card-pack")].map(item => item.textContent),
    ]);
    return JSON.stringify([cards, cell.querySelector(":scope > .missing")?.textContent,
      Boolean(cell.querySelector("form.quantity-restore")),
      [...cell.querySelectorAll('[role="alert"]')].map(message => message.textContent)]);
  }

  function quantityIdentity(input, occurrences) {
    const form = input.closest("form");
    const productId = form?.elements.product_id?.value || form?.elements.expected_product_id?.value;
    if (!productId) return "";
    const unit = input.closest(".quantity-stepper-value")?.querySelector("small")?.textContent.trim() || "";
    const base = JSON.stringify([productId, unit]);
    const occurrence = occurrences.get(base) || 0;
    occurrences.set(base, occurrence + 1);
    return `${base}:${occurrence}`;
  }

  function dirtyQuantityDrafts(cell) {
    const occurrences = new Map();
    return new Map([...cell.querySelectorAll('input[name="quantity"]')]
      .map(input => [quantityIdentity(input, occurrences), input])
      .filter(([identity, input]) => identity && input.value !== input.defaultValue)
      .map(([identity, input]) => [identity, input.value]));
  }

  function restoreQuantityDrafts(cell, drafts) {
    const occurrences = new Map();
    for (const input of cell.querySelectorAll('input[name="quantity"]')) {
      const identity = quantityIdentity(input, occurrences);
      if (drafts.has(identity)) input.value = drafts.get(identity);
    }
  }

  function updateCosts(fresh, side) {
    const costsId = `costs-${side}`;
    const currentCosts = document.getElementById(costsId);
    const freshCosts = fresh.getElementById(costsId);
    const costSelector = "input[name=fee], input[name^=cashback_]";
    const activeCostId = currentCosts?.contains(document.activeElement) ? document.activeElement.id : "";
    const feeDrafts = new Map([...(currentCosts?.querySelectorAll(costSelector) || [])]
      .filter(input => input.value !== input.defaultValue).map(input => [input.id, input.value]));
    if (!currentCosts || !freshCosts) throw new Error("Missing cost comparison");
    currentCosts.replaceWith(freshCosts);
    for (const input of freshCosts.querySelectorAll(costSelector)) {
      if (feeDrafts.has(input.id)) input.value = feeDrafts.get(input.id);
    }
    if (activeCostId) freshCosts.querySelector(`#${activeCostId}`)?.focus({preventScroll: true});
  }

  function applyStore(form, fresh, onlyLine = "", changedStore = "") {
    const store = form.dataset.liveRefresh;
    const freshForm = fresh.getElementById(form.id);
    const side = store === "lenta" ? "left" : "right";
    const basketId = `basket-action-${side}`;
    const currentBasket = document.getElementById(basketId)?.parentElement;
    const freshBasket = fresh.getElementById(basketId)?.parentElement;
    const activeBasketControl = currentBasket?.contains(document.activeElement) ? document.activeElement : null;
    const activeBasketControlId = activeBasketControl?.id;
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
    const updatedCells = [];
    for (const cell of currentCells) {
      const replacement = freshCells.get(cell.getAttribute("headers"));
      if (onlyLine && (store !== changedStore || !cell.getAttribute("headers").startsWith(`${onlyLine} `))
          && cellComposition(cell) === cellComposition(replacement)) {
        const requestId = replacement.querySelector('input[name="request_id"]')?.value;
        const oldRequestId = cell.querySelector('input[name="request_id"]')?.value;
        if (requestId && requestId !== oldRequestId) {
          cell.querySelectorAll('input[name="request_id"]').forEach(input => { input.value = requestId; });
          cell.querySelectorAll('[data-substitute-dialog]').forEach(dialog => {
            dialog.dispatchEvent(new Event("analog-search-invalidated"));
          });
        }
        continue;
      }
      if (onlyLine) {
        const information = cell.querySelector(".offer-information");
        const nextInformation = replacement.querySelector(".offer-information");
        const photo = information?.querySelector(".offer-card-photo");
        const nextPhoto = nextInformation?.querySelector(".offer-card-photo");
        if (information && nextInformation) nextInformation.open = information.open;
        if (photo && nextPhoto && photo.querySelector("img")?.getAttribute("src")
            === nextPhoto.querySelector("img")?.getAttribute("src")) nextPhoto.replaceWith(photo);
      }
      const quantityDrafts = changedStore && changedStore !== "all" && store !== changedStore
        ? dirtyQuantityDrafts(cell) : null;
      cell.replaceChildren(...replacement.childNodes);
      if (quantityDrafts?.size) restoreQuantityDrafts(cell, quantityDrafts);
      updatedCells.push(cell);
    }
    freshBasket.open = currentBasket.open;
    currentBasket.replaceWith(freshBasket);
    updateCosts(fresh, side);
    if (activeBasketControlId) freshBasket.querySelector(`#${activeBasketControlId}`)?.focus({preventScroll: true});
    document.dispatchEvent(new CustomEvent("live-comparison-updated", {detail: [...updatedCells, freshBasket]}));
  }

  function syncCommonQuantities(fresh) {
    for (const heading of document.querySelectorAll(".product-heading th")) {
      const current = heading.querySelector(".quantity-editor");
      const next = fresh.getElementById(heading.id)?.querySelector(".quantity-editor");
      if (current && next && current.querySelector('input[name="quantity"]').defaultValue
          !== next.querySelector('input[name="quantity"]').defaultValue) {
        current.replaceWith(next);
      }
    }
  }

  async function updateCommon(version) {
    try {
      const fresh = await comparisonDocument(await fetch(original));
      if (version !== generation) return;
      syncCommonQuantities(fresh);
      const common = fresh.querySelector(".common-summary");
      if (common) document.querySelector(".common-summary").replaceChildren(...common.childNodes);
    } catch { /* The individual store results remain available. */ }
  }

  async function refresh(form, first = false) {
    if (inFlight.has(form) || changingQuantity) return;
    const body = new FormData(form);
    if (first) body.set("first", "1");
    const status = form.querySelector("[role=status]");
    const store = form.dataset.liveRefresh;
    const cells = columns(document, store);
    const waiting = cells.flatMap(cell => [...cell.querySelectorAll("[data-live-waiting]")]);
    waiting.forEach(label => label.textContent = "Идёт проверка…");
    status.textContent = "Идёт проверка…";
    inFlight.add(form);
    if (refreshAll) refreshAll.disabled = true;
    generation += 1;
    try {
      const response = await fetch(form.getAttribute("action"), {method: "POST", body});
      applyStore(form, await comparisonDocument(response));
    } catch {
      waiting.forEach(label => label.textContent = "Результат не получен");
      status.textContent = "Не удалось обновить выдачу. Повторите проверку.";
    } finally {
      inFlight.delete(form);
      if (refreshAll) refreshAll.disabled = inFlight.size > 0 || changingQuantity;
      if (!inFlight.size) updateCommon(generation);
    }
  }

  let changingQuantity = false;
  document.addEventListener("submit", async event => {
    const form = event.target;
    const analog = forms.length > 0 && form.matches('form[action$="/live/choose/"]');
    if (!analog && !form.matches(".quantity-form, .quantity-restore")) return;
    const lineId = form.elements.line_id?.value;
    const group = form.closest(".product-group") || (lineId && document.getElementById(`product-${lineId}`)?.closest(".product-group"));
    if (!group) return;
    event.preventDefault();
    const focused = form.contains(document.activeElement) ? document.activeElement : null;
    const heading = group.querySelector(".product-heading th");
    const store = form.elements.store.value;
    const cell = store === "all" ? heading : columns(group, store)[0];
    function showError(text, parent = cell) {
      parent.querySelector("[data-inline-error]")?.remove();
      const status = document.createElement("p");
      status.dataset.inlineError = "";
      status.setAttribute("role", "alert");
      status.textContent = text;
      parent.append(status);
    }
    if (changingQuantity || inFlight.size) {
      showError("Дождитесь окончания проверки и повторите.", form);
      return;
    }
    changingQuantity = true;
    if (refreshAll) refreshAll.disabled = true;
    generation += 1;
    const body = new FormData(form, event.submitter || undefined);
    const productId = body.get("product_id");
    const focusName = focused?.name;
    const focusValue = focused?.value;
    const locked = [...document.querySelectorAll('.quantity-form button, .quantity-form input[name="quantity"], .quantity-restore button, [data-substitute-open], form[action$="/live/choose/"] button')]
      .filter(control => !control.disabled);
    locked.forEach(control => { control.disabled = true; });
    const dialog = analog ? form.closest("dialog") : null;
    dialog?.close();
    form.setAttribute("aria-busy", "true");
    try {
      const fresh = await comparisonDocument(await fetch(form.getAttribute("action"), {method: "POST", body}));
      const freshHeading = fresh.getElementById(heading.id);
      if (!freshHeading) throw new Error("Missing row");
      if (store === "all" || !forms.length) {
        heading.replaceChildren(...freshHeading.childNodes);
        if (heading.querySelector(".quantity-editor .form-error")) return;
      }
      if (forms.length) {
        for (const refreshForm of forms) {
          if (store === "all") refreshForm.elements.revision.value = fresh.getElementById(refreshForm.id).elements.revision.value;
          applyStore(refreshForm, fresh, heading.id, store);
        }
      } else {
        const freshCell = freshHeading.closest(".product-group");
        for (const name of ["lenta", "vv"]) {
          if (store !== "all" && store !== name) continue;
          const current = columns(group, name)[0];
          current.replaceChildren(...columns(freshCell, name)[0].childNodes);
          const header = document.querySelector(`#store-${name}`);
          header.replaceChildren(...fresh.querySelector(`#store-${name}`).childNodes);
        }
        for (const side of ["left", "right"]) updateCosts(fresh, side);
        document.querySelector(".basket-composition").replaceChildren(...fresh.querySelector(".basket-composition").childNodes);
        document.dispatchEvent(new CustomEvent("live-comparison-updated", {detail: [group, document.querySelector(".basket-composition")]}));
      }
      if (store === "all") {
        const revision = heading.querySelector('input[name="revision"]').value;
        document.querySelectorAll('input[name="revision"]').forEach(input => { input.value = revision; });
        const snapshot = fresh.querySelector('input[name="snapshot"]')?.value;
        if (snapshot) document.querySelectorAll('input[name="snapshot"]').forEach(input => { input.value = snapshot; });
      }
      syncCommonQuantities(fresh);
      document.querySelector(".common-summary").replaceChildren(...fresh.querySelector(".common-summary").childNodes);
    } catch {
      showError(analog ? "Не удалось изменить состав. Обновите сравнение и повторите."
                       : "Не удалось обновить количество. Обновите сравнение и повторите.");
    } finally {
      changingQuantity = false;
      if (refreshAll) refreshAll.disabled = inFlight.size > 0;
      form.removeAttribute("aria-busy");
      locked.forEach(control => { if (control.isConnected) control.disabled = false; });
      const restoreFocus = focused && (document.activeElement === document.body
        || document.activeElement === document.documentElement || document.activeElement === focused);
      if (restoreFocus && analog) {
        cell.querySelector("[data-substitute-open]")?.focus({preventScroll: true});
      } else if (restoreFocus) {
        const candidates = [...cell.querySelectorAll("form.quantity-form, form.quantity-restore")]
          .filter(candidate => candidate.elements.store?.value === store);
        const replacement = candidates.find(candidate => (candidate.elements.product_id?.value || null) === productId) || candidates[0];
        const control = replacement?.querySelector(focusName === "quantity" ? 'input[name="quantity"]'
          : focusName === "step" ? `button[name="step"][value="${focusValue}"]:enabled` : 'input[name="quantity"]');
        const fallback = replacement?.querySelector('input[name="quantity"]:enabled, button[name="step"]:enabled');
        (control && !control.disabled ? control : fallback)?.focus({preventScroll: true});
      }
      forms.filter(item => item.dataset.liveState === "idle").forEach(item => refresh(item, true));
    }
  });

  refreshAll?.addEventListener("click", () => forms.forEach(form => refresh(form)));
  for (const form of forms) {
    form.addEventListener("submit", event => {
      event.preventDefault();
      refresh(form);
    });
  }
  forms.filter(form => form.dataset.liveState === "idle").forEach(form => refresh(form, true));
})();
