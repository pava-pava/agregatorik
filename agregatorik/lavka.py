"""Opt-in Moscow guest catalog. Coordinates select the catalog, not a confirmed depot."""

import json
import re
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from http.cookiejar import CookieJar
from urllib import error, request

from .model import PACK, Offer, base, norm, relevant
from .stores import StoreError, geocode_moscow


_SITE = "https://lavka.yandex.ru"


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class LavkaClient:
    """One local guest session. No account credentials or persistent cookies."""

    def __init__(self):
        self._opener = request.build_opener(_NoRedirect(), request.HTTPCookieProcessor(CookieJar()))
        self._tokens = {}

    def _read(self, path, body=None):
        headers = {"User-Agent": "Agregatorik/0.1 (read-only catalog)", "Accept-Language": "ru-RU"}
        content_type = "text/html" if body is None else "application/json"
        headers["Accept"] = content_type
        if body is not None:
            headers.update(self._tokens)
            headers.update({"Content-Type": content_type, "Origin": _SITE, "Referer": _SITE + "/",
                            "X-Lavka-Web-Locale": "ru-RU", "X-Lavka-Web-City": "213"})
        req = request.Request(_SITE + path, None if body is None else json.dumps(body).encode(), headers)
        try:
            with self._opener.open(req, timeout=12) as res:
                if res.status != 200 or res.headers.get_content_type() != content_type:
                    raise StoreError("сбой соединения с Лавкой: неожиданный ответ")
                raw = res.read(10_000_001)
                if len(raw) > 10_000_000:
                    raise StoreError("Слишком большой ответ Лавки")
            if body is None:
                props = re.search(rb"""<script\b[^>]*\bid=["']__page_props__-data["'][^>]*>(.*?)</script>""",
                                  raw, re.I | re.S)
                if not props:
                    raise StoreError("сбой соединения с Лавкой: гостевая витрина недоступна")
                raw = props[1]
            data = json.loads(raw, parse_float=Decimal)
        except error.HTTPError as exc:
            exc.close()
            raise StoreError(f"HTTP {exc.code}") from exc
        except (OSError, HTTPException) as exc:
            raise StoreError("сбой соединения с Лавкой") from exc
        except (ValueError, RecursionError, InvalidOperation) as exc:
            raise StoreError("Некорректный JSON Лавки") from exc
        if not isinstance(data, dict):
            raise StoreError("Некорректный ответ Лавки")
        return data

    def _catalog(self, path, location, **params):
        if not self._tokens:
            page = self._read("/")
            tokens = {"X-Csrf-Token": page.get("authProxyCsrfToken"), "X-Csrf-Token-Bff": page.get("csrfToken")}
            if not all(isinstance(t, str) and re.fullmatch(r"[!-~]{1,4096}", t) for t in tokens.values()):
                raise StoreError("сбой соединения с Лавкой: гостевая сессия недоступна")
            self._tokens = tokens
        data = self._read("/api/v1/providers/" + path, {"position": {"location": location}, **params})
        if data.get("error") or data.get("code"):
            raise StoreError("сбой соединения с Лавкой: каталог недоступен")
        return data

    def search(self, query, location):
        return self._catalog("search/v3/lavka", location, text=query, productsLimit=20,
                             subcategoriesLimit=0, isSupermarket=False)

    def details(self, slug, location):
        return self._catalog("v1/product", location, productId=slug).get("product")


def _rows(data):
    layout, products = data.get("layoutItems"), data.get("cacheProducts")
    if not isinstance(layout, list) or not isinstance(products, list):
        raise StoreError("Некорректная выдача Лавки")
    by_id = {}
    for row in products:
        if not isinstance(row, dict) or not isinstance(row.get("type"), str):
            raise StoreError("Некорректная карточка Лавки")
        if row["type"] == "good":
            key = row.get("id")
            if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{24,64}", key) or key in by_id:
                raise StoreError("Неоднозначный артикул Лавки")
            by_id[key] = row
    seen = set()
    for slot in layout:
        if not isinstance(slot, dict) or not isinstance(slot.get("type"), str):
            raise StoreError("Некорректная выдача Лавки")
        # Only direct hits from the requested regular catalog, never nested recommendations.
        if slot["type"] != "good" or slot.get("isSupermarket") is True:
            continue
        if slot.get("depotType") != "regular" or slot.get("isSupermarket") is not False:
            raise StoreError("Лавка не подтвердила тип витрины")
        key = slot.get("id")
        if not isinstance(key, str) or key not in by_id:
            raise StoreError("В выдаче Лавки не хватает карточки")
        if key not in seen:
            seen.add(key)
            yield by_id[key]


def _money(value):
    if type(value) not in (int, Decimal) or not 0 < value <= 100_000_000:
        return None
    if isinstance(value, Decimal) and value.as_tuple().exponent < -2:
        return None
    return int(value * 100)


