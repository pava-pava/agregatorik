document.querySelectorAll("[data-address-search]").forEach((group) => {
  const input = group.querySelector("input");
  const status = group.querySelector("[data-address-status]");
  const results = group.querySelector("[data-address-results]");
  let generation = 0;
  let timer;
  let pending = false;
  let active = -1;
  let selectedValue = null;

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

  function choose(address) {
    reset();
    selectedValue = address;
    input.value = address;
    input.dispatchEvent(new Event("input", {bubbles: true}));
    status.hidden = false;
    status.textContent = "Адрес выбран";
    input.focus();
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
      status.textContent = data.addresses.length ? "Выберите адрес" : "Адрес не найден. Уточните улицу или номер дома.";
      for (const [index, address] of data.addresses.entries()) {
        const option = document.createElement("button");
        option.type = "button";
        option.id = `${results.id}-${index}`;
        option.tabIndex = -1;
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", "false");
        option.textContent = address;
        option.addEventListener("click", () => choose(address));
        results.append(option);
      }
      results.hidden = !data.addresses.length;
      input.setAttribute("aria-expanded", String(!results.hidden));
    } catch {
      if (request === generation) status.textContent = "Не удалось найти адрес. Измените запрос и попробуйте снова.";
    } finally {
      if (request === generation) pending = false;
    }
  }

  input.addEventListener("input", () => {
    if (input.value === selectedValue) return;
    selectedValue = null;
    reset();
    const query = input.value.trim();
    // The server accepts street and house only. Wait for a house number before searching.
    if (!/[а-яё]/iu.test(query) || !/\d[а-яё]?$/iu.test(query)) return;
    pending = true;
    const request = generation;
    timer = setTimeout(() => search(query, request), 550);
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && (pending || !results.hidden)) {
      event.preventDefault();
      event.stopPropagation();
      reset();
      return;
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
