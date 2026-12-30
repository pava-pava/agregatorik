"""Local Camoufox pilot for the Pyaterochka delivery catalog."""

import argparse
import re
from contextlib import suppress
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from .model import parse
from .pyaterochka import API, MAX_JSON_BYTES, WEB, PyaterochkaClient, _sap
from .service import Market
from .stores import StoreError, _address_parts, _format_address


_CATALOG_ROUTE = re.compile(
    r"/api/catalog/(?:v3/stores/[A-Za-z0-9]{1,20}/search|"
    r"v2/stores/[A-Za-z0-9]{1,20}/(?:products/[1-9][0-9]{0,17}|"
    r"categories(?:/[A-Za-z0-9]{1,32}/products)?))"
)
_ACCOUNT_LINK = 'a[href*="x5club.ru/lk/profile"]'


def _address_button(page, address):
    label = address.removeprefix("Москва, ")
    return page.get_by_role(
        "button", name=re.compile(rf"^(?:Москва, )?{re.escape(label)}$", re.I)
    ).first


class CamoufoxCatalogOpener:
    """Run approved GETs in the existing browser tab and expose only JSON."""

    def __init__(self, page, browser_error):
        self.page = page
        self.browser_error = browser_error

    def open(self, request, timeout):
        url = urlsplit(request.full_url)
        route = (url.netloc, url.path)
        if (request.get_method() != "GET" or url.scheme != "https"
                or url.netloc != "5d.5ka.ru" or not _CATALOG_ROUTE.fullmatch(url.path)):
            raise StoreError("Маршрут недоступен в пилоте Пятёрочки")

        try:
            response = self.page.goto(request.full_url, wait_until="domcontentloaded",
                                      timeout=timeout * 1000)
            if response is None:
                raise StoreError("сбой соединения: Camoufox не получил ответ")
            if not response.ok:
                raise HTTPError(request.full_url, response.status, "X5", None, None)
            final = urlsplit(response.url)
            initial_params = parse_qs(url.query, keep_blank_values=True)
            final_params = parse_qs(final.query, keep_blank_values=True)
            if (final.scheme != url.scheme or (final.netloc, final.path) != route
                    or any(final_params.get(key) != value for key, value in initial_params.items())):
                raise StoreError("Пятёрочка перенаправила запрос за пределы метода каталога")
            mime = response.header_value("content-type") or ""
            if mime.split(";", 1)[0].strip().lower() != "application/json":
                raise StoreError("сбой соединения: Пятёрочка вернула ответ не в формате JSON")
            size = response.header_value("content-length") or ""
            if size.isascii() and size.isdecimal() and int(size) > MAX_JSON_BYTES:
                raise StoreError("Слишком большой ответ каталога Пятёрочки")
            data = BytesIO(response.body())
            data.headers = Message()
            data.headers["Content-Type"] = mime
            return data
        except self.browser_error:
            raise StoreError("сбой соединения с Пятёрочкой в Camoufox") from None


class CamoufoxPilotClient(PyaterochkaClient):
    def __init__(self, page, browser_error):
        super().__init__(CamoufoxCatalogOpener(page, browser_error))
        self.page = page
        self.browser_error = browser_error

    def _selected_address(self, requested):
        return _address_button(self.page, requested)

    def _check_session(self):
        if not self.page.locator(_ACCOUNT_LINK).count():
            raise StoreError("X5 не подтвердила вход после обновления страницы")

    def resolve_delivery(self, requested):
        # 5ka.ru resolves the selected address in the browser.
        store_endpoint = API + "/orders/v1/orders/stores/"
        try:
            with self.page.expect_response(
                lambda response: response.request.method == "GET"
                and response.url.partition("?")[0] == store_endpoint,
                timeout=20000,
            ) as lookup:
                self.page.reload(wait_until="domcontentloaded", timeout=15000)
            response = lookup.value
            self._selected_address(requested).wait_for(state="visible", timeout=10000)
            self._check_session()
            if not response.ok:
                raise StoreError(f"HTTP {response.status} при определении магазина доставки")
            mime = response.header_value("content-type") or ""
            if mime.split(";", 1)[0].strip().lower() != "application/json":
                raise StoreError("Пятёрочка не вернула JSON магазина доставки")
            store = response.json()
        except self.browser_error:
            raise StoreError("Пятёрочка не подтвердила магазин выбранного адреса в Camoufox") from None
        except ValueError:
            raise StoreError("Пятёрочка вернула некорректный JSON магазина доставки") from None
        if not isinstance(store, dict) or store.get("has_delivery") is not True:
            raise StoreError("Пятёрочка не подтвердила доставку по адресу")
        return _sap(store.get("sap_code")), requested


def _guest_address_pattern(address):
    street, house, corp, building = _address_parts(address)
    street = re.sub(r"^(?:улица|ул\.?)\s+|\s+(?:улица|ул\.?)$", "", street, flags=re.I)
    label = (rf"(?:Москва,\s*)?(?:(?:улица|ул\.?)\s+)?{re.escape(street)}"
             rf"(?:\s+(?:улица|ул\.?))?[,]?\s+{re.escape(house)}")
    if corp:
        label += rf"\s*,?\s*(?:корпус|корп\.?|к\.?)\s*{re.escape(corp)}"
    if building:
        label += rf"\s*,?\s*(?:строение|стр\.?|с\.?)\s*{re.escape(building)}"
    return re.compile(rf"^{label}(?:\s*,?\s*Москва)?$", re.I)


