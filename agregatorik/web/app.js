"use strict";

let telegram = window.Telegram?.WebApp;
const statusLine = document.getElementById("status");
const purchase = document.getElementById("purchase");
const reload = document.getElementById("reload");
const close = document.getElementById("close");
const items = document.getElementById("items");
const baskets = document.getElementById("baskets");
const formatMoney = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB", minimumFractionDigits: 0 });
let token = "";
let draft = null;
let busy = false;
statusLine.textContent = "Открываем покупку…";

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value) element.textContent = value;
  if (className) element.className = className;
  return element;
}

async function request(path, method = "GET", value = undefined) {
  const headers = { Accept: "application/json" };
  if (token) headers.Authorization = "Bearer " + token;
  if (value !== undefined) headers["Content-Type"] = "application/json";
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 12000);
  try {
    const response = await fetch(path, {
      method, headers, body: value === undefined ? undefined : JSON.stringify(value), cache: "no-store",
      signal: controller.signal,
    });
    let result;
    try { result = await response.json(); } catch {
      throw Object.assign(new Error("Сервер вернул непонятный ответ. Попробуйте ещё раз."), { status: response.status });
    }
    if (!response.ok) throw Object.assign(new Error(result.error || "Не удалось выполнить запрос."), { status: response.status });
    return result;
  } finally {
    clearTimeout(timeout);
  }
}

function render() {
  purchase.hidden = !draft;
  if (!draft) return;
  document.getElementById("address").textContent = draft.address || "Адрес ещё не выбран";
  baskets.replaceChildren(...draft.baskets.map((basket) => {
    const card = node("article", "", "basket");
    const amount = basket.subtotal === null ? "—" : formatMoney.format(basket.subtotal / 100);
    card.append(node("h3", basket.name), node("strong", amount),
      node("p", `С ценой ${basket.priced} из ${draft.items.length}`));
    return card;
  }));
  items.replaceChildren(...draft.items.map((item) => {
    const entry = node("article", "", "item");
    const header = node("div", "", "item-header");
    const stepper = node("div", "", "stepper");
    stepper.append(stepButton(item, item.minus, "−", "Уменьшить"),
      node("span", item.quantity, "quantity"), stepButton(item, item.plus, "+", "Увеличить"));
    header.append(node("h3", item.name), stepper);
    entry.append(header);
    for (const basket of draft.baskets) {
      const offer = basket.rows[item.index];
      let detail = "Товар не подобран";
      if (offer) {
        const price = offer.cost === null ? "Цена неизвестна" : formatMoney.format(offer.cost / 100);
        detail = `${offer.name} · ${offer.quantity} · ${offer.status || price}`;
      }
      entry.append(node("p", `${basket.name} · ${detail}`, "offer"));
    }
    return entry;
  }));
}

function stepButton(item, amount, symbol, verb) {
  const button = node("button", symbol);
  button.type = "button";
  button.disabled = amount === null;
  button.setAttribute("aria-label", `${verb} количество: ${item.name}`);
  button.addEventListener("click", () => change(item.index, amount));
  return button;
}

function showError(error) {
  if ([401, 403].includes(error.status)) {
    token = "";
    draft = null;
    render();
  }
  statusLine.textContent = error.status ? error.message : token
    ? "Нет соединения. Перечитайте черновик, чтобы проверить, сохранилось ли изменение."
    : "Нет соединения с приложением. Проверьте сеть и откройте его заново из чата.";
  reload.hidden = !token;
}

async function load(id = null, notice = "") {
  draft = (await request(id ? `/api/draft/${id}` : "/api/draft")).draft;
  render();
  reload.hidden = true;
  statusLine.textContent = draft ? notice : "Черновиков пока нет. Пришлите боту список продуктов в чате.";
}

async function change(index, amount) {
  if (busy || !token) return;
  busy = true;
  const { id, revision } = draft;
  const buttons = [...items.querySelectorAll("button:not(:disabled)")];
  for (const button of buttons) button.disabled = true;
  statusLine.textContent = "Проверяем количество и сохраняем…";
  try {
    draft = (await request(`/api/draft/${id}/quantity`, "PATCH", { index, amount, revision })).draft;
    render();
    statusLine.textContent = "Количество сохранено.";
  } catch (error) {
    try {
      if (!error.status || error.status === 409) {
        await load(id, "Показана последняя сохранённая версия покупки.");
      } else {
        showError(error);
      }
    } catch (reloadError) {
      showError(reloadError);
    }
  } finally {
    if (token && reload.hidden) for (const button of buttons) button.disabled = false;
    busy = false;
  }
}

async function telegramApp() {
  if (window.Telegram?.WebApp) return window.Telegram.WebApp;
  const sdk = document.getElementById("telegram-sdk");
  await new Promise((resolve) => {
    const done = () => {
      clearTimeout(timeout);
      sdk.removeEventListener("load", done);
      sdk.removeEventListener("error", done);
      resolve();
    };
    const timeout = setTimeout(done, 8000);
    sdk.addEventListener("load", done);
    sdk.addEventListener("error", done);
    if (window.Telegram?.WebApp) done();
  });
  return window.Telegram?.WebApp;
}

async function start() {
  telegram = await telegramApp();
  if (!telegram) {
    statusLine.textContent = "Не удалось подключиться к Telegram. Проверьте сеть и откройте приложение заново.";
    return;
  }
  telegram.ready();
  if (!telegram.initData) {
    statusLine.textContent = "Откройте Agregatorik кнопкой в личном чате Telegram.";
    return;
  }
  close.hidden = false;
  close.addEventListener("click", () => telegram.close());
  try {
    token = (await request("/api/session", "POST", { initData: telegram.initData })).token;
    await load();
  } catch (error) {
    showError(error);
  }
}

reload.addEventListener("click", async () => {
  if (busy) return;
  busy = true;
  reload.hidden = true;
  statusLine.textContent = "Загружаем покупку…";
  try {
    await load(draft?.id, "Черновик перечитан.");
  } catch (error) {
    showError(error);
  } finally {
    busy = false;
  }
});
start();
