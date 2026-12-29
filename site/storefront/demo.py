"""A fixed demonstration; no retailer network access or share links."""
from dataclasses import replace

from agregatorik.model import Basket, Need, Offer, rub
from agregatorik.stores import LENTA, VV, STORES

DEMO_OFFER_METADATA = {
    (LENTA, 1, "Молоко, 1 л"): {"brand": "Вымышленная тестовая марка «Утро»", "packaging": "1 л"},
    (VV, 11, "Молоко, 1 л"): {"brand": "Вымышленная тестовая марка «Утро»", "packaging": "1 л"},
    (LENTA, 2, "Яйца, 10 шт"): {"brand": "Вымышленная тестовая марка «Десяток»", "packaging": "10 шт"},
    (VV, 12, "Яйца, 10 шт"): {"brand": "Вымышленная тестовая марка «Десяток»", "packaging": "10 шт"},
}
DEMO_BANANA_CHOICES = {
    "banana-a": {
        "name": "Бананы «Южные»",
        "packaging": "1 кг",
        "cost": 24500,
        "pid": 90101,
    },
    "banana-b": {
        "name": "Бананы «Солнечные»",
        "packaging": "1 кг",
        "cost": 27500,
        "pid": 90102,
    },
}


def example():
    needs = [Need("молоко", 2000, "мл"), Need("яйца", 10, "шт"),
             Need("бананы", 1000, "г"), Need("творог", 2, "уп"), Need("хлеб", 1, "уп")]
    def item(pid, name, count, price, amount, unit):
        return [Offer(pid, name, count, price, amount, unit, None)]
    lenta = Basket(LENTA, needs, [
        item(1, "Молоко, 1 л", 2, 24000, 2000, "мл"),
        item(2, "Яйца, 10 шт", 1, 18000, 10, "шт"),
        [Offer(3, "Бананы", 1, 20000, 1000, "г", None, weighted=True, sale_step=.1)],
        item(4, "Творог, упаковка", 2, 34000, 2, "уп"),
        item(5, "Хлеб, упаковка", 1, 28000, 1, "уп"),
    ])
    vv = Basket(VV, needs, [
        item(11, "Молоко, 1 л", 2, 22000, 2000, "мл"),
        item(12, "Яйца, 10 шт", 1, 17000, 10, "шт"),
        [],
        item(14, "Творог, упаковка", 2, 35000, 2, "уп"),
        item(15, "Хлеб, упаковка", 1, 23000, 1, "уп"),
    ])
    return needs, lenta, vv


def for_list(needs):
    """Synthetic offers, unrelated to real catalogues, for each requested line."""
    def make(store, missing_last=False):
        rows = []
        for i, need in enumerate(needs):
            if missing_last and i == len(needs) - 1:
                rows.append([])
            else:
                rows.append([Offer(i + 1, "Тестовая позиция", 1, (i + 1) * 10000,
                                   need.amount, need.unit, None)])
        return Basket(store, needs, rows)
    return needs, make(LENTA), make(VV, missing_last=True)


def x5_examples(needs):
    """Fixed local illustrations, with independent offers for both X5 stores."""
    prices = {"5ka": (9999, 13999, 17499, 15999, 6999),
              "perek": (11999, 14999, 15999, 17999, 8999)}
    baskets = {}
    for key, unit_prices in prices.items():
        rows = []
        for i, need in enumerate(needs):
            double_pack = (need.query, need.amount) in (("молоко", 2000), ("творог", 2))
            count = 2 if double_pack else 1
            name = {"молоко": "Молоко пастеризованное, 1 л", "яйца": "Яйца куриные, 10 шт",
                    "бананы": "Бананы свежие", "творог": "Творог, упаковка", "хлеб": "Хлеб пшеничный"}.get(need.query, need.query.capitalize())
            cost = unit_prices[i % len(unit_prices)]
            offer = Offer((21 if key == "5ka" else 31) + i, name, count, count * cost,
                          need.amount, need.unit, None)
            if need.query == "бананы" and need.unit == "г":
                step = 700 if key == "5ka" else 100
                mass = ((need.amount + step - 1) // step) * step
                offer = replace(offer, count=mass / 1000, amount=mass, cost=(cost * mass + 500) // 1000,
                                weighted=True, sale_step=step / 1000, regular_unit_cost=cost)
            if key == "5ka" and need.query == "молоко":
                offer = replace(offer, available=True, regular_unit_cost=cost, promo_unit_cost=7999,
                                promo_min_qty=3, promotion="От 3 шт. · обычная цена 99,99 ₽")
            rows.append([offer])
        baskets[key] = Basket(STORES[key].label, needs, rows)
    return baskets


def test_substitute(need, key, position, store):
    if key == "test-bread":
        return {"name": "Вымышленное тестовое предложение «Хлеб»", "cost": 26000, "packaging": "1 уп"}
    if key in ("banana-a", "banana-b") and need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г":
        option = DEMO_BANANA_CHOICES[key]
        return {"name": option["name"], "cost": option["cost"], "packaging": option["packaging"]}
    if key not in tuple(f"test-sub-{i}" for i in range(6)):
        return None
    if key in ("test-sub-0", "test-sub-1") and need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г" and store == "vv":
        return test_substitute(need, ("banana-a", "banana-b")[int(key[-1])], position, store)
    from agregatorik.model import size
    pack = size(need.amount, need.unit)
    index = int(key.removeprefix("test-sub-"))
    suffix = chr(ord("А") + index)
    price = (18000 + position * 7000) + (0, 4000, 7500, 10000, 12500, 15000)[index]
    return {"name": f"{need.query.capitalize()} · вариант {suffix}", "cost": price, "packaging": pack}
