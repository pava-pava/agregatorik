"""Local, single-operator Camoufox pilot for the Pyaterochka catalog."""

import argparse
import re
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

    def resolve_delivery(self, requested):
        # 5ka.ru already resolves the operator's selected address in the browser.
        store_endpoint = API + "/orders/v1/orders/stores/"
        try:
            with self.page.expect_response(
                lambda response: response.request.method == "GET"
                and response.url.partition("?")[0] == store_endpoint,
                timeout=20000,
            ) as lookup:
                self.page.reload(wait_until="domcontentloaded", timeout=15000)
            response = lookup.value
            _address_button(self.page, requested).wait_for(state="visible", timeout=10000)
            if not self.page.locator(_ACCOUNT_LINK).count():
                raise StoreError("X5 не подтвердила вход после обновления страницы")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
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
