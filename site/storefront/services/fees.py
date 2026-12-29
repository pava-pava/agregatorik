import hashlib
import json
import re
from dataclasses import asdict
from decimal import Decimal, ROUND_HALF_UP
from agregatorik.model import rub
from ..models import PurchaseOfferChoice
from .quantities import removal_key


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