def _price(row):
    current = _money(row.get("currentPrice"))
    promo = row.get("discountPricing")
    if row.get("currency", "RUB") != "RUB":
        return None, ""
    if (promo is None and row.get("oldPrice") is None and not row.get("stickersV2")
            and not row.get("oldPriceSigned") and not row.get("oldPriceTemplate")
            and row.get("currentPriceSigned") == str(row.get("currentPrice"))):
        return current, ""
    if isinstance(promo, dict) and current:
        categories = promo.get("discountAnalyticsCategories")
        if isinstance(categories, list) and len(categories) == 1 and isinstance(categories[0], dict):
            kind = categories[0].get("discountType")
            if (kind == "suppliers_discounts" and not categories[0].get("category")
                    and not promo.get("discountCategory") and not promo.get("promoLabels")):
                return current, ""
            if (kind == "menu_discount_for_beginners"
                    and promo.get("discountCategory") == "discount_for_beginners"):
                regular = _money(row.get("oldPrice"))
                if regular and regular > current and row.get("currentPriceSigned") == str(row["oldPrice"]):
                    return regular, "Без скидки на первый заказ"
    return None, "Условия скидки не подтверждены"


def _limit(value):
    if type(value) is int and 0 <= value <= 1_000_000:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value):
        return int(value)
    return None


class _Unavailable(StoreError):
    """Continue looking for other packs that cover this line."""


def _offer(need, row, pid):
    name = row.get("longTitle") or row.get("title")
    if not isinstance(name, str) or not name.strip():
        raise StoreError("Лавка не вернула название товара")
    name = " ".join(name.replace("\xad", "").split())
    if not relevant(need.query, name):
        return None
    maximum, limit = _limit(row.get("maxAmount")), _limit(row.get("quantityLimit"))
    if row.get("available") is False or row.get("comingSoon") is True or 0 in (maximum, limit):
        raise _Unavailable("Товар отсутствует в Лавке")
    options = row.get("options")
    if (row.get("assortmentType") != "regular" or row.get("hasModifiers") is not False
            or not isinstance(options, dict) or options.get("quantityType") != "unit"
            or options.get("pricePerCount") != "1" or _limit(row.get("baseStep")) != 1
            or _limit(row.get("incrementStep")) != 1):
        raise _Unavailable("Лавка не подтвердила продажу целыми упаковками")
    display = row.get("amount")
    match = PACK.fullmatch(norm(display).rstrip(".")) if isinstance(display, str) else None
    if not match:
        raise _Unavailable("Неизвестная фасовка Лавки")
    try:
        amount, unit = base(match[2], match[3])
        amount *= int(match[1] or 1)
    except (ValueError, InvalidOperation) as exc:
        raise _Unavailable("Некорректная фасовка Лавки") from exc
    if not 0 < amount <= 100_000 or _limit(options.get("incrementStep")) != amount:
        raise _Unavailable("Некорректная фасовка Лавки")
    if need.unit == unit:
        count = (need.amount + amount - 1) // amount
    elif need.unit == "уп":
        count = need.amount
    else:
        return None
    if any(n is not None and count > n for n in (maximum, limit)):
        raise _Unavailable("Недостаточно товара в Лавке")
    available = (True if row.get("available") is True and row.get("comingSoon") is False
                 and maximum is not None and limit is not None else None)
    price, promotion = _price(row)
    return Offer(pid, name, count, price * count if price else None, amount * count, unit, None,
                 promotion=promotion, available=available, stock_limit=maximum, max_qty_per_order=limit,
                 sale_step=1, regular_unit_cost=price)


class LavkaCatalogAdapter:
    def __init__(self, spec, client):
        self.spec = spec
        self.client = client
        self.location = None
        self._products = {}

    def resolve(self, address):
        self.location = None
        self._products.clear()
        lat, lon, resolved = geocode_moscow(address)
        self.location = (lon, lat)
        return self.location, resolved

    def _check_location(self, store_id):
        if self.location is None or store_id != self.location:
            raise StoreError("Другой адрес каталога Лавки")

    def offers(self, need, store_id, *, include_images=False):
        self._check_location(store_id)
        found = []
        unavailable = None
        for row in _rows(self.client.search(need.query, store_id)):
            # A leading hex digit preserves the full variable-length ID, including leading zeroes.
            pid = int("1" + row["id"], 16)
            try:
                item = _offer(need, row, pid)
            except _Unavailable as exc:
                unavailable = exc
                continue
            if item is None:
                continue
            slug = row.get("deepLink")
            if not isinstance(slug, str) or not re.fullmatch("[a-z0-9_-]{1,180}", slug):
                raise StoreError("Некорректный код карточки Лавки")
            identity = (row["id"], slug, row["amount"])
            if self._products.setdefault(pid, identity) != identity:
                raise StoreError("Лавка вернула разные товары с одним артикулом")
            found.append(item)
        if not found and unavailable:
            raise unavailable
        return sorted(found, key=lambda o: (o.available is not True, o.cost is None, o.cost or 0, o.amount))[:5]

    def details(self, product_id, store_id):
        self._check_location(store_id)
        if type(product_id) is not int or product_id not in self._products:
            raise StoreError("Артикул не найден в выдаче Лавки")
        key, slug, amount = self._products[product_id]
        row = self.client.details(slug, store_id)
        if (not isinstance(row, dict) or row.get("type") != "good" or row.get("id") != key
                or row.get("deepLink") != slug or row.get("amount") != amount):
            raise StoreError("Лавка не подтвердила выбранный товар")
        return row

    def detail_offer(self, need, product_id, store_id):
        return _offer(need, self.details(product_id, store_id), product_id)
