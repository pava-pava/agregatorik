document.querySelectorAll("[data-address-search]").forEach((group) => {
  const input = group.querySelector("input");
  const status = group.querySelector("[data-address-status]");
  const results = group.querySelector("[data-address-results]");
  const validation = group.querySelector("[data-address-validation-error]");
  let generation = 0;
  let timer;
  let pending = false;
  let active = -1;
  let selectedValue = null;
  let cached = null;
  let edited = false;
  let selectedStreet = null;
  let streetHouses = null;
  let streetGeneration = 0;
  let wantsSuggestions = false;

  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", results.id);
  input.setAttribute("aria-expanded", "false");

  function clearValidation() {
    if (validation) {
      validation.hidden = true;
      input.removeAttribute("aria-invalid");
    }
  }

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
    wantsSuggestions = false;
    if (street || !selectedStreet || !address.startsWith(`${selectedStreet},`)) {
      streetGeneration += 1;
      selectedStreet = street ? address : null;
      streetHouses = null;
    }
    selectedValue = street ? `${address}, ` : address;
    input.value = selectedValue;
    clearValidation();
    input.dispatchEvent(new Event("input", {bubbles: true}));
    status.hidden = false;
    status.textContent = street ? "Укажите номер дома" : "Адрес выбран";
    input.focus();
    if (street) {
      selectedValue = null;
      wantsSuggestions = true;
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
    const activeLabel = [...results.querySelectorAll('[role="option"]')][active]?.textContent;
    results.replaceChildren();
    results.removeAttribute("aria-busy");
    const street = Array.isArray(data.streets);
    const choices = street ? data.streets : data.addresses;
    active = activeLabel ? choices.indexOf(activeLabel) : -1;
    input.removeAttribute("aria-activedescendant");
    status.hidden = false;
    status.textContent = choices.length ? (street ? "Выберите улицу" : "Выберите адрес")
      : "Адрес не найден. Уточните улицу или номер дома.";
    for (const [index, address] of choices.entries()) {
      const option = document.createElement("button");
      option.type = "button";
      option.id = `${results.id}-${index}`;
      option.tabIndex = -1;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", String(index === active));
      if (index === active) input.setAttribute("aria-activedescendant", option.id);
      option.textContent = address;
      option.addEventListener("click", () => choose(address, street));
      results.append(option);
    }
    results.hidden = !choices.length;
    input.setAttribute("aria-expanded", String(!results.hidden));
  }

  function showCurrent(query, data = null) {
    const houses = filteredHouses(query);
    if (houses !== null) {
      show({addresses: [...new Set([...houses, ...(data?.addresses || [])])]});
    } else if (data) {
      show(data);
    }
  }

  async function search(query, request, street = null) {
    if (request !== generation || input.value.trim() !== query) return;
    const selection = streetGeneration;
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
      if (street && response.ok && selectedStreet === street && selection === streetGeneration) {
        streetHouses = data.addresses;
        if (wantsSuggestions && input.value !== selectedValue && input.value.startsWith(`${street},`)) {
          const currentQuery = input.value.trim();
          const currentData = cached?.query === currentQuery ? cached.data : null;
          showCurrent(currentQuery, currentData);
        }
      }
      if (request !== generation || input.value.trim() !== query) return;
      if (!response.ok) {
        if (filteredHouses(query)?.length) {
          showCurrent(query);
          return;
        }
        results.replaceChildren();
        results.hidden = true;
        input.setAttribute("aria-expanded", "false");
        status.textContent = data.error || "Не удалось найти адрес.";
        return;
      }
      if (!street) {
        cached = {query, data};
        showCurrent(query, data);
      }
    } catch {
      if (request === generation) {
        if (filteredHouses(query)?.length) {
          showCurrent(query);
          return;
        }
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
    wantsSuggestions = true;
    const houses = filteredHouses(query);
    if (houses !== null && query === `${selectedStreet},`) {
      showCurrent(query);
      return;
    }
    if (cached?.query === query) {
      showCurrent(query, cached.data);
      return;
    }
    if (houses?.length) showCurrent(query);
    pending = true;
    const request = generation;
    timer = setTimeout(() => search(query, request, query === `${selectedStreet},` ? selectedStreet : null), 550);
  }

  input.addEventListener("input", () => {
    if (input.value === selectedValue) return;
    clearValidation();
    selectedValue = null;
    if (selectedStreet && !input.value.startsWith(`${selectedStreet},`)) {
      streetGeneration += 1;
      selectedStreet = null;
      streetHouses = null;
    }
    edited = true;
    wantsSuggestions = false;
    reset();
    startSearch();
  });
  input.addEventListener("focus", () => { if (edited) startSearch(); });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && (pending || !results.hidden)) {
      event.preventDefault();
      event.stopPropagation();
      wantsSuggestions = false;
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
    wantsSuggestions = false;
    if (pending || !results.hidden) reset();
  }
  group.addEventListener("focusout", (event) => {
    if (event.relatedTarget && event.relatedTarget !== input && !results.contains(event.relatedTarget)) dismiss();
  });
  document.addEventListener("pointerdown", (event) => {
    if (!group.contains(event.target)) dismiss();
  });
});
