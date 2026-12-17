(() => {
  const trigger = document.getElementById("account-signin-trigger");
  if (!trigger) return;
  const dialog = document.getElementById("account-signin-dialog");
  const form = dialog.querySelector("form");
  const error = document.getElementById("account-signin-error");
  const password = document.getElementById("account-password");
  const submit = form.querySelector('button[type="submit"]');
  const guest = document.getElementById("account-signin-guest");

  trigger.hidden = false;
  trigger.addEventListener("click", () => {
    error.hidden = true;
    dialog.showModal();
  });
  guest.addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { password.value = ""; });
  dialog.addEventListener("cancel", (event) => {
    if (submit.disabled) event.preventDefault();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    const body = new URLSearchParams(new FormData(form));
    const editor = document.getElementById("purchase-editor");
    if (editor) {
      const current = new FormData(editor);
      for (const field of ["purchase_id", "revision", "text", "address"]) body.set(field, current.get(field) ?? "");
      for (const choice of current.getAll("catalog_choice")) body.append("catalog_choice", choice);
    }
    error.hidden = true;
    submit.disabled = true;
    guest.disabled = true;
    try {
      const response = await fetch(form.action, {method: "POST", body});
      const result = await response.json();
      if (response.ok && result.next) {
        window.location.assign(result.next);
        return;
      }
      error.textContent = result.error || "Не удалось войти. Повторите попытку.";
    } catch {
      error.textContent = "Не удалось войти. Повторите попытку.";
    } finally {
      submit.disabled = false;
      guest.disabled = false;
    }
    error.hidden = false;
    password.value = "";
    password.focus();
  });
})();
