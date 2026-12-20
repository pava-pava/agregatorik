document.querySelectorAll("[data-address-search]").forEach((group) => {
  const input = group.querySelector("input");
  const status = group.querySelector("[data-address-status]");
  const results = group.querySelector("[data-address-results]");
  let generation = 0;
  let timer;
  let pending = false;
  let active = -1;
  let selectedValue = null;
  let cached = null;
  let edited = false;

  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", results.id);
  input.setAttribute("aria-expanded", "false");

  function reset() {
    generation += 1;
    clearTimeout(timer);
    pending = false;
    active = -1;
    results.replaceChildren();
    results.hidden = true;
    status.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }

  function choose(address, street) {
    reset();
    selectedValue = street ? `${address}, ` : address;
    input.value = selectedValue;
    input.dispatchEvent(new Event("input", {bubbles: true}));
    status.hidden = false;
    status.textContent = street ? "Укажите номер дома" : "Адрес выбран";
    input.focus();
  }

  function show(data) {
    const street = Array.isArray(data.streets);
    const choices = street ? data.streets : data.addresses;
    status.hidden = false;
    status.textContent = choices.length ? (street ? "Выберите улицу" : "Выберите адрес")
      : "Адрес не найден. Уточните улицу или номер дома.";
    for (const [index, address] of choices.entries()) {
      const option = document.createElement("button");
      option.type = "button";
      option.id = `${results.id}-${index}`;
      option.tabIndex = -1;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.textContent = address;
      option.addEventListener("click", () => choose(address, street));
      results.append(option);
    }
    results.hidden = !choices.length;
    input.setAttribute("aria-expanded", String(!results.hidden));
  }

  async function search(query, request) {
    if (request !== generation || input.value.trim() !== query) return;
    status.hidden = false;
    status.textContent = "Ищем адрес…";
    try {
      const response = await fetch(group.dataset.addressSearch, {
        method: "POST",
        body: new URLSearchParams({address: query}),
        headers: {"X-CSRFToken": document.querySelector('#purchase-editor [name="csrfmiddlewaretoken"]').value},
      });
      const data = await response.json();
      if (request !== generation || input.value.trim() !== query) return;
      if (!response.ok) {
        status.textContent = data.error || "Не удалось найти адрес.";
        return;
      }
      cached = {query, data};
      show(data);
    } catch {
      if (request === generation) status.textContent = "Не удалось найти адрес. Измените запрос и попробуйте снова.";
    } finally {
      if (request === generation) pending = false;
    }
  }

  function startSearch() {
    if (input.value === selectedValue || pending || !results.hidden) return;
    reset();
    const query = input.value.trim();
    if (!/(?:[а-яё].*){3}/iu.test(query)) return;
    if (cached?.query === query) {
      show(cached.data);
      return;
    }
    pending = true;
    const request = generation;
    timer = setTimeout(() => search(query, request), 550);
  }

  input.addEventListener("input", () => {
    if (input.value === selectedValue) return;
    selectedValue = null;
    edited = true;
    reset();
    startSearch();
  });
  input.addEventListener("focus", () => { if (edited) startSearch(); });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && (pending || !results.hidden)) {
      event.preventDefault();
      event.stopPropagation();
      reset();
      return;
    }
    if (results.hidden && event.key === "ArrowDown") {
      startSearch();
      if (pending) event.preventDefault();
    }
    if (results.hidden) return;
    const options = [...results.querySelectorAll('[role="option"]')];
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (active < 0) active = event.key === "ArrowDown" ? 0 : options.length - 1;
      else active = (active + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
      options.forEach((option, index) => option.setAttribute("aria-selected", String(index === active)));
      input.setAttribute("aria-activedescendant", options[active].id);
      options[active].scrollIntoView({block: "nearest"});
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (active >= 0) options[active].click();
    }
  });

  function dismiss() {
    if (pending || !results.hidden) reset();
  }
  group.addEventListener("focusout", (event) => {
    if (event.relatedTarget && event.relatedTarget !== input && !results.contains(event.relatedTarget)) dismiss();
  });
  document.addEventListener("pointerdown", (event) => {
    if (!group.contains(event.target)) dismiss();
  });
});
