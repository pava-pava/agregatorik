"""Read-only Magnit pilot over public category and product pages of one shop."""

import gzip
import io
import json
import re
import zlib
from http.client import HTTPException, HTTPSConnection

from .model import Offer, kopecks, pack_for_need, relevant
from .stores import StoreError


def _html(path):
    conn = HTTPSConnection("magnit.ru", timeout=12)
    try:
        conn.request("GET", path, headers={"Accept": "text/html", "Accept-Encoding": "gzip",
                                           "User-Agent": "Agregatorik/0.1 (read-only catalog)"})
        res = conn.getresponse()
        if res.status != 200:
            raise StoreError(f"HTTP {res.status}")
        if res.headers.get_content_type() != "text/html":
            raise StoreError("сбой соединения с Магнитом: неожиданный ответ")
        raw = res.read(4_000_001)
        if len(raw) <= 4_000_000 and res.headers.get("Content-Encoding") == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                raw = stream.read(4_000_001)
        if len(raw) > 4_000_000:
            raise StoreError("Слишком большой ответ Магнита")
        return raw
    except (OSError, EOFError, HTTPException, zlib.error) as exc:
        raise StoreError("сбой соединения с Магнитом") from exc
    finally:
        conn.close()


def _page(path, shop_code, pid=None):
    script = re.search(rb'<script\b[^>]*\bid="__NUXT_DATA__"[^>]*>(.*?)</script>', _html(path), re.S)
    if not script:
        raise StoreError("сбой соединения с Магнитом: витрина недоступна")

    # Nuxt stores references as array indices. Follow only the requested data
    # block, never recommendations, user state or unrelated product shelves.
    def value(index):
        if type(index) is not int or not -1 <= index < len(table):
            raise StoreError("Некорректная ссылка в данных Магнита")
        return None if index == -1 else table[index]

    def fields(mapping):
        return {key: value(index) for key, index in mapping.items()}

    def product(row):
        # Keep comparable values only. Nested ratings contain page-local indices.
        keys = ("id", "price", "quantity", "weighted", "badges")
        if pid is None:
            keys += ("title", "link", "image", "isPromo")
        else:
            keys += ("name", "storeCode", "isMissing", "pickupOnly", "gallery")
            if "isPromo" in row:
                keys += ("isPromo",)
        item = {key: value(row.get(key, -1)) for key in keys}
        item["weighted"] = fields(item["weighted"])
        if not isinstance(item["badges"], list):
            raise StoreError("Магнит не подтвердил условия цены")
        item["badges"] = [fields(value(i))["text"] for i in item["badges"]]
        if pid is not None:
            item["gallery"] = [fields(value(i)) for i in item["gallery"]]
        return item

    try:
        table = json.loads(script[1])
        marker, root = table[0]
        state = value(root)
        wrapper, data = value(state["data"])
        if (marker != "ShallowReactive" or wrapper != marker or value(state["serverRendered"]) is not True
                or value(state["path"]) != path):
            raise StoreError("Магнит не подтвердил страницу")
        blocks = value(data)
        trees = [k for k in blocks if k.startswith("category-trees:")]
        if trees != [f"category-trees:{shop_code}:dostavka:3"] or value(blocks[trees[0]]) is not True:
            raise StoreError("Магнит не подтвердил магазин")
        key = "goods-search:magnit:0:" if pid is None else f"goods-detail:0:{pid}:{shop_code}:dostavka:3:"
        block, = [value(i) for k, i in blocks.items() if k.startswith("magnit-personal:" + key)]
        if pid is not None:
            return product(block)
        result = fields(block)
        if not isinstance(result["goods"], list):
            raise StoreError("Некорректный список товаров Магнита")
        return (fields(result["category"])["id"], fields(result["pagination"]),
                [product(value(i)) for i in result["goods"]])
    except (KeyError, ValueError, IndexError, TypeError, AttributeError, RecursionError) as exc:
        raise StoreError("Некорректная страница каталога Магнита") from exc


