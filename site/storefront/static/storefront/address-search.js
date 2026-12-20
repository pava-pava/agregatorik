document.querySelectorAll("[data-address-search]").forEach((group) => {
  const input = group.querySelector("input");
  const find = group.querySelector("[data-find-address]");
  const status = group.querySelector("[data-address-status]");
  const results = group.querySelector("[data-address-results]");
  let generation = 0;

  function reset() {
    generation += 1;
    results.replaceChildren();
    results.hidden = true;
    status.hidden = true;
    find.disabled = false;
  }

  input.addEventListener("input", reset);
  find.addEventListener("click", async () => {
    reset();
    const request = generation;
    const query = input.value.trim();
    status.hidden = false;
    if (!query) {
      status.textContent = "Введите улицу и номер дома.";
      input.focus();
      return;
    }
    status.textContent = "Ищем адрес…";
    find.disabled = true;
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
      for (const address of data.addresses) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = address;
        button.addEventListener("click", () => {
          input.value = address;
          input.dispatchEvent(new Event("input", {bubbles: true}));
          status.hidden = false;
          status.textContent = "Адрес выбран";
          input.focus();
        });
        results.append(button);
      }
      results.hidden = !data.addresses.length;
    } catch {
      if (request === generation) status.textContent = "Не удалось найти адрес. Повторите поиск.";
    } finally {
      if (request === generation) find.disabled = false;
    }
  });
});
