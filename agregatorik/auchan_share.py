"""Opt-in Playwright handoff. Both sides use disposable guest contexts."""

import re
from decimal import Decimal
from urllib.parse import parse_qs, urljoin, urlsplit

from .model import kopecks
from .stores import StoreError


WEB = "https://www.auchan.ru"
_CART = re.compile(r"/(?:cart|basket)/?")
# The seller shows a unit price followed by a bullet and the shared quantity.
_SHARED = re.compile(
    r"(?P<price>\d{1,3}(?:\s\d{3})+|\d+)(?P<cents>[.,]\d{1,2})?\s*₽\s*/\s*"
    r"(?P<per>шт\.?|кг|100\s*г|г)\s*[•·∙●]?\s*(?P<count>\d+(?:[.,]\d+)?)\s*(?P<unit>шт|кг|г)\b", re.I
)


def _cart_url(link, *, shared):
    if (not isinstance(link, str) or len(link) > 2048 or not link.isascii()
            or re.search(r"[\s\\\x00-\x1f\x7f]", link)):
        raise StoreError("Некорректная ссылка Ашана")
    try:
        url = urlsplit(link)
    except ValueError:
        raise StoreError("Некорректная ссылка Ашана") from None
    if (url.scheme != "https" or url.netloc not in ("www.auchan.ru", "auchan.ru")
            or not _CART.fullmatch(url.path) or (shared and not (url.query or url.fragment))):
        raise StoreError("Ашан не вернул безопасную ссылку на корзину")
    return link


def _open(page, url):
    response = page.goto(url, wait_until="domcontentloaded", timeout=20000)
    if response is None or not response.ok:
        status = f"HTTP {response.status}" if response else "нет ответа"
        raise StoreError(f"Ашан не открыл страницу гостю ({status})")
    if urlsplit(page.url).netloc not in ("www.auchan.ru", "auchan.ru") or not page.url.startswith("https://"):
        raise StoreError("Ашан перенаправил гостя за пределы магазина")


def _open_guest(page, url, client, code=None):
    """Observe the storefront's own product or cart response for this navigation."""
    def relevant(response):
        if not response.url.startswith(WEB + "/v"):
            return False
        path = urlsplit(response.url)
        if code:
            return (path.path == "/v1/catalog/product-detail"
                    and parse_qs(path.query).get("code") == [code])
        return bool(re.fullmatch(r"/v\d+/(?:cart|basket)/?", path.path))

    with page.expect_response(relevant) as pending:
        _open(page, url)
    response = pending.value
    params = parse_qs(urlsplit(response.url).query, keep_blank_values=True)
    if not response.ok:
        raise StoreError(f"Гостевой запрос Ашана отклонён (HTTP {response.status})")
    try:
        data = response.json()
    except (ValueError, RecursionError):
        raise StoreError("Некорректный ответ гостевой витрины Ашана") from None
    if (not isinstance(data, dict) or params.get("merchantId") != [str(client.merchant_id)]
            or "storeId" in params and params["storeId"] != [str(client.store_id)]
            or "merchantId" in data and str(data["merchantId"]) != str(client.merchant_id)
            or "storeId" in data and str(data["storeId"]) != str(client.store_id)):
        raise StoreError("Гостевая страница Ашана не подтвердила магазин")
    if code and data.get("code") != code:
        raise StoreError("Ашан открыл другую карточку")
    if code or "stock" in data:
        client.check_detail_store(data)
    elif "storeId" not in params and "storeId" not in data:
        raise StoreError("Ашан не подтвердил магазин гостевой корзины")


def _matches(match, item):
    qty = Decimal(match["count"].replace(",", "."))
    unit = match["unit"].lower()
    price = kopecks("".join(match["price"].split()) + (match["cents"] or ""))
    per = "".join(match["per"].lower().split()).rstrip(".")
    factor = {"шт": 1, "кг": 1, "100г": 10, "г": 1000}[per]
    return ((unit != "шт") == (per != "шт") == item.weighted
            and (qty / 1000 if unit == "г" else qty) == Decimal(str(item.count))
            and price * factor == item.regular_unit_cost)


