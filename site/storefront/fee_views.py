from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from agregatorik.stores import LIVE_STORE_IDS, STORES

from .basket_presentation import comparison_side
from .demo_comparison import demo_quantities, load_demo_offer_choices
from .demo import example
from .models import Purchase
from .services.fees import (
    _fee_key, _fee_signature, _saved_test_fee_choices, demo_fee_signature, live_fee_signature, save_fee_review,
)
from .services.ownership import owner
from .services.store_searches import fresh_live_snapshot


@require_POST
def delivery_fees(request, purchase_id=None):
    live = purchase_id is not None and request.POST.get("live") == "1"
    store = request.POST.get("store", "")
    if purchase_id is None:
        demo_needs, _, _ = example()
        signature = demo_fee_signature(demo_needs, store, load_demo_offer_choices(request, demo_needs), demo_quantities(request))
        destination = reverse("demo")
    else:
        purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
        revision = request.POST.get("revision", "")
        if not revision.isdecimal() or int(revision) != purchase.revision:
            return HttpResponse("Список или адрес изменился. Обновите сравнение.", status=409)
        destination = reverse("purchase_comparison", kwargs={"purchase_id": purchase.pk})
    if store not in (STORES if purchase_id is None else LIVE_STORE_IDS):
        return HttpResponse(status=400)
    if live:
        snapshot = fresh_live_snapshot(owner(request), purchase, store)
        if snapshot is None:
            return HttpResponse("Обновите живую выдачу перед сверкой тарифа.", status=409)
        signature = live_fee_signature(purchase, snapshot)
    elif purchase_id is not None:
        choices = _saved_test_fee_choices(purchase, store) if store in ("lenta", "vv") else {}
        signature = _fee_signature(purchase.address, purchase.text, choices)
    if request.POST.get("signature") != signature:
        return HttpResponse("Список, адрес или выбранные товары изменились. Обновите сравнение.", status=409)
    side = comparison_side(store)
    values = request.POST.getlist("fee")
    if len(values) != 3:
        return HttpResponse(status=400)
    key = _fee_key(None if purchase_id is None else purchase, store, live)
    error = save_fee_review(request.session, key, signature, request.POST, values)
    return redirect(f"{destination}?{'live=1&' if live else ''}fees_{'error' if error else 'saved'}={side}#fees-result-{side}")
