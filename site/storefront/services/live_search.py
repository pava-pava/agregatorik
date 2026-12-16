"""Adapters from saved list text to the shared store search service.

This module deliberately has no view, session, database, or logging integration.
Each call owns a fresh Market so Lenta's resolved store cannot leak across requests.
"""

from dataclasses import dataclass
from html import unescape
from math import isfinite
import re

from agregatorik.model import Basket, Need, parse
from agregatorik.service import Market
from agregatorik.stores import Client, LENTA, StoreError, VV


@dataclass(frozen=True)
class LiveSearchResult:
    needs: tuple[Need, ...]
    baskets: dict[str, Basket]


@dataclass(frozen=True)
class LiveStoreSearchResult:
    needs: tuple[Need, ...]
    basket: Basket
    resolved_address: str | None = None
    store_id: str | int | None = None


_PACK_IN_NAME = re.compile(r"\d\s*(?:кг|г|мл|л|шт)\b", re.IGNORECASE)


def _catalog_text(value, limit):
    return " ".join(unescape(value).split())[:limit] if isinstance(value, str) else ""


def _positive_number(value):
    return type(value) in (int, float) and 0 < value < 1_000_000_000 and isfinite(value)


def search_public_vkusvill(query):
    """Return display fields from the public product search, before basket matching."""
    try:
        rows = Client(VV).search(query)
    except (KeyError, TypeError) as exc:
        raise StoreError("Некорректный ответ каталога") from exc
    if not isinstance(rows, list):
        raise StoreError("Некорректный ответ каталога")

    items = []
    for row in rows[:10]:
        if not isinstance(row, dict):
            continue
        product_id = row.get("id")
        name = _catalog_text(row.get("name"), 240)
        if type(product_id) is not int or product_id <= 0 or not name:
            continue
        price = row.get("price")
        price = price if isinstance(price, dict) else {}
        current = price.get("current")
        price_label = ""
        if price.get("currency") == "RUB" and _positive_number(current):
            price_label = f"{current:,.2f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",") + " ₽"
            if row.get("unit") == "кг":
                price_label += "/кг"
        weight = row.get("weight")
        pack = ""
        if isinstance(weight, dict) and not _PACK_IN_NAME.search(name):
            value, unit = weight.get("value"), weight.get("unit")
            if _positive_number(value) and unit in ("кг", "г", "л", "мл"):
                pack = f"Вес или объём по каталогу: {value:g} {unit}".replace(".", ",")
        items.append({"id": product_id, "name": name, "pack": pack, "price": price_label,
                      "condition": _catalog_text(price.get("discount_info"), 240)})
    if rows and not items:
        raise StoreError("Некорректные карточки каталога")
    return items


def search_store(text: str, store: str, *, address=None, market_factory=None) -> LiveStoreSearchResult:
    """Search one network only, creating a new Market for this request.

    The address is passed to the Lenta resolver only. VkusVill uses its public
    catalog without an address, even when the caller has one available.
    """
    if store not in (LENTA, VV):
        raise ValueError("неизвестная сеть")
    needs = parse(text)
    if store == LENTA and (not isinstance(address, str) or not address.strip()):
        raise ValueError("для поиска в Ленте укажите адрес")

    market = (market_factory or Market)()
    if store == LENTA:
        basket = market.search_store(store, needs, address=address.strip())
    else:
        basket = market.search_store(store, needs)
    if not isinstance(basket, Basket) or basket.store != store:
        raise RuntimeError("Market вернул некорректную корзину сети.")
    resolved_address = None
    store_id = None
    if (store == LENTA and isinstance(market.place, str) and market.place.strip()
            and market.sid is not None and str(market.sid).strip()):
        resolved_address = market.place
        store_id = market.sid
    return LiveStoreSearchResult(tuple(needs), basket, resolved_address, store_id)


def compare_list(text: str, address: str, *, market_factory=None) -> LiveSearchResult:
    """Search the current list with fresh clients; errors stay on their Basket.

    The explicit address is required by the Lenta lookup. The shared Market sends
    it to Lenta's resolver; VkusVill uses its public general catalog without it.
    """
    needs = parse(text)
    if not isinstance(address, str) or not address.strip():
        raise ValueError("Для живого поиска укажите адрес.")

    market = (market_factory or Market)()
    baskets = tuple(market.compare(needs, address.strip()))
    if len(baskets) != 2 or any(not isinstance(basket, Basket) for basket in baskets):
        raise RuntimeError("Market должен вернуть корзины обеих сетей.")
    by_store = {basket.store: basket for basket in baskets}
    if set(by_store) != {LENTA, VV}:
        raise RuntimeError("Market вернул неизвестный или повторяющийся магазин.")
    return LiveSearchResult(tuple(needs), by_store)
