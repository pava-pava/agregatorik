"""Auchan delivery selection and a separate distance-only catalog lookup."""

import math
import re
from http.client import HTTPException
from urllib.parse import parse_qs, urlencode, urlsplit

from .auchan import AuchanClient, _read_json, _selected_shop
from .stores import StoreError, _address_parts, _format_address, geocode_moscow


WEB = "https://www.auchan.ru"
# This public card identifies the applied shop, independent of the buyer's list.
_CARD = "banany_ves"
_DETAIL = "/v1/catalog/product-detail"

# The directory and catalog use different signs for these verified pairs.
_CATALOG_NAMES = {
    (8, 35): "Рязанка", (9, 42): "Рублевка", (640, 252): "Супермаркет Озеры",
    (712, 63): "Подольск", (714, 64): "Орехово", (709, 19): "Каширская",
    (350, 112): "Супермаркет Московский", (75, 59): "Пушкино",
}


def _catalog(data, merchant):
    if not isinstance(data, dict) or data.get("code") != _CARD:
        raise StoreError("Ашан не подтвердил контрольную карточку")
    shop = _selected_shop(data, merchant)
    return AuchanClient(merchant_id=merchant, store_id=shop["id"]), shop.get("name")


def nearest_catalog(address):
    """Return a fixed catalog and its mandatory distance-only description."""
    try:
        lat, lon, _ = geocode_moscow(address)
    except (HTTPException, OSError, RecursionError):
        raise StoreError("Не удалось определить координаты адреса") from None
    rows = _read_json("https://mobile.auchan.ru/api/stores")
    if not isinstance(rows, list):
        raise StoreError("Ашан не вернул справочник магазинов")
    candidates = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("region"), dict):
            continue
        name, services = row.get("name"), row.get("services")
        if (row["region"].get("id") != 3 or not isinstance(name, str)
                or not re.search(r"\bАШАН\b", name, re.I) or not isinstance(services, list)
                or not any(isinstance(s, dict) and s.get("name") == "Доставка товара" for s in services)):
            continue
        try:
            y, x = float(row["latitude"]), float(row["longitude"])
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
        if not (54 < y < 57 and 36 < x < 39):
            continue
        dy, dx = math.radians(y - lat), math.radians(x - lon)
        h = math.sin(dy / 2)**2 + math.cos(math.radians(lat)) * math.cos(math.radians(y)) * math.sin(dx / 2)**2
        candidates.append((12742 * math.asin(math.sqrt(h)), name, row.get("external_id")))
    if not candidates:
        raise StoreError("В справочнике Ашана нет подходящих точек")
    distance, name, external = min(candidates, key=lambda candidate: candidate[0])
    if not re.fullmatch(r"[0-9]{1,9}", str(external)) or not int(external):
        raise StoreError("Некорректный номер магазина Ашана")
    merchant = int(external)
    query = urlencode({"code": _CARD, "merchantId": merchant})
    client, actual = _catalog(_read_json(f"{WEB}{_DETAIL}?{query}"), merchant)
    expected = re.sub(r"^АШАН\s+(?:Сити\s+)?", "", name, flags=re.I)
    alias = _CATALOG_NAMES.get((merchant, client.store_id))
    if not isinstance(actual, str) or (expected.casefold() != actual.casefold() and actual != alias):
        raise StoreError("Ашан не подтвердил ближайший магазин в каталоге")
    client.nearby = True
    km = f"{distance:.2f}".replace(".", ",")
    return client, f"{name} · {km} км по прямой · доставка по адресу не подтверждена"


def _open(page, url):
    response = page.goto(url, wait_until="domcontentloaded", timeout=20000)
    if response is None or not response.ok:
        status = f"HTTP {response.status}" if response else "нет ответа"
        raise StoreError(f"Ашан не открыл страницу гостю ({status})")
    if urlsplit(page.url).netloc not in ("www.auchan.ru", "auchan.ru") or not page.url.startswith("https://"):
        raise StoreError("Ашан перенаправил гостя за пределы магазина")


def _address_pattern(place, *, header=False):
    street, house, corp, building = _address_parts(place)
    # Allow the street type to move, but never drop a house suffix.
    street = re.sub(r"^(?:ул\.?|улица)\s+|\s+улица$", "", street, flags=re.I)
    street = rf"(?:(?:ул\.?|улица)\s+)?{re.escape(street)}(?:\s+улица)?"
    city = r"(?:г\.?\s+)?Москва[,\s]+"
    prefix = rf"Доставка[:,\s]+(?:{city})?" if header else city
    pattern = rf"^{prefix}{street}[,\s]+(?:д(?:ом)?\.?\s*)?{re.escape(house)}"
    if corp:
        pattern += rf"[,\s]*(?:корпус|корп\.?|к\.?)\s*{re.escape(corp)}"
    if building:
        pattern += rf"[,\s]*(?:строение|стр\.?|с\.?)\s*{re.escape(building)}"
    return re.compile(pattern + "$", re.I)


def _check_header(page, place):
    pattern = _address_pattern(place, header=True)
    label = page.locator("header, header *").filter(has_text=pattern).first
    label.wait_for()
    if not pattern.fullmatch(" ".join(label.inner_text().split())):
        raise StoreError("Ашан не подтвердил доставку по выбранному адресу")


def select_delivery(page, place):
    _open(page, WEB + "/")
    page.get_by_text(re.compile(r"^(?:Указать|Выбрать|Укажите|Выберите) адрес(?: доставки)?$", re.I)).click()
    page.get_by_text("Доставка", exact=True).last.click()
    field = page.get_by_placeholder(re.compile("адрес|улиц", re.I))
    if urlsplit(page.url).netloc != "www.auchan.ru" or not page.url.startswith(WEB + "/"):
        raise StoreError("Ашан не подтвердил страницу адреса")
    field.fill(place)
    page.get_by_text(_address_pattern(place)).click()
    save = page.get_by_text("Сохранить", exact=True)
    save.click()
    save.wait_for(state="hidden")
    _check_header(page, place)


class AuchanDelivery:
    """Resolve each delivery address in a new guest context, without a default shop."""

    def __init__(self, browser):
        self.browser = browser

    def resolve(self, address):
        place = _format_address(_address_parts(address))
        from playwright.sync_api import Error as BrowserError

        def card(response):
            url = urlsplit(response.url)
            return (response.url.startswith(WEB + "/") and url.path == _DETAIL
                    and parse_qs(url.query).get("code") == [_CARD])

        try:
            with self.browser.new_context(locale="ru-RU") as guest:
                guest.set_default_timeout(10000)
                page = guest.new_page()
                select_delivery(page, place)
                with page.expect_response(card) as pending:
                    _open(page, f"{WEB}/product/{_CARD}/")
                _check_header(page, place)
                response = pending.value
                if not response.ok:
                    raise StoreError(f"HTTP {response.status}")
                params = parse_qs(urlsplit(response.url).query, keep_blank_values=True)
                ids = params.get("merchantId", [])
                if len(ids) != 1 or not re.fullmatch("[1-9][0-9]{0,8}", ids[0]):
                    raise StoreError("Ашан не подтвердил продавца для адреса")
                client, _ = _catalog(response.json(), int(ids[0]))
                if params.get("storeId", [str(client.store_id)]) != [str(client.store_id)]:
                    raise StoreError("Ашан вернул другой магазин доставки")
                client.delivery_address = place
                return client, place
        except (BrowserError, ValueError, RecursionError):
            raise StoreError("Ашан не подтвердил адрес или магазин доставки") from None
