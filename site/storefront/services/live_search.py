"""Adapter from saved list text to the shared two-store search service.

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
