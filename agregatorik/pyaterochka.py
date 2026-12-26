"""Read-only Pyaterochka delivery catalog; live activation is gated by STORES.

The API routes and fields were observed in a manually prepared guest browser.
The ordinary HTTP client currently receives 403; tests inject fixture responses.
"""

import html
import http.cookiejar
import json
import re
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from urllib import error, request
from urllib.parse import urlencode, urlsplit

from .model import DEFAULT_KG, Offer, PACK, base, kopecks, norm, relevant
from .stores import StoreError, _address_key, _address_parts, _format_address


WEB = "https://5ka.ru"
API = "https://5d.5ka.ru/api"
MAX_JSON_BYTES = 2_000_000
SEARCH_PAGE_SIZE = 20
MAX_SEARCH_REQUESTS = 100


def _decimal(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    try:
        number = Decimal(str(value).replace(",", "."))
        return number if number.is_finite() and 0 <= number <= 100_000_000 else None
    except InvalidOperation:
        return None


def _positive(value):
    number = _decimal(value)
    return number if number and number > 0 else None


def _plu(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9][0-9]{0,17}", str(value)):
        raise StoreError("Пятёрочка вернула некорректный артикул")
    return int(value)


def _sap(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9]{1,20}", value):
        raise StoreError("Пятёрочка не подтвердила магазин доставки")
    return value


class PyaterochkaClient:
    def __init__(self, opener=None):
        self.opener = opener or request.build_opener(
            request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def _get(self, url, **params):
        req = request.Request(url + ("?" + urlencode(params) if params else ""), headers={
            "Accept": "application/json", "User-Agent": "Agregatorik/0.1 (read-only catalog)",
        })
        try:
            with self.opener.open(req, timeout=12) as response:
                if response.headers.get_content_type() != "application/json":
                    raise StoreError("сбой соединения: Пятёрочка вернула ответ не в формате JSON")
                payload = response.read(MAX_JSON_BYTES + 1)
                if len(payload) > MAX_JSON_BYTES:
                    raise StoreError("Слишком большой ответ каталога Пятёрочки")
                return json.loads(payload)
        except error.HTTPError as exc:
            exc.close()
            raise StoreError(f"HTTP {exc.code}") from exc
        except OSError as exc:
            raise StoreError("сбой соединения с Пятёрочкой") from exc
        except (ValueError, UnicodeError) as exc:
            raise StoreError("Некорректный JSON каталога Пятёрочки") from exc

    def geocode(self, address):
        return self._get(WEB + "/api/maps/geocode/", geocode=address)

    def delivery_store(self, lat, lon):
        return self._get(API + "/orders/v1/orders/stores/", lat=lat, lon=lon)

    def resolve_delivery(self, requested):
        lat, lon, resolved = _exact_address(self.geocode(requested), requested)
        store = self.delivery_store(lat, lon)
        if not isinstance(store, dict) or store.get("has_delivery") is not True:
            raise StoreError("Пятёрочка не подтвердила доставку по адресу")
        return _sap(store.get("sap_code")), resolved

    def search(self, query, store_id):
        url = API + f"/catalog/v3/stores/{_sap(store_id)}/search"
        products, categories = {}, {}
        offset = 0
        first_page = None
        for _ in range(MAX_SEARCH_REQUESTS):
            page = self._get(url, q=query, mode="delivery", offset=offset,
                             limit=SEARCH_PAGE_SIZE, include_restrict="true")
            rows = page.get("products") if isinstance(page, dict) else None
            if not isinstance(rows, list) or len(rows) > SEARCH_PAGE_SIZE:
                raise StoreError("Пятёрочка вернула некорректный ответ поиска")
            if first_page is None:
                first_page = page
            for category in page.get("categories") or []:
                if isinstance(category, dict) and isinstance(category.get("id"), str):
                    categories.setdefault(category["id"], category)
            if not rows:
                return {**first_page, "products": list(products.values()),
                        "categories": list(categories.values())}
            count = len(products)
            for row in rows:
                if not isinstance(row, dict):
                    raise StoreError("Пятёрочка вернула некорректную карточку товара")
                products.setdefault(_plu(row.get("plu")), row)
            if len(products) == count:
                raise StoreError("Пятёрочка повторила товары на следующей странице поиска")
            offset += len(rows)
        raise StoreError("Пятёрочка не подтвердила конец выдачи в пределах 100 запросов")

    def categories(self, store_id):
        rows = self._get(API + f"/catalog/v2/stores/{_sap(store_id)}/categories",
                         mode="delivery", include_restrict="true", include_subcategories=1)
        if not isinstance(rows, list):
            raise StoreError("Пятёрочка вернула некорректное дерево категорий")
        return rows

    def category_products(self, category_id, store_id):
        if not isinstance(category_id, str) or not re.fullmatch(r"[A-Za-z0-9]{1,32}", category_id):
            raise StoreError("Некорректный идентификатор категории Пятёрочки")
        page = self._get(API + f"/catalog/v2/stores/{_sap(store_id)}/categories/{category_id}/products",
                         mode="delivery", offset=0, limit=SEARCH_PAGE_SIZE, include_restrict="true")
        if not isinstance(page, dict) or not isinstance(page.get("products"), list):
            raise StoreError("Пятёрочка вернула некорректный ответ категории")
        return page

    def details(self, product_id, store_id):
        return self._get(API + f"/catalog/v2/stores/{_sap(store_id)}/products/{_plu(product_id)}",
                        mode="delivery", include_restrict="true")


def _exact_address(payload, requested):
    try:
        members = payload["response"]["GeoObjectCollection"]["featureMember"]
        geo = members[0]["GeoObject"]
        meta = geo["metaDataProperty"]["GeocoderMetaData"]
        resolved = meta["Address"]["formatted"]
        if meta["precision"] != "exact" or "москва" not in resolved.casefold():
            raise ValueError
        original = _address_parts(requested)
        found = _address_parts(resolved)
        if _address_key(original[0]) != _address_key(found[0]) or original[1:] != found[1:]:
            raise ValueError
        lon, lat = map(Decimal, geo["Point"]["pos"].split())
        if not (lon.is_finite() and lat.is_finite() and 54 < lat < 57 and 36 < lon < 39):
            raise ValueError
        return lat, lon, resolved
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, InvalidOperation, StoreError) as exc:
        raise StoreError("Пятёрочка не подтвердила точный московский адрес") from exc


def _price_fields(row, weighted):
    prices = row.get("prices")
    signature = ""
    ambiguous = False
    if isinstance(prices, dict):
        regular = _positive(prices.get("regular"))
        discount = _positive(prices.get("discount"))
        cpd = _positive(prices.get("cpd_promo_price"))
        ambiguous = discount is not None and cpd is not None and discount != cpd
        discount = discount or cpd
    elif isinstance(prices, list):
        placements = {item.get("placement_type"): item.get("value") for item in prices
                      if isinstance(item, dict) and isinstance(item.get("placement_type"), str)}
        regular = _positive(placements.get("regular_primary")) or _positive(placements.get("regular_secondary"))
        discount = _positive(placements.get("promotional_primary")) or _positive(placements.get("promo_primary"))
        signature = placements.get("price_signature") or ""
    else:
        raise StoreError("Пятёрочка вернула неизвестный формат цены")
    promo = row.get("promo")
    rebate = promo.get("rebate") if isinstance(promo, dict) else None
    minimum = _positive(rebate.get("units_to_activate")) if isinstance(rebate, dict) else None
    match = re.fullmatch(r"от\s+([1-9][0-9]*)\s*шт\.?", str(signature).strip(), re.I)
    signature_minimum = _positive(match.group(1)) if match else None
    if signature and (signature_minimum is None or minimum is not None and minimum != signature_minimum):
        minimum = None
    elif minimum is None:
        minimum = signature_minimum
    # Only the observed quantity-of-pieces promotion is established; do not apply loyalty/weight offers.
    if ambiguous or weighted or minimum is not None and minimum != minimum.to_integral_value():
        minimum = None
    if discount is not None and regular is not None and discount >= regular:
        discount, minimum = None, None
    if discount is None:
        minimum = None
    return regular, discount, minimum


def _photo(row):
    images = row.get("image_links")
    if not isinstance(images, dict):
        media = row.get("media")
        images = media.get("image_links") if isinstance(media, dict) else None
    if not isinstance(images, dict):
        return ""
    for key in ("normal", "small"):
        urls = images.get(key)
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list):
            continue
        for image in urls:
            if not isinstance(image, str) or len(image) > 2000:
                continue
            try:
                url = urlsplit(image)
                host = url.hostname or ""
                if (url.scheme == "https" and url.netloc == host and url.path
                        and (host in ("5ka.ru", "x5.ru", "catalog-images.x5static.net")
                             or host.endswith((".5ka.ru", ".x5.ru")))):
                    return image
            except ValueError:
                continue
    return ""


