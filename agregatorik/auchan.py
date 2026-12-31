"""Auchan catalog and opt-in guest handoff for an explicit merchant and shop."""

import json
import re
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from urllib import error, request
from urllib.parse import urlencode

from .model import Need, Offer, kopecks, pack_for_need, relevant
from .stores import StoreError


def _read_json(url, body=None):
    req = request.Request(url, data=body,
                          headers={"Accept": "application/json", "Content-Type": "application/json",
                                   "User-Agent": "Agregatorik/0.1 (read-only catalog)"})
    try:
        with request.urlopen(req, timeout=12) as res:
            if res.headers.get_content_type() != "application/json" or res.url != req.full_url:
                raise StoreError("сбой соединения: Ашан не подтвердил ответ каталога")
            payload = res.read(2_000_001)
            if len(payload) > 2_000_000:
                raise StoreError("Слишком большой ответ каталога Ашана")
            data = json.loads(payload, parse_float=Decimal)
    except error.HTTPError as exc:
        exc.close()
        raise StoreError(f"HTTP {exc.code}") from exc
    except (OSError, HTTPException) as exc:
        raise StoreError("сбой соединения с Ашаном") from exc
    except (ValueError, RecursionError, InvalidOperation) as exc:
        raise StoreError("Некорректный JSON каталога Ашана") from exc
    return data


class AuchanClient:
    def __init__(self, *, merchant_id, store_id):
        if any(type(n) is not int or n <= 0 for n in (merchant_id, store_id)):
            raise ValueError("Укажите номера продавца и магазина Ашана")
        self.merchant_id = merchant_id
        self.store_id = store_id
        self.delivery_address = None
        self.nearby = False

    def _read(self, path, body=None, **params):
        query = urlencode({"merchantId": self.merchant_id, **params})
        data = _read_json("https://www.auchan.ru/v1/" + path + "?" + query, body)
        if not isinstance(data, dict):
            raise StoreError("Некорректный ответ каталога Ашана")
        return data

    def search(self, query):
        data = self._read("search", json.dumps({"query": query}).encode(), page=1, perPage=60)
        groups = data.get("items")
        total = data.get("products_counter")
        if not isinstance(groups, list) or type(total) is not int:
            raise StoreError("Некорректная выдача Ашана")
        rows = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("products"), list):
                raise StoreError("Некорректная группа товаров Ашана")
            rows.extend(group["products"])
        if len(rows) != total:
            raise StoreError("Ашан не подтвердил полноту выдачи")
        if isinstance(data.get("meta"), dict) and data["meta"].get("digi_is_zero_query") is True:
            return []
        for row in rows:
            stock = row.get("stock") if isinstance(row, dict) else None
            if (not isinstance(stock, dict) or type(stock.get("storeId")) is not int
                    or stock["storeId"] != self.store_id):
                raise StoreError("Ашан не подтвердил магазин в поиске")
        return rows

    def details(self, code):
        row = self._read("catalog/product-detail", code=code)
        self.check_detail_store(row)
        return row

    def check_detail_store(self, row):
        if _selected_shop(row, self.merchant_id)["id"] != self.store_id:
            raise StoreError("Ашан не подтвердил магазин в карточке")


def _selected_shop(row, merchant_id):
    # Unlike search, detail uses stock.storeId for merchantId.
    stock = row.get("stock")
    shops = stock.get("shops") if isinstance(stock, dict) else None
    if (not isinstance(shops, list) or type(stock.get("storeId")) is not int
            or stock["storeId"] != merchant_id):
        raise StoreError("Ашан не подтвердил продавца в карточке")
    selected = [s for s in shops if isinstance(s, dict) and s.get("applied") is True]
    if (len(selected) != 1 or type(selected[0].get("id")) is not int
            or selected[0]["id"] <= 0):
        raise StoreError("Ашан не подтвердил магазин в карточке")
    if _number(selected[0].get("qty")) != _number(stock.get("qty")):
        raise StoreError("Остатки Ашана в карточке и магазине расходятся")
    return selected[0]


def _number(value):
    if type(value) not in (int, float, Decimal):
        return None
    n = Decimal(str(value))
    if n.is_finite() and 0 <= n <= 100_000_000 and n.as_tuple().exponent >= -6:
        return n
    return None


