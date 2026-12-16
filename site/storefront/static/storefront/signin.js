(() => {
  const trigger = document.getElementById("demo-signin-trigger");
  const dialog = document.getElementById("demo-signin-dialog");
  const form = dialog.querySelector("form");
  const login = document.getElementById("demo-login");
  const password = document.getElementById("demo-password");
  const error = document.getElementById("demo-signin-error");
  const status = document.getElementById("demo-signin-status");
  const key = "agregatorik-demo-signed-in";
  let signedIn = false;

  function update() {
    trigger.textContent = signedIn ? "Выйти" : "Войти";
    trigger.setAttribute("aria-haspopup", signedIn ? "false" : "dialog");
    trigger.hidden = false;
  }

  function restore() {
    try { signedIn = sessionStorage.getItem(key) === "1"; }
    catch { /* Continue in memory for this page. */ }
    update();
  }

  function setSignedIn(value) {
    signedIn = value;
    try {
      if (value) sessionStorage.setItem(key, "1");
      else sessionStorage.removeItem(key);
    } catch { /* Continue in memory for this page. */ }
    update();
    status.textContent = value ? "Демо-вход выполнен." : "Вы вышли из демо-режима.";
  }

  trigger.addEventListener("click", () => {
    if (signedIn) {
      setSignedIn(false);
      return;
    }
    error.hidden = true;
    dialog.showModal();
  });

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (event.submitter?.value === "guest") {
      dialog.close();
      return;
    }
    if (login.value !== "demo" || password.value !== "demo123") {
      error.hidden = false;
      password.focus();
      return;
    }
    dialog.close();
    setSignedIn(true);
  });

  dialog.addEventListener("close", () => form.reset());
  window.addEventListener("pageshow", restore);
  restore();
})();