class CamoufoxGuestClient(CamoufoxPilotClient):
    """Resolve and search delivery in a fresh guest browser context."""

    def _selected_address(self, requested):
        return self.page.get_by_role("button", name=_guest_address_pattern(requested)).first

    def _check_page_access(self):
        prompt = self.page.get_by_text(
            "Пожалуйста, пройдите проверку, чтобы получить доступ к сайту.", exact=True
        ).first
        if prompt.is_visible():
            raise StoreError("Пятёрочка запросила проверку браузера")
        denied = self.page.get_by_text(
            re.compile(r"проблемы со связью|проверьте настройки интернета и vpn|access denied", re.I)
        ).first
        if denied.is_visible():
            raise StoreError("Пятёрочка ограничила доступ к гостевой странице")

    def _check_session(self):
        self._check_page_access()
        if self.page.locator(_ACCOUNT_LINK).count():
            raise StoreError("В гостевом профиле обнаружен вход X5")

    def resolve_delivery(self, requested):
        try:
            response = self.page.goto(WEB, wait_until="domcontentloaded", timeout=30000)
            if response is None or not response.ok:
                status = response.status if response else "неизвестен"
                raise StoreError(f"Пятёрочка не открылась в гостевом профиле (HTTP {status})")
            self._check_session()
            if not self._selected_address(requested).is_visible():
                self._choose_address(requested)
                self._selected_address(requested).wait_for(state="visible", timeout=12000)
        except self.browser_error:
            with suppress(self.browser_error):
                self._check_page_access()
            raise StoreError("Пятёрочка не подтвердила адрес в гостевом профиле Camoufox") from None
        return super().resolve_delivery(requested)

    def _choose_address(self, requested):
        page = self.page
        selector = page.get_by_role("button", name=re.compile(r"уточните адрес|выберите адрес", re.I)).first
        field = page.get_by_placeholder("Введите ваш адрес", exact=True).first
        street, house, corp, building = _address_parts(requested)
        street = re.sub(r"^(?:улица|ул\.?)\s+|\s+(?:улица|ул\.?)$", "", street, flags=re.I)
        query = _format_address((street, house, corp, building))
        for attempt in range(3):
            if not field.is_visible():
                selector.click(timeout=12000)
            try:
                field.wait_for(state="visible", timeout=5000)
                field.fill("", timeout=3000)
                field.press_sequentially(query, delay=65, timeout=15000)
                if field.is_visible():
                    break
            except self.browser_error:
                if field.is_visible() or attempt == 2:
                    raise
        pattern = _guest_address_pattern(requested).pattern
        page.wait_for_function(
            """pattern => document.body.innerText.split('\\n').some(
                line => new RegExp(pattern, 'i').test(line.trim()))""",
            arg=pattern,
            timeout=8500,
        )
        confirm = page.locator("button:visible").filter(has_text=re.compile(r"^Доставить сюда$")).first
        confirm.wait_for(state="visible", timeout=7000)
        if not confirm.is_enabled():
            selected = page.evaluate(
                """pattern => {
                    const match = new RegExp(pattern, 'i');
                    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                    for (let node; (node = walker.nextNode());) {
                        const element = node.parentElement;
                        if (element.getClientRects().length && match.test(node.textContent.trim())) {
                            element.click();
                            return true;
                        }
                    }
                    return false;
                }""", pattern
            )
            if not selected:
                raise StoreError("Пятёрочка не предложила точный адрес доставки")
        confirm.click(timeout=6500)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--guest", action="store_true", help="Выбрать адрес без входа в X5")
    parser.add_argument("--address", required=True, help="Адрес доставки в Москве")
    parser.add_argument("query", help="Список покупок в обычном формате Agregatorik")
    args = parser.parse_args()
    try:
        address = _format_address(_address_parts(args.address))
        needs = parse(args.query)
        if not needs:
            parser.error("Укажите хотя бы один товар.")
    except (ValueError, StoreError) as exc:
        parser.error(str(exc))
    try:
        from camoucat.sync_api import Camoucat
        from playwright.sync_api import Error as BrowserError
    except ImportError:
        parser.error("Запустите пилот в окружении с Camoufox (camoucat) и Playwright.")

    try:
        with Camoucat(headless=False) as browser:
            page = browser.new_context().new_page()
            if args.guest:
                print("Выбираю адрес и выполняю гостевой поиск Agregatorik.", flush=True)
                client = CamoufoxGuestClient(page, BrowserError)
            else:
                home = page.goto(WEB, wait_until="domcontentloaded", timeout=30000)
                if home is None or not home.ok:
                    raise StoreError("Не открылась страница Пятёрочки для входа")
                print(f"Войдите вручную в X5 и выберите адрес «{address}».", flush=True)
                page.locator(_ACCOUNT_LINK).first.wait_for(state="attached", timeout=600000)
                _address_button(page, address).wait_for(state="visible", timeout=600000)
                print("Вход и выбранный адрес подтверждены. Выполняю поиск Agregatorik.", flush=True)
                client = CamoufoxPilotClient(page, BrowserError)
            market = Market(pyaterochka_pilot_client=client)
            basket = market.search_store("5ka", needs, address=address)
            if "5ka" in market.resolved_stores:
                store_id, _ = market.resolved_stores["5ka"]
                print(f"Магазин доставки {store_id}.")
            for index, (need, choices) in enumerate(zip(needs, basket.choices)):
                print(f"\n{need.query}")
                if index in basket.errors:
                    print(basket.errors[index])
                elif not choices:
                    print("Подходящие товары отсутствуют.")
                for offer in choices:
                    price = "цена неизвестна" if offer.cost is None else f"{offer.cost / 100:.2f} ₽"
                    print(f"{offer.pid} · {offer.name} · {price}")
            return int(bool(basket.errors))
    except BrowserError:
        print("Camoufox завершил поиск из-за ошибки браузера или тайм-аута входа.")
        return 1
    except StoreError as exc:
        print(exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