def _identity(row):
    code = row.get("code")
    if (any(type(row.get(key)) is not int or row[key] <= 0 for key in ("id", "productId"))
            or not isinstance(code, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,300}", code)):
        raise StoreError("Некорректный артикул Ашана")
    return row["id"], (row["productId"], code)


def _price(row, per):
    discount = row.get("discount")
    card = discount.get("is_pl_discount") if isinstance(discount, dict) else None
    if (discount is not None or row.get("oldPrice") is not None) and type(card) is not bool:
        return None, "Условия скидки не подтверждены"
    price = row.get("oldPrice" if card else "price")
    if not isinstance(price, dict) or price.get("currency") != "RUB" or price.get("per") != per:
        return None, ""
    value = _number(price.get("value"))
    if not value or value < Decimal("0.01") or value * 100 != int(value * 100):
        return None, ""
    if card:
        current = row.get("price")
        discounted = _number(current.get("value")) if isinstance(current, dict) else None
        if not discounted or discounted > value or current.get("currency") != "RUB":
            return None, ""
    return value * (10 if per == "weight_100g" else 1), "Цена без карты" if card else ""


def _photo(row):
    image = row.get("imageUrl", row.get("catalogImageUrl"))
    if isinstance(image, str) and re.fullmatch(r"https://www\.auchan\.ru/files/original/[0-9]+", image):
        return image
    return ""


class _Unavailable(StoreError):
    """A matching product cannot cover the list line. Try other matches."""


def _offer(need, row, name):
    stock = row["stock"]
    qty = _number(stock.get("qty"))
    if (row.get("active") is False or row.get("saleActive") is False
            or stock.get("not_available") is True or qty == 0):
        raise _Unavailable("Товар отсутствует в Ашане")
    available = (True if row.get("active") is True and row.get("saleActive", True) is True
                 and stock.get("not_available") is False and qty is not None else None)
    price = row.get("price") or row.get("oldPrice")
    per = price.get("per") if isinstance(price, dict) else None
    step = _number(row.get("basketStep"))
    weighted = per in ("weight_kg", "weight_100g")
    if not step or (not weighted and per != "item"):
        raise StoreError("Ашан не подтвердил единицу или шаг продажи")
    scale = 1000 if weighted else 1
    if step * scale != int(step * scale):
        raise StoreError("Некорректный шаг продажи Ашана")
    if weighted:
        if need.unit != "г":
            return None
        target, amount, unit = need.amount, 1, "г"
    else:
        pack = pack_for_need(name, row.get("package_display"), need)
        if pack is None:
            return None
        target, amount, unit = pack
    increment = int(step * scale)
    rounded = ((target + increment - 1) // increment) * increment
    count = Decimal(rounded) / scale
    if qty is not None and count > qty:
        raise _Unavailable("Недостаточно товара в Ашане")
    value, promotion = _price(row, per)
    return Offer(row["id"], name, float(count) if weighted else rounded,
                 kopecks(value * count) if value is not None else None, rounded * amount, unit,
                 float(qty) if qty is not None else None, weighted=weighted, promotion=promotion,
                 available=available, sale_step=float(step), image=_photo(row),
                 regular_unit_cost=kopecks(value) if value is not None else None)


class AuchanCatalogAdapter:
    def __init__(self, spec, client):
        self.spec = spec
        self.source = client
        self.client = client if isinstance(client, AuchanClient) else None
        self._codes = {}
        self._offers = []

    def resolve(self, address):
        self._codes.clear()
        self._offers.clear()
        self.client = None
        if isinstance(self.source, AuchanClient):
            raise StoreError("Для адреса нужен поиск доставки Ашана")
        self.client, place = self.source.resolve(address)
        return self.client.store_id, place

    def offers(self, need, store_id=None, *, include_images=False):
        if self.client is None or store_id is not None and store_id != self.client.store_id:
            raise StoreError("Другой магазин Ашана")
        found = {}
        unavailable = None
        for row in self.client.search(need.query):
            if not isinstance(row.get("name"), str) or not row["name"].strip():
                raise StoreError("Ашан не вернул название товара")
            if not relevant(need.query, row["name"]):
                continue
            pid, identity = _identity(row)
            reference = (identity, row.get("package_display"))
            if self._codes.setdefault(pid, reference) != reference:
                raise StoreError("Ашан вернул разные товары с одним артикулом")
            try:
                item = _offer(need, row, row["name"])
            except _Unavailable as exc:
                unavailable = exc
                continue
            if item is not None:
                found[pid] = item
        if not found and unavailable:
            raise unavailable
        choices = sorted(found.values(), key=lambda o: (o.available is not True, o.cost is None,
                                                         o.cost or 0, o.amount))[:5]
        self._offers.extend(choices)
        return choices

    def share(self, basket, browser):
        from .auchan_share import guest_link

        if self.client is None or self.client.nearby:
            raise StoreError("Доставка из ближайшего магазина Ашана не подтверждена")
        selected = basket.selected
        if not selected or any(not any(item is offer for offer in self._offers) for item in selected):
            raise StoreError("Выберите товары из текущей выдачи Ашана")
        lines = []
        for pid, count in basket.quantities.items():
            row = self.details(pid)
            items = [item for item in selected if item.pid == pid]
            weighted = items[0].weighted
            amount = int(Decimal(str(count)) * 1000) if weighted else count
            need = Need(row["title"], amount, "г" if weighted else "уп")
            current = _offer(need, row, row["title"])
            if (not current or current.available is not True or current.count != count
                    or current.amount != sum(item.amount for item in items)
                    or current.cost != sum(item.cost for item in items)
                    or any((item.name, item.unit, item.weighted, item.sale_step, item.regular_unit_cost)
                           != (current.name, current.unit, current.weighted, current.sale_step,
                               current.regular_unit_cost) for item in items)):
                raise StoreError("Товар или цена Ашана изменились. Повторите поиск")
            lines.append((row["code"], current))
        return guest_link(browser, lines, self.client)

    def details(self, product_id, store_id=None):
        if self.client is None or store_id is not None and store_id != self.client.store_id:
            raise StoreError("Другой магазин Ашана")
        if type(product_id) is not int or product_id not in self._codes:
            raise StoreError("Артикул не найден в выдаче Ашана")
        identity, display = self._codes[product_id]
        row = self.client.details(identity[1])
        if (_identity(row) != (product_id, identity) or not isinstance(row.get("title"), str)
                or not row["title"].strip()):
            raise StoreError("Ашан не подтвердил выбранный товар")
        return {"package_display": display, **row}

    def detail_offer(self, need, product_id, store_id=None):
        row = self.details(product_id, store_id)
        return _offer(need, row, row["title"])

    def photo(self, product_id, store_id=None):
        return _photo(self.details(product_id, store_id))
