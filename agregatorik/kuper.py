"""Read-only Kuper Fulfillment snapshot for one retailer and one shop."""

import json
import re
from decimal import ROUND_DOWN, Decimal
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlencode
from uuid import UUID

from .model import NUM, Offer, kopecks, pack_for_need, relevant
from .stores import StoreError, geocode_moscow


def _sku(value):
    # Products may use decimal strings where Stocks and prices uses numbers.
    if type(value) not in (str, int) or not re.fullmatch(r"[1-9][0-9]{0,17}", str(value)):
        raise StoreError("Некорректный артикул Купера")
    return int(value)


def _rows(feed, retailer, store_id=None):
    data = feed.get("data") if isinstance(feed, dict) else None
    if (not isinstance(data, dict) or feed.get("status") != "OK"
            or not isinstance(data.get("products"), list)):
        raise StoreError("Некорректная выгрузка Купера")
    if data.get("retailer") != retailer or data.get("storeId") != store_id:
        raise StoreError("Выгрузка Купера для другого продавца или магазина")
    seen = set()
    for row in data["products"]:
        if not isinstance(row, dict):
            raise StoreError("Некорректная строка выгрузки Купера")
        pid = _sku(row.get("id"))
        if pid in seen:
            raise StoreError("Повтор артикула в выгрузке Купера")
        seen.add(pid)
        sku = row.get("productId")
        yield pid, 0 if str(sku) == "0" else _sku(sku), row


def _price(row):
    price = row.get("pricePerUnit")
    if not isinstance(price, dict) or price.get("ccy") != "RUB":
        return None
    value = price.get("value")
    if type(value) is int and 0 < value <= 100_000_000:
        return value
    return None


def _package(name, unit):
    # "6 шт × 500 мл" and "500 мл × 6" cover either six items or three litres.
    pieces = r"(?P<count>\d+)(?:\s*шт\.?)?"
    size = rf"(?P<size>{NUM}\s*(?:кг|мл|гр?|л))"
    for first, last in ((pieces, size), (size, pieces)):
        match = re.search(rf"(?<![\d.,]){first}\s*[*хx×]\s*{last}\b(?![.,]\d)", name, re.I)
        if match:
            count = match["count"]
            replacement = count + " шт" if unit == "шт" else count + "×" + match["size"]
            return name[:match.start()] + replacement + name[match.end():]
    return name


class KuperClient:
    def __init__(self, *, retailer, store_id, products, prices, client_token=None, kg_steps_g=None):
        if (not isinstance(retailer, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,255}", retailer)
                or not isinstance(store_id, str) or str(UUID(store_id)) != store_id or not UUID(store_id).int):
            raise ValueError("Укажите продавца и UUID магазина Купера")
        if client_token is not None and (not isinstance(client_token, str)
                                         or not re.fullmatch(r"[!-~]{1,255}", client_token)):
            raise ValueError("Некорректный токен клиента Купера")
        self.retailer = retailer
        self.store_id = store_id
        self._token = client_token
        # The feeds alone do not specify a weight step or stock scale.
        self.kg_steps_g = dict(kg_steps_g or {})
        if any(type(pid) is not int or pid <= 0 or type(step) is not int or not 1 <= step <= 100_000
               for pid, step in self.kg_steps_g.items()):
            raise ValueError("Укажите шаг продажи в целых граммах для артикула продавца")
        stocks = {pid: (sku, row) for pid, sku, row in _rows(prices, retailer, store_id)}
        self.items = {}
        for pid, sku, product in _rows(products, retailer):
            name = product.get("name")
            if not isinstance(name, str) or not name.strip() or len(name) > 1024:
                raise StoreError("В каталоге Купера нет названия товара")
            if pid not in stocks:
                continue  # The retailer-wide catalog includes other shops.
            stock_sku, stock = stocks[pid]
            if stock_sku != sku:
                raise StoreError("Артикулы карточки Купера и остатка расходятся")
            restricted = any(product.get(key) for key in (
                "isOptions", "isCombo", "optionGroups", "is_options", "is_combo", "option_groups",
                "saleConditions",
            ))
            self.items[pid] = (name.strip(), product.get("productType"), sku, restricted,
                               stock.get("quantity"), _price(stock))

    def resolve(self, address):
        if self._token is None:
            raise StoreError("Для проверки адреса нужен партнёрский доступ Купера")
        try:
            lat, lon, place = geocode_moscow(address)
        except (HTTPException, OSError, RecursionError) as exc:
            raise StoreError("не удалось определить координаты адреса") from exc
        query = urlencode(dict(lat=lat, lon=lon, shipping_method="delivery",
                               retailer_id=self.retailer, include="retailer"))
        # No redirects: Client-Token must stay on the production API host.
        connection = HTTPSConnection("api.kuper.ru", timeout=12)
        try:
            connection.request("GET", "/api/integrations/v1/stores?" + query,
                               headers={"Api-Version": "3.0", "Client-Token": self._token})
            with connection.getresponse() as response:
                if response.status != 200:
                    raise StoreError(f"HTTP {response.status}")
                body = response.read(2_000_001)
                if len(body) > 2_000_000 or response.headers.get_content_type() != "application/json":
                    raise StoreError("Некорректный ответ Купера о магазинах")
                shops = json.loads(body)
        except (OSError, HTTPException) as exc:
            raise StoreError("сбой соединения с Купером") from exc
        except (ValueError, RecursionError) as exc:
            raise StoreError("Некорректный JSON магазинов Купера") from exc
        finally:
            connection.close()
        if not isinstance(shops, list) or not all(
                isinstance(s, dict) and isinstance(s.get("id"), str) and s["id"] for s in shops):
            raise StoreError("Некорректный список магазинов Купера")
        matches = [s for s in shops if s["id"] == self.store_id]
        if len(matches) != 1 or not isinstance(matches[0].get("retailer"), dict) or (
                matches[0]["retailer"].get("slug") != self.retailer):
            raise StoreError("Купер не подтвердил доставку из выбранного магазина по адресу")
        methods = matches[0].get("shipping_methods")
        if not isinstance(methods, list) or not any(
                isinstance(m, dict) and m.get("type") in ("by_courier", "on_demand") for m in methods):
            raise StoreError("Купер не подтвердил курьерскую доставку")
        return self.store_id, place