def _round_qty(target, step, minimum, initial):
    start = initial or step
    target = max(target, minimum or start, start)
    return start + ((target - start) / step).to_integral_value(rounding=ROUND_CEILING) * step


def _pack_size(row, name):
    for text in (row.get("property_clarification"), name):
        if isinstance(text, str) and (pack := PACK.search(norm(text))):
            amount, unit = base(pack[2], pack[3])
            return amount * int(pack[1] or 1), unit
    return 1, "уп"


def normalize_offer(need, row):
    if not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"].strip():
        raise StoreError("Пятёрочка вернула некорректную карточку товара")
    pid = _plu(row.get("plu"))
    name = " ".join(html.unescape(row["name"]).split())
    available = row.get("is_available")
    available = available if type(available) is bool else None
    stock_limit = _decimal(row.get("stock_limit"))
    maximum = _decimal(row.get("max_qty_per_order"))
    if available is False or stock_limit == 0 or maximum == 0:
        return None
    uom = str(row.get("uom", "")).casefold().strip().rstrip(".")
    weighted = uom in ("кг", "kg", "kgm")
    if not weighted and uom not in ("шт", "pc", "pcs", "pce", "ea", "piece", "pieces", "st"):
        raise StoreError("Пятёрочка вернула неизвестную единицу продажи")
    step = _positive(row.get("step"))
    if step is None:
        raise StoreError("Пятёрочка не подтвердила шаг продажи")
    minimum = _positive(row.get("min_weight")) if weighted else None
    initial = _positive(row.get("initial_weight_step")) if weighted else None
    if weighted:
        for field, quantity in (("step", step), ("min_weight", minimum), ("initial_weight_step", initial)):
            if row.get(field) is not None and (quantity is None or quantity * 1000 != (quantity * 1000).to_integral_value()):
                raise StoreError("Пятёрочка вернула некорректный весовой шаг")
        if need.unit != "г":
            return None
        count = _round_qty(Decimal(need.amount) / 1000, step, minimum, initial)
        amount, unit = count * 1000, "г"
    else:
        if step != step.to_integral_value():
            raise StoreError("Некорректный штучный шаг Пятёрочки")
        per, unit = _pack_size(row, name)
        if need.unit == unit:
            target = Decimal(need.amount) / per
        elif need.unit == "уп" or (need.unit == "шт" and need.query.split()[0] not in DEFAULT_KG
                                   and "яйц" not in need.query):
            target = Decimal(need.amount)
        else:
            return None
        count = _round_qty(target, step, None, None)
        amount = per * count
    if amount != amount.to_integral_value() or amount <= 0:
        raise StoreError("Пятёрочка вернула некорректное количество продажи")
    if any(limit is not None and count > limit for limit in (stock_limit, maximum)):
        return None
    regular, discount, threshold = _price_fields(row, weighted)
    regular_cost = kopecks(regular) if regular is not None else None
    promo_cost = kopecks(discount) if discount is not None else None
    current = promo_cost if available is True and threshold is not None and count >= threshold else regular_cost
    condition = (f"От {threshold:g} шт." if threshold is not None else "Условия скидки не подтверждены") if discount is not None else ""
    return Offer(pid, name, float(count) if weighted else int(count),
                 kopecks(Decimal(current) * count / 100) if current is not None else None, int(amount), unit, None,
                 weighted=weighted, promotion=condition, image=_photo(row),
                 promo_unit_cost=promo_cost,
                 available=available, stock_limit=float(stock_limit) if stock_limit is not None else None,
                 max_qty_per_order=float(maximum) if maximum is not None else None, sale_step=float(step),
                 min_sale_qty=float(minimum) if minimum is not None else None,
                 initial_sale_qty=float(initial) if initial is not None else None,
                 regular_unit_cost=regular_cost,
                 promo_min_qty=float(threshold) if threshold is not None else None)


