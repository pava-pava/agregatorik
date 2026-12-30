from dataclasses import asdict, replace

from agregatorik.model import Basket, Need, Offer

from .live_search import PIN_UNVERIFIED


def search_error_code(message) -> str:
    text = str(message).casefold()
    if text == PIN_UNVERIFIED.casefold():
        return "pinned_unverified"
    if "429" in text:
        return "rate_limited"
    if text.startswith("http "):
        return "http_error"
    if "соедин" in text or "тайм-аут" in text or "timeout" in text or "сбой" in text:
        return "unavailable"
    return "search_error"


_ERROR_MESSAGES = {
    "pinned_unverified": PIN_UNVERIFIED,
    "rate_limited": "Сервис ограничил частоту запросов.",
    "http_error": "Сервис вернул ошибку.",
    "unavailable": "Не удалось связаться с сервисом.",
    "search_error": "Не удалось проверить эту позицию.",
}
_OFFER_FIELDS = {
    "pid", "name", "count", "cost", "amount", "unit", "stock",
    "weighted", "ean", "promotion", "promo_unit_cost",
}
_OFFER_REQUIRED_FIELDS = _OFFER_FIELDS - {"promo_unit_cost"}
_OFFER_FIELDS |= {"available", "stock_limit", "max_qty_per_order", "sale_step", "min_sale_qty",
                  "initial_sale_qty", "regular_unit_cost", "promo_min_qty"}


def encode_basket(basket: Basket, base_needs=None) -> dict:
    choices = []
    for row in basket.choices:
        if not isinstance(row, (list, tuple)) or any(not isinstance(offer, Offer) for offer in row):
            raise ValueError("корзина содержит некорректный результат")
        choices.append([asdict(offer) for offer in row])
    errors = {}
    for index, message in basket.errors.items():
        if type(index) is not int or index < 0 or index >= len(choices):
            raise ValueError("корзина содержит некорректный индекс ошибки")
        errors[str(index)] = search_error_code(message)
    quantities = {str(i): [need.amount, need.unit] for i, need in enumerate(basket.needs)
                  if base_needs is not None and need != base_needs[i]}
    payload = {"choices": choices, "errors": errors}
    if quantities:
        payload["quantities"] = quantities
    if basket.picks:
        payload["picks"] = {str(index): value for index, value in basket.picks.items()}
    if basket.extras:
        payload["extras"] = {str(index): [asdict(item) for item in items] for index, items in basket.extras.items() if items}
    if basket.originals:
        payload["originals"] = {str(index): pid for index, pid in basket.originals.items()}
    return payload


def decode_basket(store: str, needs: list[Need], payload) -> Basket | None:
    if not isinstance(payload, dict) or set(payload) - {"choices", "errors", "picks", "quantities", "extras", "originals"}:
        return None
    choices_payload = payload.get("choices")
    errors_payload = payload.get("errors")
    if not isinstance(choices_payload, list) or len(choices_payload) != len(needs):
        return None
    if not isinstance(errors_payload, dict):
        return None
    choices = []
    for row in choices_payload:
        if not isinstance(row, list):
            return None
        decoded_row = []
        for item in row:
            if not isinstance(item, dict) or not _OFFER_REQUIRED_FIELDS <= set(item) <= _OFFER_FIELDS | {"image"}:
                return None
            try:
                offer = Offer(**item)
            except (TypeError, ValueError):
                return None
            if offer.promotion and offer.promo_unit_cost is None:
                return None
            decoded_row.append(offer)
        choices.append(decoded_row)
    errors = {}
    for raw_index, code in errors_payload.items():
        if not isinstance(raw_index, str) or not raw_index.isdecimal() or code not in _ERROR_MESSAGES:
            return None
        index = int(raw_index)
        if str(index) != raw_index or index >= len(needs):
            return None
        errors[index] = _ERROR_MESSAGES[code]
    picks = {}
    picks_payload = payload.get("picks", {})
    if not isinstance(picks_payload, dict):
        return None
    for position, index in picks_payload.items():
        if not position.isascii() or not position.isdecimal() or len(position) > 2:
            return None
        position = int(position)
        if position >= len(choices) or index is not None and (type(index) is not int or not 0 < index < len(choices[position])):
            return None
        picks[position] = index
    quantities = payload.get("quantities", {})
    if not isinstance(quantities, dict):
        return None
    effective = list(needs)
    for position, quantity in quantities.items():
        if (not position.isascii() or not position.isdecimal() or len(position) > 2
                or int(position) >= len(effective) or not isinstance(quantity, list) or len(quantity) != 2):
            return None
        amount, unit = quantity
        if type(amount) is not int or not 1 <= amount <= 100000 or unit not in ("г", "мл", "шт", "уп"):
            return None
        effective[int(position)] = replace(effective[int(position)], amount=amount, unit=unit)
    extras = {}
    extras_payload = payload.get("extras", {})
    if not isinstance(extras_payload, dict):
        return None
    for raw_index, items in extras_payload.items():
        if not isinstance(raw_index, str) or not raw_index.isascii() or not raw_index.isdecimal() or len(raw_index) > 2:
            return None
        index = int(raw_index)
        if index >= len(choices) or not isinstance(items, list):
            return None
        if any(not isinstance(item, dict) or not _OFFER_REQUIRED_FIELDS <= set(item) <= _OFFER_FIELDS | {"image"} for item in items):
            return None
        try:
            extras[index] = [Offer(**item) for item in items]
        except (TypeError, ValueError):
            return None
        if any(item.promotion and item.promo_unit_cost is None for item in extras[index]):
            return None
    originals = payload.get("originals", {})
    if not isinstance(originals, dict):
        return None
    try:
        originals = {int(index): pid for index, pid in originals.items()
                     if index.isascii() and index.isdecimal() and int(index) < len(choices)
                     and type(pid) is int and pid >= 0}
    except (AttributeError, ValueError):
        return None
    return Basket(store, effective, choices, errors=errors, picks=picks, extras=extras, originals=originals)
