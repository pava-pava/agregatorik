import uuid

from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from agregatorik.stores import LIVE_STORE_IDS, STORES

from .comparison_presentation import _demo_fee_choices, _demo_offer_choices, _demo_quantities, _demo_side
from .demo import example
from .models import Purchase
from .services.fees import (
    _cashback_conditions, _fee_amount, _fee_key, _fee_signature, _live_fee_choices, _saved_test_fee_choices,
)
from .services.ownership import owner
from .services.store_searches import fresh_live_snapshot


@require_POST
def delivery_fees(request, purchase_id=None):
    live = purchase_id is not None and request.POST.get("live") == "1"
    if purchase_id is None:
        demo_needs, _, _ = example()
        address, text = "Демонстрационный адрес", ";".join(need.label() for need in demo_needs)
        store = request.POST.get("store", "")
        choices = _demo_fee_choices(_demo_offer_choices(request, demo_needs), store, demo_needs, _demo_quantities(request))
        destination = reverse("demo")
    else:
        purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
        store = request.POST.get("store", "")
        revision = request.POST.get("revision", "")
        if not revision.isdecimal() or int(revision) != purchase.revision:
            return HttpResponse("Список или адрес изменился. Обновите сравнение.", status=409)
        address, text = purchase.address, purchase.text
        choices = _saved_test_fee_choices(purchase, store) if store in ("lenta", "vv") and not live else {}
        destination = reverse("purchase_comparison", kwargs={"purchase_id": purchase.pk})
    if store not in (STORES if purchase_id is None else LIVE_STORE_IDS):
        return HttpResponse(status=400)
    if live:
        snapshot = fresh_live_snapshot(owner(request), purchase, store)
        if snapshot is None:
            return HttpResponse("Обновите живую выдачу перед сверкой тарифа.", status=409)
        choices = _live_fee_choices(snapshot)
    signature = _fee_signature(address, text, choices)
    if request.POST.get("signature") != signature:
        return HttpResponse("Список, адрес или выбранные товары изменились. Обновите сравнение.", status=409)
    side = _demo_side(store)
    values = request.POST.getlist("fee")
    if len(values) != 3:
        return HttpResponse(status=400)
    cashback_fields = ("cashback_card", "cashback_rate")
    cashback_values = [request.POST.get(field, "") for field in cashback_fields] if any(field in request.POST for field in cashback_fields) else None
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
    key = _fee_key(None if purchase_id is None else purchase, store, live)
    if error:
        request.session[key + ":feedback"] = {"values": values, "error": error, "cashback_values": cashback_values}
    else:
        prior = request.session.get(key, {})
        version = prior.get("version") if prior.get("fees") == fees and prior.get("signature") == signature else None
        cashback = prior.get("cashback", {}) if cashback is None else cashback
        request.session[key] = {"fees": fees, "signature": signature, "needs_review": False,
                                "version": version or uuid.uuid4().hex, "cashback": cashback}
        if cashback.get("card"):
            names = request.session.get("cashback_cards", [])
            request.session["cashback_cards"] = [cashback["card"], *[name for name in names if name != cashback["card"]]][:10]
        request.session.pop(key + ":feedback", None)
    return redirect(f"{destination}?{'live=1&' if live else ''}fees_{'error' if error else 'saved'}={side}#fees-result-{side}")