class PyaterochkaCatalogAdapter:
    def __init__(self, spec, client=None):
        self.spec = spec
        self.client = client if client is not None else PyaterochkaClient()
        self.store_id = None

    def resolve(self, address):
        self.store_id = None
        requested = _format_address(_address_parts(address))
        store_id, resolved = self.client.resolve_delivery(requested)
        self.store_id = _sap(store_id)
        return self.store_id, resolved

    def _check_store(self, store_id):
        if self.store_id is None or store_id != self.store_id:
            raise StoreError("Не подтверждён магазин доставки Пятёрочки")

    def offers(self, need, store_id, *, include_images=False):
        self._check_store(store_id)
        result = self.client.search(need.query, store_id)
        if not isinstance(result, dict) or not isinstance(result.get("products"), list):
            raise StoreError("Пятёрочка вернула некорректный ответ поиска")
        found = []
        for row in result["products"]:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                raise StoreError("Пятёрочка вернула некорректную карточку товара")
            if relevant(need.query, row["name"]) and (candidate := normalize_offer(need, row)) is not None:
                found.append(candidate)
        return sorted(found, key=lambda offer: (offer.cost is None, offer.cost or 0, offer.amount))[:5]

    def categories(self, store_id):
        self._check_store(store_id)
        return self.client.categories(store_id)

    def category_products(self, category_id, store_id):
        self._check_store(store_id)
        return self.client.category_products(category_id, store_id)

    def details(self, product_id, store_id):
        self._check_store(store_id)
        row = self.client.details(product_id, store_id)
        if not isinstance(row, dict) or _plu(row.get("plu")) != product_id:
            raise StoreError("Пятёрочка вернула другой артикул")
        return row

    def detail_offer(self, need, product_id, store_id):
        return normalize_offer(need, self.details(product_id, store_id))

    def photo(self, product_id, store_id):
        return _photo(self.details(product_id, store_id))
