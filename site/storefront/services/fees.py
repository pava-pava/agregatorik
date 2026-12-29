import hashlib
import json
import re
import uuid
from dataclasses import asdict, replace
from decimal import Decimal, ROUND_HALF_UP
from agregatorik.model import rub
from ..demo_comparison import demo_fee_choices
from ..models import PurchaseOfferChoice
from .quantities import included_basket, removal_key


def _fee_key(purchase, store, live=False):
    return f"delivery_fees:{'demo' if purchase is None else purchase.pk}:{store}" + (":live" if live else "")


def _live_fee_choices(snapshot):
    return {"search": str(snapshot.ticket.request_id), "choices": snapshot.basket.picks, **({"extras": {str(i): [asdict(item) for item in items] for i, items in snapshot.basket.extras.items()}} if snapshot.basket.extras else {})} if snapshot else {}


def _saved_test_fee_choices(purchase, store):
    choices = {str(line_id): key for line_id, key in PurchaseOfferChoice.objects.filter(
        line__purchase=purchase, revision=purchase.revision, store=store,
    ).values_list("line_id", "offer_key")}
    for line_id, quantities in purchase.lines.values_list("pk", "quantities"):
        if store in quantities:
            choices[f"quantity:{line_id}"] = quantities[store]
        if quantities.get(removal_key(store)):
            choices[f"removed:{line_id}"] = True
    return choices


def _fee_signature(address, text, choices):
    raw = json.dumps([address, text, choices], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def demo_fee_signature(needs, store, choices, quantities):
    text = ";".join(need.label() for need in needs)
    return _fee_signature("Демонстрационный адрес", text, demo_fee_choices(choices, store, needs, quantities))


def live_fee_signature(purchase, snapshot):
    return _fee_signature(purchase.address, purchase.text, _live_fee_choices(snapshot))


def _fee_amount(value):
    value = value.strip()
    if not value:
        return None
    if len(value) > 16 or not re.fullmatch(r"\d+(?:[.,]\d{1,2})?", value):
        raise ValueError
    amount = Decimal(value.replace(',', '.'))
    if amount < 0:
        raise ValueError
    return int(amount * 100)


def _cashback_conditions(values):
    card, percent = values
    card = card.strip()
    rate = _fee_amount(percent)
    if len(card) > 60 or (rate is not None and rate > 10000):
        raise ValueError
    return {"card": card, "rate": rate}


def _cashback_review(conditions, total):
    rate = conditions.get("rate")
    result = {"card": conditions.get("card", ""),
              "rate": rub(rate).removesuffix(" ₽") if rate is not None else "",
              "return": None, "net": None, "estimated": False}
    if total is None or rate is None:
        return result
    amount = int((Decimal(total) * rate / 10000).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    result.update({"return": rub(amount), "net": rub(total - amount), "estimated": amount > 0})
    return result


def basket_fee_review(session, key, basket, signature, *, product_sum, check_quantity, show_feedback):
    record = session.get(key)
    if record and record.get("signature") != signature and not record.get("needs_review"):
        record["needs_review"] = True
        session[key] = record
    feedback = session.pop(key + ":feedback", {}) if show_feedback else {}
    fees = record.get("fees", [None, None, None]) if record else [None, None, None]
    included = included_basket(basket, check_quantity=check_quantity)
    priced = replace(included, fees=tuple(fees))
    products_complete = bool(included.selected) and len(included.selected) == len(included.needs) and all(offer.cost is not None for offer in included.selected)
    products_issue = included.issue
    products_clear = products_complete and not products_issue
    short = max(0, fees[2] - basket.subtotal) if fees[2] is not None and products_clear else 0
    active = bool(record and record.get("signature") == signature and not record.get("needs_review"))
    total = priced.total if active else None
    cashback_review = _cashback_review(record.get("cashback", {}) if record else {}, total)
    if feedback.get("cashback_values") is not None:
        cashback_review.update(dict(zip(("card", "rate"), feedback["cashback_values"])))
        cashback_review.update({"return": None, "net": None})
    return {
        "signature": signature,
        "values": feedback.get("values", [rub(v).removesuffix(" ₽") if v is not None else "" for v in fees]),
        "error": feedback.get("error", ""), "saved": active, "stale": bool(record and not active),
        "total": rub(total) if total is not None else None,
        "cashback": cashback_review,
        "issue": priced.issue if active and priced.issue else "",
        "shortage": rub(short) if active and short else None,
        "product_sum": f"За товары {product_sum}" if product_sum else "Сумма товаров неизвестна",
    }


def save_fee_review(session, key, signature, form, values):
    """Save confirmed fees or retain input and return the validation message."""
    cashback_fields = ("cashback_card", "cashback_rate")
    cashback_values = [form.get(field, "") for field in cashback_fields] if any(field in form for field in cashback_fields) else None
    cashback = None
    try:
        fees = [_fee_amount(value) for value in values]
        error = ""
    except (ValueError, ArithmeticError):
        fees, error = None, "Введите неотрицательные суммы не более чем с двумя знаками после запятой. Пустое поле означает неизвестную сумму."
    if not error and cashback_values is not None:
        try:
            cashback = _cashback_conditions(cashback_values)
        except (ValueError, ArithmeticError):
            error = "Укажите ставку кешбэка от 0 до 100% и название карты до 60 символов."
    if error:
        session[key + ":feedback"] = {"values": values, "error": error, "cashback_values": cashback_values}
    else:
        prior = session.get(key, {})
        version = prior.get("version") if prior.get("fees") == fees and prior.get("signature") == signature else None
        cashback = prior.get("cashback", {}) if cashback is None else cashback
        session[key] = {"fees": fees, "signature": signature, "needs_review": False,
                                "version": version or uuid.uuid4().hex, "cashback": cashback}
        if cashback.get("card"):
            names = session.get("cashback_cards", [])
            session["cashback_cards"] = [cashback["card"], *[name for name in names if name != cashback["card"]]][:10]
        session.pop(key + ":feedback", None)
    return error
