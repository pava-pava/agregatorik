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
  let selectedStreet = null;
  let streetHouses = null;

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
    results.removeAttribute("aria-busy");
    status.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }

  function choose(address, street) {
    reset();
    if (street || !selectedStreet || !address.startsWith(`${selectedStreet},`)) {
      selectedStreet = street ? address : null;
      streetHouses = null;
    }
    selectedValue = street ? `${address}, ` : address;
    input.value = selectedValue;
    input.dispatchEvent(new Event("input", {bubbles: true}));
    status.hidden = false;
    status.textContent = street ? "Укажите номер дома" : "Адрес выбран";
    input.focus();
    if (street) {
      selectedValue = null;
      pending = true;
      search(input.value.trim(), generation, address);
    }
  }

  function houseSuffix(value) {
    return value.toLocaleLowerCase("ru-RU").replace(/^\s*(?:дом\s+|д\.\s*)/, "")
      .replace(/корпус|корп\.?/g, "к").replace(/строение|стр\.?/g, "с")
      .replace(/[\s,.]+/g, "");
  }

  function filteredHouses(query) {
    if (!selectedStreet || streetHouses === null || !query.startsWith(`${selectedStreet},`)) return null;
    const suffix = houseSuffix(query.slice(selectedStreet.length + 1));
    return streetHouses.filter(address => address.startsWith(`${selectedStreet},`)
      && houseSuffix(address.slice(selectedStreet.length + 1)).startsWith(suffix));
  }

  function show(data) {
    results.replaceChildren();
    results.removeAttribute("aria-busy");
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

  async function search(query, request, street = null) {
    if (request !== generation || input.value.trim() !== query) return;
    status.hidden = false;
    status.textContent = street ? "Загружаем дома и корпуса…" : "Ищем адрес…";
    if (street) {
      const loading = document.createElement("p");
      loading.textContent = status.textContent;
      results.append(loading);
      results.hidden = false;
      results.setAttribute("aria-busy", "true");
      input.setAttribute("aria-expanded", "true");
    }
    try {
      const response = await fetch(group.dataset.addressSearch, {
        method: "POST",
        body: new URLSearchParams(street ? {address: query, street} : {address: query}),
        headers: {"X-CSRFToken": document.querySelector('#purchase-editor [name="csrfmiddlewaretoken"]').value},
      });
      const data = await response.json();
      if (street && response.ok && selectedStreet === street) streetHouses = data.addresses;
      if (request !== generation || input.value.trim() !== query) return;
      if (!response.ok) {
        results.replaceChildren();
        results.hidden = true;
        input.setAttribute("aria-expanded", "false");
        status.textContent = data.error || "Не удалось найти адрес.";
        return;
      }
      cached = {query, data};
      show(data);
    } catch {
      if (request === generation) {
        results.replaceChildren();
        results.hidden = true;
        input.setAttribute("aria-expanded", "false");
        status.textContent = "Не удалось найти адрес. Укажите номер дома вручную.";
      }
    } finally {
      if (request === generation) {
        pending = false;
        results.removeAttribute("aria-busy");
      }
    }
  }

  function startSearch() {
    if (input.value === selectedValue || pending || !results.hidden) return;
    reset();
    const query = input.value.trim();
    if (!/(?:[а-яё].*){3}/iu.test(query)) return;
    const houses = filteredHouses(query);
    if (houses?.length || (houses !== null && query === `${selectedStreet},`)) {
      show({addresses: houses});
      return;
    }
    if (cached?.query === query) {
      show(cached.data);
      return;
    }
    pending = true;
    const request = generation;
    timer = setTimeout(() => search(query, request, query === `${selectedStreet},` ? selectedStreet : null), 550);
  }

  input.addEventListener("input", () => {
    if (input.value === selectedValue) return;
    selectedValue = null;
    if (selectedStreet && !input.value.startsWith(`${selectedStreet},`)) {
      selectedStreet = null;
      streetHouses = null;
    }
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
    if (!options.length) return;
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