class _Unavailable(StoreError):
    """Another matching item may still cover this need."""


class KuperCatalogAdapter:
    def __init__(self, spec, client):
        self.spec = spec
        self.client = client

    def resolve(self, address):
        return self.client.resolve(address)

    def detail_offer(self, need, product_id, store_id=None):
        if store_id is not None and store_id != self.client.store_id:
            raise StoreError("Другой магазин Купера")
        if type(product_id) is not int or product_id not in self.client.items:
            raise StoreError("Артикул не найден в каталоге Купера")
        name, kind, sku, restricted, qty, price = self.client.items[product_id]
        if not sku:
            raise _Unavailable("У товара нет карточки Купера")
        if restricted:
            raise _Unavailable("Нужно проверить условия продажи в Купере")
        if (type(qty) not in (int, float, Decimal) or not Decimal(str(qty)).is_finite()
                or not 0 <= qty <= 100_000_000):
            qty = None
        if qty == 0:
            raise _Unavailable("Товар отсутствует в магазине Купера")
        weighted = kind == "Весовой"
        if weighted:
            if need.unit != "г":
                return None
            step = self.client.kg_steps_g.get(product_id)
            if step is None:
                raise _Unavailable("Купер не подтвердил шаг продажи и единицы веса")
            amount = (need.amount + step - 1) // step * step
            count = Decimal(amount) / 1000
            unit = "г"
            sale_step = step / 1000
            if qty is not None:
                # Basket combines duplicate rows in whole grams. Never round stock up.
                qty = Decimal(str(qty)).quantize(Decimal("0.001"), rounding=ROUND_DOWN)
        elif kind == "Штучный":
            pack = pack_for_need(_package(name, need.unit), None, need)
            if pack is None:
                return None
            count, per, unit = pack
            amount = count * per
            sale_step = 1
            if qty is not None and qty != int(qty):
                qty = None
        else:
            raise _Unavailable("Единица продажи Купера не подтверждена")
        if qty is not None and count > Decimal(str(qty)):
            raise _Unavailable("Недостаточно товара в магазине Купера")
        return Offer(product_id, name, float(count) if weighted else count,
                     kopecks(price * count / Decimal(100)) if price else None, amount, unit,
                     float(qty) if qty is not None else None, weighted=weighted,
                     available=True if qty is not None else None, regular_unit_cost=price,
                     sale_step=sale_step)

    def offers(self, need, store_id=None, *, include_images=False):
        found = []
        unavailable = None
        for pid, row in self.client.items.items():
            if not relevant(need.query, row[0]):
                continue
            try:
                item = self.detail_offer(need, pid, store_id)
            except _Unavailable as exc:
                unavailable = exc
                continue
            if item is not None:
                found.append(item)
        if not found and unavailable:
            raise unavailable
        return sorted(found, key=lambda o: (o.available is not True, o.cost is None, o.cost or 0, o.amount))[:5]
