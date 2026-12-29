from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP
from math import ceil

from agregatorik.model import Basket, Offer, rub
from agregatorik.stores import STORES

from .demo import DEMO_BANANA_CHOICES, test_substitute, x5_examples
from .services.quantities import quantity_increment


def test_substitute_options(need, position, store="vv", bread_eligible=False, current_cost=None, quantity_factor=1):
    keys = ("banana-a", "banana-b", "test-sub-2", "test-sub-3", "test-sub-4", "test-sub-5") if store == "vv" and need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г" else tuple(f"test-sub-{i}" for i in range(6))
    result = []
    if store == "vv" and bread_eligible and need.query.casefold() == "хлеб" and need.amount == 1 and need.unit == "уп":
        option = test_substitute(need, "test-bread", position, store)
        result.append({"key": "test-bread", **option, "price": rub(option["cost"])})
    for key in keys:
        option = test_substitute(need, key, position, store)
        result.append({"key": key, **option, "price": rub(option["cost"])})
    if quantity_factor != 1:
        for option in result:
            option["cost"] = int((Decimal(option["cost"]) * Decimal(str(quantity_factor))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            option["price"] = rub(option["cost"])
            option["packaging"] = f"{option['packaging']} × {quantity_factor}"
    if current_cost is not None:
        for option in result:
            delta = option["cost"] - current_cost
            option["price_difference"] = rub(abs(delta))
            option["price_direction"] = 'up' if delta > 0 else ('down' if delta < 0 else 'equal')
            option["price_difference_description"] = (f"на {rub(abs(delta))} {'дороже' if delta > 0 else 'дешевле'}"
                                                       if delta else "та же цена")
    return result


def load_demo_offer_choices(request, needs):
    saved = request.session.get("demo_offer_choices", {})
    choices = {store: dict(saved.get(store, {})) for store in STORES} if isinstance(saved, dict) else {store: {} for store in STORES}
    banana_pos = next((i for i, need in enumerate(needs) if need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г"), None)
    legacy_key = request.session.get("demo_banana_choice", "")
    if banana_pos is not None and legacy_key in DEMO_BANANA_CHOICES:
        choices["vv"].setdefault(str(banana_pos), legacy_key)
    cleaned = {store: {} for store in STORES}
    for store in cleaned:
        for position, key in choices[store].items():
            if str(position).isdecimal() and int(position) < len(needs):
                pos = int(position)
                eligible = {item["key"] for item in test_substitute_options(needs[pos], pos, store, pos == len(needs) - 1)}
                if key in eligible:
                    cleaned[store][str(pos)] = key
    if cleaned != saved:
        request.session["demo_offer_choices"] = cleaned
    return cleaned


def demo_fee_choices(choices, store, needs, quantities=None):
    banana_pos = next((i for i, need in enumerate(needs) if need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г"), None)
    banana_key = choices.get("vv", {}).get(str(banana_pos), "") if banana_pos is not None else ""
    result = {"demo": banana_key if store == "vv" else ""}
    result.update({position: key for position, key in choices.get(store, {}).items()
                   if not (store == "vv" and banana_pos is not None and position == str(banana_pos))})
    for scope in ("all", store):
        for position, quantity in (quantities or {}).get(scope, {}).items():
            result[f"quantity:{scope}:{position}"] = quantity
    return result


def demo_quantities(request):
    return request.session.get("demo_quantities", {})


def demo_baskets(request, needs, lenta, vv, choices):
    quantities = demo_quantities(request)
    factors = quantities.get("all", {})
    requested = []
    for i, need in enumerate(needs):
        base_count = demo_common_count(lenta, i)
        target = factors.get(str(i), base_count)
        amount = target if demo_weight_need(need) else round(need.amount * target / base_count)
        requested.append(replace(need, amount=amount))
    baskets = {"lenta": lenta, "vv": vv, **x5_examples(needs)}
    for key, basket in baskets.items():
        basket = apply_demo_offer_choices(basket, needs, key, choices)
        rows = [list(row) for row in basket.choices]
        picks = dict(basket.picks)
        for i, row in enumerate(rows):
            if not row:
                continue
            offer = row[0]
            factor = requested[i].amount / needs[i].amount
            override = quantities.get(key, {}).get(str(i))
            if offer.weighted:
                step = quantity_increment(offer, key)
                amount = override if override is not None else (offer.amount if factor == 1 else ceil(requested[i].amount / step) * step)
                count = amount / 1000
            else:
                count = override if override is not None else (offer.count if factor == 1 else max(1, ceil(offer.count * factor)))
                amount = round(offer.amount * count / offer.count) if offer.count else offer.amount
            if count == 0:
                picks[i] = None
                continue
            if count != offer.count and offer.count:
                ratio = Decimal(str(count)) / Decimal(str(offer.count))
                cost = (Decimal(offer.regular_unit_cost) * Decimal(str(count)) if offer.weighted and offer.regular_unit_cost is not None
                        else Decimal(offer.cost) * ratio if offer.cost is not None else None)
                row[0] = replace(offer, count=count, amount=amount,
                                 cost=int(cost.quantize(Decimal("1"), rounding=ROUND_HALF_UP)) if cost is not None else None)
        baskets[key] = replace(basket, needs=requested, choices=rows, picks=picks)
    return requested, baskets


def demo_weight_need(need):
    return need.query.casefold() == "бананы" and need.unit == "г"


def demo_common_count(basket, index):
    if demo_weight_need(basket.needs[index]):
        return basket.needs[index].amount
    offer = basket.at(index)
    return int(offer.count) if offer and not offer.weighted and offer.count >= 1 else 1


def apply_demo_offer_choices(basket, needs, store, choices):
    rows = [list(row) for row in basket.choices]
    picks = dict(basket.picks)
    errors = dict(basket.errors)
    for position, key in choices.get(store, {}).items():
        pos = int(position)
        option = test_substitute(needs[pos], key, pos, store)
        if not option:
            continue
        need = needs[pos]
        weighted = demo_weight_need(need)
        rows[pos] = [Offer(91000 + pos, option["name"], need.amount / 1000 if weighted else 1,
                           option["cost"], need.amount, need.unit, None, weighted=weighted,
                           sale_step=.1 if weighted else None)]
        picks[pos] = 0
        errors.pop(pos, None)
    return Basket(basket.store, needs, rows, errors=errors, fees=basket.fees, picks=picks)