class MagnitClient:
    """Search the supplied category slugs within one explicitly selected catalog."""

    def __init__(self, *, shop_code, categories):
        if not isinstance(shop_code, str) or not re.fullmatch("[0-9]{6}", shop_code):
            raise ValueError("Укажите шестизначный код магазина Магнита")
        if (not isinstance(categories, (list, tuple)) or not 1 <= len(categories) <= 10
                or any(not isinstance(s, str) or not re.fullmatch("[1-9][0-9]{0,8}-[a-z0-9_-]{1,200}", s)
                       for s in categories)):
            raise ValueError("Укажите разделы каталога Магнита")
        self.shop_code = shop_code
        self.categories = tuple(categories)

    def _read(self, path, pid=None):
        separator = "&" if "?" in path else "?"
        return _page(f"{path}{separator}shopCode={self.shop_code}&shopType=dostavka", self.shop_code, pid)

    def catalog(self):
        rows = {}
        complete = True
        for slug in self.categories:
            seen = set()
            for page in range(1, 11):
                path = "/catalog/" + slug + (f"?page={page}" if page > 1 else "")
                category, pagination, goods = self._read(path)
                if type(category) is not int or str(category) != slug.split("-")[0]:
                    raise StoreError("Магнит вернул другой раздел")
                if page == 1:
                    total, size = pagination.get("total"), pagination.get("pageSize")
                if (any(type(pagination.get(k)) is not int for k in ("total", "pageSize", "page"))
                        or size <= 0 or total < 0 or pagination["page"] != page
                        or (pagination["total"], pagination["pageSize"]) != (total, size)
                        or len(goods) > min(size, total - (page - 1) * size)
                        or (total and not goods)):
                    raise StoreError("Магнит не подтвердил страницу раздела")
                for row in goods:
                    code = row.get("id")
                    if (not isinstance(code, str) or not re.fullmatch("[1-9][0-9]{0,17}", code)
                            or not isinstance(row.get("link"), str)
                            or not re.fullmatch(rf"/product/{code}-[a-zA-Z0-9_-]{{1,300}}", row["link"])
                            or not isinstance(row.get("title"), str) or not row["title"].strip()):
                        raise StoreError("Некорректный товар Магнита")
                    pid = int(code)
                    if pid in seen or rows.setdefault(pid, row) != row:
                        raise StoreError("Повтор или расхождение артикулов Магнита")
                    seen.add(pid)
                # The storefront can omit products counted in pagination.total.
                if page * size >= total:
                    complete &= len(seen) == total
                    break
            else:
                raise StoreError("Слишком большой раздел Магнита")
        return rows, complete

    def details(self, row):
        pid = row["id"]
        item = self._read(row["link"], pid)
        if (item["storeCode"] != self.shop_code or item["id"] != pid
                or item["name"] != row["title"]
                or item["weighted"].get("isWeighted") is not row["weighted"].get("isWeighted")):
            raise StoreError("Магнит не подтвердил магазин или выбранный товар")
        return item


def _photo(url):
    if isinstance(url, str) and re.fullmatch(r"https://images-foodtech\.magnit\.ru/[a-zA-Z0-9_@./:-]{1,1024}", url):
        return url
    return ""


def _price(row, detail):
    # The catalog shows rubles per shelf portion. Details and unitPrice use kopecks.
    badges = row["badges"]
    if row.get("isPromo", False) is not False:
        return None
    if any(not isinstance(b, str) or not re.fullmatch(
            r"Финальная цена|Только у нас|Разные (?:сорта|цвета|производители)|\+\d+% с (?:Магнит Пэй|Премиум)", b)
           for b in badges):
        return None
    price = row.get("price")
    if not detail:
        if not isinstance(price, str) or not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,2})?", price):
            return None
        price = kopecks(price)
    if type(price) is int and 0 < price < 1_000_000_000:
        return price
    return None


