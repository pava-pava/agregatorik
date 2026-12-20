"""Adapters from saved list text to the shared store search service.

This module deliberately has no view, session, database, or logging integration.
Each call owns a fresh Market so Lenta's resolved store cannot leak across requests.
"""

from dataclasses import dataclass, replace
from html import unescape
from math import isfinite
import re

from agregatorik.model import AMOUNT, PACK, Basket, Need, catalog_photo_url, offer, options, parse
from agregatorik.service import Market
from agregatorik.stores import AddressError, Client, LENTA, StoreError, VV
from .quantities import offer_matches_need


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
_MOSCOW = re.compile(r"\bмосква\b", re.IGNORECASE)
PIN_UNVERIFIED = "Не удалось подтвердить выбранный товар."


class LentaAddressError(ValueError):
    """Lenta did not confirm a store for the Moscow address."""


def _catalog_text(value, limit):
    return " ".join(unescape(value).split())[:limit] if isinstance(value, str) else ""


def _positive_number(value):
    return type(value) in (int, float) and 0 < value < 1_000_000_000 and isfinite(value)


def _catalog_price(value):
    if not _positive_number(value):
        return ""
    return f"{value:,.2f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",") + " ₽"


def _include_barcode(item, source):
    value = source.get("ean") or source.get("barcode")
    if type(value) in (str, int) and re.fullmatch(r"(?:[0-9]{8}|[0-9]{12,14})", str(value)):
        item["ean"] = str(value)
    return item


def _catalog_line(name, pack, weight=None):
    """Make one editable list row. Seller names often contain list separators."""
    label = re.sub(r";|(?<!\d),|,(?!\d)", " ", name)
    label = " ".join(label.split())
    if weight:
        quantity = f"{weight:g} г".replace(".", ",")
    elif match := PACK.search(pack):
        quantity = match[0] if not match[1] else "1 уп"
    else:
        quantity = "1 уп"
    matches = list(AMOUNT.finditer(label))
    if weight or len(matches) != 1:
        label = f"{AMOUNT.sub(' ', label).strip(' ,.-')[:65]} {quantity}"
    try:
        parse(label)
        return label
    except ValueError:
        label = f"{AMOUNT.sub(' ', label).strip(' ,.-')[:65]} {quantity}"
        try:
            parse(label)
        except ValueError:
            return ""
        return label


def live_product_photo(store, product_id, address):
    """Find a missing catalogue photo by the already selected seller article."""
    seller = LENTA if store == "lenta" else VV
    client = Client(seller)
    try:
        if seller == LENTA:
            lookup = address if _MOSCOW.search(address) else f"Москва, {address}"
            store_id, resolved = client.resolve(lookup)
            if not _MOSCOW.search(resolved):
                return ""
            row = client.details(product_id, store_id)
        else:
            row = client.call("vkusvill_product_details", id=product_id)
        return catalog_photo_url(row, seller == VV) if row["id"] == product_id else ""
    except (StoreError, AttributeError, KeyError, TypeError, ValueError):
        return ""


def search_public_lenta(query, address):
    """Use a fresh resolution for the public, address-scoped product search."""
    client = Client(LENTA)
    if not _MOSCOW.search(address):
        address = f"Москва, {address}"
    try:
        store_id, resolved = client.resolve(address)
    except AddressError as exc:
        raise LentaAddressError from exc
    except StoreError as exc:
        if str(exc) in ("для этого адреса не найден продуктовый магазин",
                        "не удалось подтвердить точку магазина"):
            raise LentaAddressError from exc
        raise
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise StoreError("Некорректный ответ при поиске магазина") from exc
    if not isinstance(resolved, str) or not _MOSCOW.search(resolved):
        raise LentaAddressError

    try:
        rows = client.search(query, store_id)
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
        stock = row.get("stock")
        if type(stock) not in (int, float) or not (stock == 0 or _positive_number(stock)):
            stock = None
        condition = ""
        price = _catalog_price(row.get("price"))
        if row.get("priceType") == "card":
            price = _catalog_price(row.get("priceRegular"))
            condition = "Цена без карты" if price else "Обычная цена не указана"
        elif row.get("priceType") == "promo":
            regular = _catalog_price(row.get("priceRegular"))
            condition = f"Акция. Обычная цена {regular}" if regular else "Акционная цена"
        pack = _catalog_text(row.get("package"), 80)
        weight = row.get("weightGrams")
        items.append(_include_barcode({
            "id": product_id, "name": name, "pack": pack,
            "line": _catalog_line(name, pack, (weight if _positive_number(weight) else 1000) if row.get("isWeight") else None),
            "price": price, "condition": condition, "stock": stock,
        }, row))
        if image := catalog_photo_url(row, vv=False):
            items[-1]["image"] = image
    if rows and not items:
        raise StoreError("Некорректные карточки каталога")
    return {"items": items, "address": _catalog_text(resolved, 250), "store_id": store_id}


