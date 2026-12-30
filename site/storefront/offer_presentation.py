from dataclasses import asdict, replace
from decimal import Decimal, ROUND_HALF_UP

from django.core import signing
from django.urls import reverse

from agregatorik.model import LABEL, rub, size
from agregatorik.stores import store_spec

from .catalog import demo_catalog_photo
from .services.live_search import PIN_UNVERIFIED
from .services.quantities import extra_need, quantity_control, quantity_increment


def _offer_unit_price(offer):
    if offer.cost is None or not offer.count or (offer.weighted and not offer.amount):
        return ""
    price = (Decimal(offer.cost) * 1000 / Decimal(str(offer.amount)) if offer.weighted
             else Decimal(offer.cost) / Decimal(str(offer.count)))
    return rub(int(price.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


LIVE_STATUS_LABELS = {
    "idle": "Ожидает проверки",
    "pending": "Идёт проверка",
    "expired": "Нужна повторная проверка",
    "failed": "Не удалось проверить предложение",
}


def basket_store_key(basket):
    return store_spec(basket.store).id


def _amount_details(offer, need):
    unit = offer.unit
    amount = offer.amount
    known_unit = unit in LABEL
    known_amount = known_unit and isinstance(amount, (int, float)) and amount > 0
    actual = size(amount, unit) if known_amount else None
    per_unit = None
    if offer.cost is not None and known_amount and unit in ("г", "мл", "шт"):
        factor = 1000 if unit in ("г", "мл") else 1
        rate = int((Decimal(offer.cost * factor) / Decimal(str(amount))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        per_unit = f"{rub(rate)}/{LABEL[unit]}"
    difference = None
    by_pack = not offer.weighted and (need.unit == "уп" or need.unit == "шт" and unit != "шт")
    quantity_problem = not known_amount or (need.unit != unit and not by_pack)
    shortage = False
    if known_amount and not quantity_problem:
        delta = (offer.count if by_pack else amount) - need.amount
        difference_unit = "шт" if by_pack else unit
        if delta > 0:
            difference = f"На {size(delta, difference_unit)} больше запроса"
        elif delta < 0:
            difference = f"На {size(-delta, difference_unit)} меньше запроса"
            shortage = True
        else:
            difference = "Количество совпадает с запросом"
    sale_count = None
    integral_count = isinstance(offer.count, int) or (
        isinstance(offer.count, float) and offer.count.is_integer()
    )
    if not offer.weighted and integral_count and offer.count > 0:
        sale_count = str(int(offer.count))
    return {"actual": actual, "amount_unknown": not known_amount,
            "rate": per_unit, "difference": difference, "sale_count": sale_count,
            "quantity_problem": quantity_problem, "shortage": shortage}


def offer_card(basket, index, need, *, purchase, offer_metadata, live_stores, demo_baskets, extra=None):
    key = basket_store_key(basket)
    if live_stores and (state := live_stores[key]["status"]) != "ready":
        return {"problem": LIVE_STATUS_LABELS[state], "unresolved": state in ("expired", "failed"),
                "action": "retry" if state in ("expired", "failed") else "waiting", "store": key}
    if basket.picks.get(index, 0) is None:
        request_id = live_stores[key]["snapshot"].ticket.request_id if live_stores else ""
        return {"removed": True, "unresolved": False, "request_id": request_id}
    offer = extra if extra is not None else basket.at(index)
    if index in basket.errors and extra is None:
        problem = (PIN_UNVERIFIED if basket.errors[index] == PIN_UNVERIFIED
                   else "Не удалось проверить предложение")
        return {"problem": problem, "unresolved": True,
                "action": "recover" if basket.errors[index] == PIN_UNVERIFIED else "retry",
                "recover": basket.errors[index] == PIN_UNVERIFIED, "store": key}
    if offer is None:
        return {"problem": "Не найдено", "unresolved": True}
    metadata = (offer_metadata or {}).get((basket.store, offer.pid, offer.name), {})
    if live_stores is not None:
        metadata = {"packaging": size(offer.amount, "шт" if offer.unit == "уп" else offer.unit)}
        if not offer.weighted and offer.count > 1 and offer.unit != "уп":
            metadata["packaging"] = f"{offer.count:g} шт. · всего {metadata['packaging']}"
    elif demo_baskets and key in ("5ka", "perek") and offer.pid < 80000:
        if offer.weighted:
            packaging = "Весовой товар"
            if offer.sale_step:
                packaging += f" · шаг {size(round(offer.sale_step * 1000), 'г')}"
        else:
            packaging = size(round(offer.amount / offer.count), offer.unit) if offer.count else None
        metadata = {"packaging": packaging}
    elif 80000 <= offer.pid < 91000:
        metadata = {"packaging": size(offer.amount, offer.unit)}
    elif offer.pid >= 91000:
        metadata = {"brand": "Демонстрационный вариант", "packaging": size(need.amount, need.unit)}
    problems = []
    if offer.cost is None:
        problems.append("Цена не подтверждена")
    stock_shortage = offer.stock is not None and basket.quantities[offer.pid] > offer.stock
    if stock_shortage:
        problems.append("Недостаточно товара")
    offer_details = _amount_details(offer, extra_need(basket.needs[index], offer) if extra is not None else basket.needs[index])
    if offer_details["shortage"]:
        problems.append("Недостаточное количество для запроса")
    elif offer_details["quantity_problem"]:
        problems.append("Количество нельзя сопоставить с запросом")
    quantity_issue = stock_shortage or offer_details["shortage"] or offer_details["quantity_problem"]
    action = "edit" if quantity_issue else ""
    photo_lookup = (reverse("comparison_product_photo", args=[purchase.pk, key, offer.pid])
                    if live_stores else "")
    increment = quantity_increment(offer, key)
    control = quantity_control(offer.amount if offer.weighted else offer.count,
                               "г" if offer.weighted else "уп", increment=increment)
    if live_stores:
        control["request_id"] = live_stores[key]["snapshot"].ticket.request_id
        if extra is None:
            control["expected_product_id"] = offer.pid
        if extra is not None:
            control["product_id"] = offer.pid
    return {"name": offer.name, "brand": metadata.get("brand"), "image": offer.image if live_stores else "",
            "photo_lookup": photo_lookup, "demo_photo": "" if live_stores else demo_catalog_photo(need, offer),
            "quantity_control": control, "stock": offer.stock if live_stores and not offer.weighted else None,
            "promotion": offer.promotion if demo_baskets else "",
            "packaging": metadata.get("packaging"), **offer_details,
            "cost": offer.cost,
            "unit_price": _offer_unit_price(offer), "price_unit": "кг" if offer.weighted else "шт",
            "price": rub(offer.cost) if offer.cost is not None else None,
            "problem": ". ".join(problems), "unresolved": bool(problems), "quantity_issue": quantity_issue,
            "availability_unknown": offer.stock is None, "action": action}


def analog_card(candidate):
    packaging = size(candidate.amount, "шт" if candidate.unit == "уп" else candidate.unit)
    if not candidate.weighted and candidate.count > 1 and candidate.unit != "уп":
        packaging = f"{candidate.count:g} шт. · всего {packaging}"
    return {"key": candidate.pid, "name": candidate.name, "packaging": packaging,
            "price": rub(candidate.cost) if candidate.cost is not None else "Цена не подтверждена",
            "unit_price": _offer_unit_price(candidate), "price_unit": "кг" if candidate.weighted else "шт",
            "availability_unknown": candidate.stock is None, "promotion": candidate.promotion,
            "image": candidate.image}


def signed_analog_cards(purchase_id, store, snapshot, index, line_id, candidates):
    scope = [purchase_id, store, str(snapshot.ticket.request_id), line_id]
    alternatives = []
    selected_ids = {item.pid for item in snapshot.basket.all_at(index)}
    for candidate in candidates:
        if candidate.pid in selected_ids:
            continue
        if store == "vv":
            candidate = replace(candidate, stock=None)
        alternatives.append({**analog_card(candidate),
                             "token": signing.dumps([scope, asdict(candidate)], salt="comparison-analog", compress=True)})
    return alternatives