def _offer(need, row, *, detail=False, include_images=False):
    name = row["name" if detail else "title"]
    if not relevant(need.query, name):
        return None
    weight = row["weighted"]
    weighted = weight.get("isWeighted")
    if type(weighted) is not bool:
        raise StoreError("Магнит не подтвердил единицу продажи")
    price = _price(row, detail)
    if weighted:
        if need.unit != "г":
            return None
        step = weight.get("step")
        if (type(step) is not int or not 0 < step <= 100_000
                or type(weight.get("shelfWeight")) is not int or weight["shelfWeight"] != step
                or type(weight.get("minStep")) is not int or weight["minStep"] != 1
                or weight.get("unitLabel") != "1кг"):
            raise StoreError("Магнит не подтвердил шаг продажи")
        amount = (need.amount + step - 1) // step * step
        quantity, unit, scale = amount, "г", 1000
        rate = weight.get("unitPrice")
        if (not price or type(rate) is not int or not 0 < rate < 1_000_000_000
                or abs(price * 1000 - rate * step) >= 1000):
            rate = None
        cost = (rate * amount + 500) // 1000 if rate else None
    else:
        pack = pack_for_need(name, None, need)
        if pack is None:
            return None
        quantity, size, unit = pack
        amount, step, scale = quantity * size, 1, 1
        rate, cost = price, price * quantity if price else None
    stock = row.get("quantity")
    if type(stock) is not int or not 0 <= stock <= 100_000_000:
        stock = None
    if stock == 0 or detail and row.get("isMissing") is True:
        raise StoreError("Товар отсутствует в Магните")
    if detail and row.get("pickupOnly") is True:
        raise StoreError("Товар Магнита доступен только для самовывоза")
    if stock is not None and stock < quantity:
        raise StoreError("Недостаточно товара в Магните")
    available = stock is not None and (not detail or (row.get("isMissing") is False
                                                     and row.get("pickupOnly") is False))
    return Offer(int(row["id"]), name, quantity / scale if weighted else quantity, cost, amount, unit,
                 stock / scale if stock is not None else None, weighted=weighted, available=available or None,
                 sale_step=step / scale, regular_unit_cost=rate, image=_photo(row.get("image")) if include_images else "")


class MagnitCatalogAdapter:
    def __init__(self, spec, client):
        self.spec = spec
        self.client = client
        self._rows = None
        self._failure = None

    def offers(self, need, store_id=None, *, include_images=False):
        if store_id is not None and store_id != self.client.shop_code:
            raise StoreError("Другой магазин Магнита")
        if self._failure:
            raise StoreError(self._failure)
        if self._rows is None:
            try:
                self._rows, self._complete = self.client.catalog()
            except StoreError as exc:
                self._failure = str(exc)
                raise
        choices = []
        failure = None
        for row in self._rows.values():
            try:
                item = _offer(need, row, include_images=include_images)
            except StoreError as exc:
                failure = exc
                continue
            if item:
                choices.append(item)
        if not choices and failure:
            raise failure
        if not choices and not self._complete:
            raise StoreError("Нет совпадений в неполной выдаче Магнита")
        return sorted(choices, key=lambda o: (o.available is not True, o.cost is None, o.cost or 0, o.amount))[:5]

    def details(self, product_id, store_id=None):
        if store_id is not None and store_id != self.client.shop_code:
            raise StoreError("Другой магазин Магнита")
        if type(product_id) is not int or not self._rows or product_id not in self._rows:
            raise StoreError("Артикул не найден в выдаче Магнита")
        return self.client.details(self._rows[product_id])

    def detail_offer(self, need, product_id, store_id=None):
        return _offer(need, self.details(product_id, store_id), detail=True)

    def photo(self, product_id, store_id=None):
        row = self.details(product_id, store_id)
        return next((_photo(g.get("url")) for g in row["gallery"] if g.get("type") == "IMAGE"), "")
