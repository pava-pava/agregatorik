import re
from dataclasses import replace
from decimal import Decimal

from agregatorik.model import Offer, base, parse, split_list
from agregatorik.stores import LIVE_CHOICE_KEYS


DISPLAY_UNITS = {"г": "кг", "мл": "л"}
DEMO_BASE = "demo-base"
COMMON_BASE = "common-base"


def removal_key(store):
    return f"removed:{store}"


def extra_key(store):
    return f"extra:{store}"


def pin_target_key(store):
    return f"pin-target:{store}"


def undo_target_key(store):
    return f"undo-target:{store}"


def replacement_need(need, quantities, store):
    target = quantities.get(undo_target_key(store))
    if target and quantities.get(f"original:{store}") is not None:
        return replace(need, amount=target[0], unit=target[1])
    return need


def extra_need(need, offer):
    return replace(need, amount=int(offer.amount if offer.weighted else offer.count),
                   unit="г" if offer.weighted else "уп")


def extra_product_need(need, offer):
    if offer.weighted or offer.unit in ("г", "мл"):
        return replace(need, amount=int(offer.amount), unit=offer.unit)
    return replace(need, amount=int(offer.count), unit="уп")


def offer_matches_need(need, offer):
    by_pack = not offer.weighted and (need.unit == "уп" or need.unit == "шт" and offer.unit != "шт")
    if by_pack:
        return offer.count == need.amount
    return offer.unit == need.unit and offer.amount == need.amount


def quantity_covers(need, offers):
    if not offers or any(offer is None for offer in offers):
        return False
    total = 0
    for offer in offers:
        by_pack = not offer.weighted and (need.unit == "уп" or need.unit == "шт" and offer.unit != "шт")
        if by_pack:
            total += offer.count
        elif offer.unit == need.unit:
            total += offer.amount
        else:
            return False
    return bool(offers) and total >= need.amount


def stored_extras(line, store):
    return [Offer(**item) for item in line.quantities.get(extra_key(store), [])]


def included_basket(basket, *, check_quantity=False):
    indices = [index for index in range(len(basket.needs)) if basket.picks.get(index, 0) is not None]
    invalid = {
        index for index in indices
        if not quantity_covers(basket.needs[index], [basket.at(index)])
    } if check_quantity else set()
    needs = [basket.needs[index] for index in indices]
    choices = [([] if index in invalid else [basket.at(index)] if basket.at(index) else []) for index in indices]
    picks = {i: None if index in invalid else 0 for i, index in enumerate(indices)}
    for index in indices:
        for extra in basket.extras.get(index, []):
            need = extra_product_need(basket.needs[index], extra)
            needs.append(need)
            covered = not check_quantity or quantity_covers(need, [extra])
            choices.append([extra] if covered else [])
            picks[len(picks)] = 0 if covered else None
    return replace(
        basket, needs=needs, choices=choices, extras={},
        picks=picks,
        errors={i: basket.errors[index] for i, index in enumerate(indices) if index in basket.errors},
        originals={i: basket.originals[index] for i, index in enumerate(indices) if index in basket.originals},
    )


def quantity_control(amount, unit, *, increment=None):
    increment = increment or (100 if unit in DISPLAY_UNITS else 1)
    can_decrease = amount > increment
    display = DISPLAY_UNITS.get(unit, unit)
    if display != unit:
        amount /= 1000
    return {"value": f"{amount:g}".replace(".", ","), "unit": display, "can_decrease": can_decrease}


def common_quantity_basis(need, quantities, offers=()):
    if need.unit == "шт":
        packs = {int(offer.amount / offer.count) for offer in offers
                 if offer and not offer.weighted and offer.unit == need.unit
                 and offer.count > 0 and offer.amount % offer.count == 0}
        if len(packs) == 1 and next(iter(packs)) > 0:
            return next(iter(packs))
        original = quantities.get(COMMON_BASE)
        return original[0] if original and original[1] == need.unit and original[0] > 0 else 1
    if need.unit not in DISPLAY_UNITS:
        return 1
    original = quantities.get(COMMON_BASE, quantities.get(DEMO_BASE))
    if original and original[1] == need.unit and original[0] > 0 and need.amount % original[0] == 0:
        return original[0]
    return need.amount


def common_quantity_count(need, basis):
    return (need.amount + basis - 1) // basis


def quantity_increment(offer, store):
    if offer.sale_step is not None:
        return round(offer.sale_step * 1000) if offer.weighted else round(offer.sale_step)
    if not offer.weighted:
        return 1
    return 100 if store == "vv" else max(1, round(offer.amount / offer.count))


def step_quantity(amount, unit, direction, increment=None):
    interval = increment or (100 if unit in DISPLAY_UNITS else 1)
    target = max(interval, amount + interval * int(direction))
    display = DISPLAY_UNITS.get(unit, unit)
    value = Decimal(str(target)) / (1000 if display != unit else 1)
    return parse_quantity(format(value, "f"), display)


def parse_quantity(value, unit):
    if not re.fullmatch(r"[0-9]{1,6}(?:[.,][0-9]{1,3})?", value.strip()):
        raise ValueError("Введите положительное количество.")
    return base(value.strip(), unit)


def effective_needs(text, lines, store):
    needs = parse(text)
    live_store = store.removeprefix("lv-")
    has_live_target = LIVE_CHOICE_KEYS.get(live_store) == store
    lines = list(lines)
    if [line.text for line in lines] != split_list(text):
        return needs
    for index, line in enumerate(lines):
        quantity = line.quantities.get(store)
        fallback = line.quantities.get(pin_target_key(live_store)) if has_live_target else None
        if quantity:
            amount, unit = quantity
            needs[index] = replace(needs[index], amount=amount, unit=unit)
        elif fallback:
            amount, unit = fallback
            needs[index] = replace(needs[index], amount=amount, unit=unit)
    return needs
