"""A fixed demonstration; no retailer network access or share links."""
from agregatorik.model import Basket, Need, Offer, rub
from agregatorik.stores import LENTA, VV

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
        item(3, "Бананы", 1, 20000, 1000, "г"),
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