def search_public_vkusvill(query):
    """Return display fields from the public product search, before basket matching."""
    try:
        rows = Client(VV).search(query, include_images=True)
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
        price_label = _catalog_price(current) if price.get("currency") == "RUB" else ""
        if price_label and row.get("unit") == "кг":
            price_label += "/кг"
        weight = row.get("weight")
        pack = ""
        if isinstance(weight, dict) and not _PACK_IN_NAME.search(name):
            value, unit = weight.get("value"), weight.get("unit")
            if _positive_number(value) and unit in ("кг", "г", "л", "мл"):
                pack = f"Вес или объём по каталогу: {value:g} {unit}".replace(".", ",")
        items.append(_include_barcode({
            "id": product_id, "name": name, "pack": pack, "price": price_label,
            "line": _catalog_line(name, pack, 1000 if row.get("unit") == "кг" else None),
            "condition": _catalog_text(price.get("discount_info"), 240),
        }, row))
        if image := catalog_photo_url(row, vv=True):
            items[-1]["image"] = image
    if rows and not items:
        raise StoreError("Некорректные карточки каталога")
    return items


def search_store(text: str, store: str, *, address=None, market_factory=None, include_images=False, needs=None) -> LiveStoreSearchResult:
    """Search one network only, creating a new Market for this request.

    The address is passed to the Lenta resolver only. VkusVill uses its public
    catalog without an address, even when the caller has one available.
    """
    if store not in (LENTA, VV):
        raise ValueError("неизвестная сеть")
    needs = parse(text) if needs is None else needs
    if store == LENTA and (not isinstance(address, str) or not address.strip()):
        raise ValueError("для поиска в Ленте укажите адрес")

    market = (market_factory or Market)()
    if store == LENTA:
        basket = market.search_store(store, needs, address=address.strip())
    elif include_images:
        basket = market.search_store(store, needs, include_images=True)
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


def search_live_comparison(text, store, address, *, pinned=None, needs=None, alternative_needs=None):
    seller = LENTA if store == "lenta" else VV
    if seller == LENTA and address and not _MOSCOW.search(address):
        address = f"Москва, {address}"
    # A pinned substitute may be sold in packs while the other offers must
    # still cover the original volume or weight. Price each from the raw catalog.
    result = search_store(text, seller, address=address if seller == LENTA else None,
                          include_images=seller == VV, needs=alternative_needs or needs)
    if seller == VV:
        client = Client(VV)
        for index, candidates in enumerate(result.basket.choices):
            if not candidates:
                continue
            try:
                data = client.call("vkusvill_product_analogs", id=candidates[0].pid)
                alternatives = options(VV, result.needs[index], data["products"], None)
            except (StoreError, KeyError, TypeError, ValueError, AttributeError):
                break
            seen = {candidate.pid for candidate in candidates}
            candidates.extend(candidate for candidate in alternatives if candidate.pid not in seen)
        result.basket.choices[:] = [[replace(candidate, stock=None) for candidate in row] for row in result.basket.choices]
    selected_needs = list(result.needs if needs is None else needs)
    if pinned and (seller == VV or result.store_id is not None):
        _apply_catalog_pins(result, seller, pinned, selected_needs)
    return Basket(store, selected_needs, result.basket.choices, errors=result.basket.errors)


def _apply_catalog_pins(result, seller, pinned, selected_needs):
    client = Client(seller)
    for index, product_id in pinned.items():
        if not 0 <= index < len(result.needs):
            continue
        candidates = result.basket.choices[index]
        need = selected_needs[index]
        selected = next((item for item in candidates if item.pid == product_id
                         and (need == result.needs[index] or offer_matches_need(need, item))), None)
        if selected is None:
            try:
                row = (client.details(product_id, result.store_id) if seller == LENTA
                       else client.call("vkusvill_product_details", id=product_id))
                if type(row["id"]) is int and row["id"] == product_id:
                    if seller == VV:
                        if row["price"]["currency"] != "RUB":
                            raise ValueError("unexpected currency")
                        row = {**row, "available_quantity": None}
                    selected = offer(seller, need, row)
            except (StoreError, AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
                selected = None
        if selected is None:
            result.basket.errors[index] = PIN_UNVERIFIED
        else:
            result.basket.errors.pop(index, None)
            result.basket.choices[index] = [selected, *(candidate for candidate in candidates if candidate.pid != product_id)]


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
