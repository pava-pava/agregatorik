(() => {
  const trigger = document.getElementById("account-signin-trigger");
  if (!trigger) return;
  const dialog = document.getElementById("account-signin-dialog");
  const form = dialog.querySelector("form");
  const error = document.getElementById("account-signin-error");
  const password = document.getElementById("account-password");
  const submit = form.querySelector('button[type="submit"]');
  const guest = document.getElementById("account-signin-guest");
  const register = document.getElementById("account-register");
  const confirm = document.getElementById("account-password-confirm");
  const title = document.getElementById("account-signin-title");
  const description = document.getElementById("account-signin-description");
  const confirmLabel = document.getElementById("account-password-confirm-label");
  let creating = false;

  function setMode(signup) {
    creating = signup;
    confirm.hidden = !creating;
    confirm.disabled = !creating;
    confirm.required = creating;
    confirmLabel.hidden = !creating;
    title.textContent = creating ? "Регистрация в Agregatorik" : "Вход в Agregatorik";
    description.textContent = creating ? "Придумайте логин и пароль от 8 символов." : "Войдите в аккаунт или создайте новый.";
    submit.textContent = creating ? "Создать аккаунт" : "Войти";
    register.textContent = creating ? "Вернуться ко входу" : "Создать аккаунт";
    password.autocomplete = creating ? "new-password" : "current-password";
    if (creating) password.maxLength = 256;
    else password.removeAttribute("maxlength");
    error.hidden = true;
    password.value = "";
    confirm.value = "";
  }

  register.addEventListener("click", () => {
    setMode(!creating);
    form.elements.username.focus();
  });

  trigger.hidden = false;
  trigger.addEventListener("click", () => {
    setMode(false);
    dialog.showModal();
  });
  guest.addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => setMode(false));
  dialog.addEventListener("cancel", (event) => {
    if (submit.disabled) event.preventDefault();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    const body = new URLSearchParams(new FormData(form));
    if (creating) {
      body.set("password1", password.value);
      body.delete("password");
    }
    const editor = document.getElementById("purchase-editor");
    if (editor) {
      const current = new FormData(editor);
      for (const field of ["purchase_id", "revision", "text", "address"]) body.set(field, current.get(field) ?? "");
      for (const choice of current.getAll("catalog_choice")) body.append("catalog_choice", choice);
    }
    error.hidden = true;
    submit.disabled = true;
    guest.disabled = true;
    register.disabled = true;
    let navigating = false;
    const failure = creating ? "Не удалось создать аккаунт. Повторите попытку." : "Не удалось войти. Повторите попытку.";
    try {
      const response = await fetch(creating ? form.dataset.registerUrl : form.action, {method: "POST", body});
      const result = await response.json();
      if (response.ok && result.next) {
        navigating = true;
        window.location.assign(result.next);
        return;
      }
      error.textContent = result.error || failure;
    } catch {
      error.textContent = failure;
    } finally {
      if (!navigating) {
        submit.disabled = false;
        guest.disabled = false;
        register.disabled = false;
      }
    }
    error.hidden = false;
    if (creating) {
      confirm.focus();
    } else {
      password.value = "";
      password.focus();
    }
  });
})();
