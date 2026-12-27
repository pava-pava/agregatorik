from math import ceil

from agregatorik.model import Offer, parse, rub


CATALOG = [
    {"id": "milk-930", "name": "Молоко", "pack": "930 мл", "category": "milk", "keywords": "молочное", "price": "89 ₽"},
    {"id": "milk-liter", "name": "Молоко", "pack": "1 л", "category": "milk", "keywords": "молочное", "price": "105 ₽"},
    {"id": "eggs", "name": "Яйца куриные", "pack": "10 шт", "category": "eggs", "keywords": "упаковка", "price": "119 ₽"},
    {"id": "bananas", "name": "Бананы", "pack": "1 кг", "category": "produce", "keywords": "фрукты", "price": "139 ₽"},
    {"id": "bread", "name": "Хлеб пшеничный", "pack": "1 уп", "category": "bakery", "keywords": "выпечка нарезанный", "price": "69 ₽"},
    {"id": "buckwheat", "name": "Гречка ядрица", "pack": "800 г", "category": "pantry", "keywords": "бакалея", "price": "89 ₽"},
]

CATEGORIES = [
    ("all", "Все"), ("milk", "Молочное"), ("eggs", "Яйца"),
    ("produce", "Фрукты"), ("bakery", "Хлеб"), ("pantry", "Бакалея"),
]

STORE_CATALOGS = (
    ("lenta", "Лента", (
        ("milk-930", 8900), ("eggs", 11900), ("bread", 6900), ("buckwheat", 8900),
    )),
    ("vv", "ВкусВилл", (
        ("milk-liter", 10500), ("eggs", 12900), ("bananas", 13900), ("bread", 7900),
    )),
)

_PRODUCTS = {item["id"]: item for item in CATALOG}


def demo_catalog_photo(need, offer):
    """Use the matching catalogue illustration for a known demo product."""
    if offer.name == "Тестовая позиция":
        name = need.query.split()[0].casefold()
    else:
        name = offer.name.split()[0].strip(",").casefold()
    if name == "молоко" and offer.unit == "мл":
        size = offer.amount / offer.count if offer.count else 0
        return {930: "milk-930", 1000: "milk-liter"}.get(size, "")
    return {"яйца": "eggs", "бананы": "bananas", "хлеб": "bread", "гречка": "buckwheat"}.get(name, "")


def store_catalogs():
    return [
        {"key": store, "name": label, "items": [
            {**_PRODUCTS[key], "price": rub(cost), "unknown": key == "buckwheat"}
            for key, cost in fixtures
        ]}
        for store, label, fixtures in STORE_CATALOGS
    ]


def catalog_pack_line(store, key):
    for store_key, _, fixtures in STORE_CATALOGS:
        if store_key != store:
            continue
        for item_key, _ in fixtures:
            if key == f"catalog-{item_key}":
                item = _PRODUCTS[item_key]
                return f"{item['name']} {item['pack']}"
    return ""


def catalog_offer(store, key, line, *, quantity_changed=False):
    if not key.startswith("catalog-"):
        return None
    product_key = key.removeprefix("catalog-")
    for store_key, _, fixtures in STORE_CATALOGS:
        if store_key != store:
            continue
        for i, (item_key, cost) in enumerate(fixtures):
            if item_key != product_key:
                continue
            item = _PRODUCTS[item_key]
            fixture = f"{item['name']} {item['pack']}"
            if not quantity_changed and line.casefold() != fixture.casefold():
                return None
            try:
                need, = parse(line)
            except ValueError:
                return None
            pack = parse(fixture)[0]
            if (need.query, need.unit) != (pack.query, pack.unit):
                return None
            count = ceil(need.amount / pack.amount)
            return Offer(80000 + i, item["name"], count, cost * count, pack.amount * count, pack.unit,
                         None if item_key == "buckwheat" else 99)
    return None