def _verify_preview(dialog, lines):
    text = " ".join(dialog.inner_text().split())
    total = re.search(r"\b(\d+)\s+товар(?:а|ов)?\b", text)
    if (not total or int(total[1]) != len(lines) or len(_SHARED.findall(text)) != len(lines)
            or len({item.name for _, item in lines}) != len(lines)):
        raise StoreError("Не совпадает число товаров по ссылке Ашана")
    for code, item in lines:
        title = dialog.get_by_text(item.name, exact=True)
        if title.count() != 1:
            raise StoreError("Ашан не подтвердил название товара по ссылке")
        row = title.evaluate(r"""(el) => {
            for (let row = el.parentElement; row; row = row.parentElement) {
                if (/\/\s*(шт|кг|100\s*г|г)/i.test(row.innerText)) {
                    const hrefs = [...row.querySelectorAll('a[href*="/product/"]')].map(a => a.pathname)
                    return {text: row.innerText, hrefs}
                }
            }
        }""")
        matches = list(_SHARED.finditer(row["text"])) if row else []
        if (len(matches) != 1 or not _matches(matches[0], item) or not row["hrefs"]
                or any(path.rstrip("/") != "/product/" + code for path in row["hrefs"])):
            raise StoreError("Ашан не подтвердил товар, цену или количество по ссылке")


# The first row with a counter owns it. Never climb to a neighbour's controls
# while waiting for an asynchronous quantity change.
_COUNTER = r"""
({title, amount, weighted}) => {
    const clean = s => s.replace(/\s+/g, ' ').trim()
    for (let row = title.parentElement; row && row !== document.body; row = row.parentElement) {
        if (row.innerText.includes('Поделиться')) return false
        for (const el of row.querySelectorAll('input,span,div,p')) {
            if (!el.getClientRects().length) continue
            const value = el.tagName === 'INPUT' ? el.value + ' ' + (el.nextElementSibling?.innerText || '') : el.innerText
            const m = clean(value).match(/^(\d+(?:[.,]\d+)?)\s*(шт\.?|кг|г)$/i)
            if (!m) continue
            const plus = el.nextElementSibling
            if (!plus || !plus.getClientRects().length) continue
            const increment = clean(plus.innerText) === '+' ||
                /увеличить|прибавить/i.test(plus.getAttribute('aria-label') || '') ||
                (plus.querySelector('svg') && el.previousElementSibling?.querySelector('svg'))
            if (!increment) continue
            const qty = Number(m[1].replace(',', '.')) * (m[2] === 'кг' ? 1000 : 1)
            return weighted !== m[2].startsWith('шт') && Math.abs(qty - amount) < 1e-6 ? plus : false
        }
    }
    return false
}
"""


def _fill(page, lines, client):
    for code, item in lines:
        _open_guest(page, f"{WEB}/product/{code}/", client, code)
        if urlsplit(page.url).path.rstrip("/") != "/product/" + code:
            raise StoreError("Ашан открыл другую карточку")
        page.get_by_text(item.name, exact=True).first.wait_for()
        cart = page.get_by_role("link", name=re.compile("Корзина", re.I)).first.get_attribute("href")
        cart_url = _cart_url(urljoin(WEB, cart), shared=False)
        add = page.get_by_text(re.compile(r"^(?:Добавить )?в корзину$", re.I)).first.element_handle()
        add.click()
        add.wait_for_element_state("hidden")
    _open_guest(page, cart_url, client)
    _cart_url(page.url, shared=False)
    for _, item in lines:
        scale = 1000 if item.weighted else 1
        step = int(Decimal(str(item.sale_step)) * scale)
        amount = int(Decimal(str(item.count)) * scale)
        for value in range(step, amount + 1, step):
            handle = page.wait_for_function(_COUNTER, arg={
                "title": page.get_by_text(item.name, exact=True).element_handle(),
                "amount": value, "weighted": item.weighted,
            })
            if value < amount:
                handle.as_element().click()
            handle.dispose()


def _copy(page):
    # Capture only the site's copy action in memory, without reading the OS clipboard.
    page.evaluate("""() => {
        window.__auchanLink = null
        navigator.clipboard.writeText = async text => { window.__auchanLink = text }
    }""")
    page.get_by_text("Поделиться", exact=True).click()
    page.get_by_text("Скопировать ссылку", exact=True).click()
    link = page.wait_for_function("() => window.__auchanLink").json_value()
    return _cart_url(link, shared=True)


def guest_link(browser, lines, client):
    from playwright.sync_api import Error as BrowserError

    stage = "создание гостевой корзины"
    try:
        with browser.new_context(locale="ru-RU") as sender:
            sender.set_default_timeout(10000)
            page = sender.new_page()
            _fill(page, lines, client)
            stage = "копирование ссылки"
            link = _copy(page)
        stage = "проверка состава получателем"
        with browser.new_context(locale="ru-RU") as recipient:
            recipient.set_default_timeout(10000)
            page = recipient.new_page()
            _open_guest(page, link, client)
            _cart_url(page.url, shared=False)
            title = page.get_by_text("С вами поделились товарами", exact=True)
            dialog = title.locator("xpath=ancestor::*[.//*[normalize-space(.)='Добавить товары']][1]")
            _verify_preview(dialog, lines)
            return link
    except BrowserError:
        raise StoreError(f"Ашан не подтвердил действие «{stage}»") from None
