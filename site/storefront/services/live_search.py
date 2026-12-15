"""Adapters from saved list text to the shared store search service.

This module deliberately has no view, session, database, or logging integration.
Each call owns a fresh Market so Lenta's resolved store cannot leak across requests.
"""

from dataclasses import dataclass

from agregatorik.model import Basket, Need, parse
from agregatorik.service import Market
from agregatorik.stores import LENTA, VV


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
