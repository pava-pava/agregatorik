import re
import uuid
from dataclasses import asdict, replace

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from agregatorik.model import Offer, parse
from agregatorik.stores import LIVE_STORE_IDS, STORES, StoreError

from .models import Purchase, PurchaseOfferChoice, PurchaseStoreSearch
from .offer_presentation import analog_card
from .services.live_purchase_search import refresh_saved_live_basket
from .services.live_search import PIN_UNVERIFIED, live_product_photo, search_store
from .services.ownership import owner
from .services.quantities import replacement_need
from .services.store_searches import choose_store_offer, fresh_live_snapshot


@require_POST
def refresh_live_comparison(request, purchase_id):
    current_owner = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=current_owner)
    store = request.POST.get("store")
    if store == "5ka":
        if not request.user.is_authenticated or current_owner not in settings.X5_GUEST_PILOT_OWNER_IDS:
            return HttpResponse(status=409)
    elif store not in LIVE_STORE_IDS:
        return HttpResponse(status=409)
    if request.POST.get("revision") != str(purchase.revision):
        return HttpResponse(status=409)
    destination = f"{reverse('purchase_comparison', args=[purchase.pk])}?live=1"
    result = refresh_saved_live_basket(
        purchase, store, current_owner, first_only=request.POST.get("first") == "1",
    )
    if not result.accepted:
        return HttpResponse(status=409)
    if result.pilot_payload is not None:
        status = 502 if result.pilot_payload["status"] == "failed" else 200
        return JsonResponse(result.pilot_payload, status=status)
    return redirect(destination)


@require_POST
def choose_live_offer(request, purchase_id):
    current_owner = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=current_owner)
    store = request.POST.get("store")
    if store not in LIVE_STORE_IDS or request.POST.get("revision") != str(purchase.revision):
        return HttpResponse(status=409)
    searched = None
    try:
        request_id = uuid.UUID(request.POST.get("request_id", ""))
        line_id = uuid.UUID(request.POST.get("line_id", ""))
        if token := request.POST.get("searched_offer"):
            scope, data = signing.loads(token, salt="comparison-analog", max_age=900)
            if scope != [purchase.pk, store, str(request_id), str(line_id)]:
                return HttpResponse(status=409)
            searched = Offer(**data)
            product_id = searched.pid
        else:
            product_id = None if request.POST.get("action") == "undo" else int(request.POST.get("offer_key", ""))
    except (ValueError, signing.BadSignature, TypeError):
        return HttpResponse(status=400)
    if not choose_store_offer(owner_id=current_owner, purchase_id=purchase.pk, revision=purchase.revision,
                              store=store, request_id=request_id, line_id=line_id, product_id=product_id, searched=searched,
                              add=request.POST.get("action") == "add"):
        return HttpResponse("Выдача изменилась. Обновите предложения.", status=409)
    return redirect(f"{reverse('purchase_comparison', args=[purchase.pk])}?live=1#product-{line_id}")


@require_POST
@never_cache
def search_live_analog(request, purchase_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    store = request.POST.get("store", "")
    if store not in LIVE_STORE_IDS or not STORES[store].substitutes or request.POST.get("revision") != str(purchase.revision):
        return HttpResponse(status=409)
    snapshot = fresh_live_snapshot(purchase.owner, purchase, store)
    lines = list(purchase.lines.all())
    line_ids = [str(line.pk) for line in lines]
    line_id = request.POST.get("line_id", "")
    if not snapshot or str(snapshot.ticket.request_id) != request.POST.get("request_id") or line_id not in line_ids:
        return HttpResponse(status=409)
    index = line_ids.index(line_id)
    if snapshot.basket.picks.get(index, 0) is None or (
        index in snapshot.basket.errors and snapshot.basket.errors[index] != PIN_UNVERIFIED
    ):
        return HttpResponse(status=409)
    query = " ".join(request.POST.get("q", "").split()).casefold()
    if not query or len(query) > 70:
        return HttpResponse(status=400)
    address = purchase.address
    spec = STORES[store]
    if spec.address_catalog and not re.search(r"\bмосква\b", address, re.I):
        address = f"Москва, {address}"
    need = replacement_need(snapshot.basket.needs[index], lines[index].quantities, store)
    need = replace(need, query=query)
    try:
        seller = spec.label
        lookup = {"address": address if spec.address_catalog else None, "include_images": spec.photos}
        result = search_store(purchase.text, seller, needs=[need], **lookup).basket
        if not result.errors and not result.choices[0]:
            try:
                parsed = parse(query)
            except ValueError:
                parsed = []
            fallback = parsed[0] if len(parsed) == 1 else replace(need, amount=1, unit="уп")
            if fallback != need:
                result = search_store(purchase.text, seller, needs=[fallback], **lookup).basket
    except (StoreError, ValueError):
        return HttpResponse(status=502)
    if result.errors:
        return HttpResponse(status=502)
    if not PurchaseStoreSearch.objects.filter(
        purchase__owner=purchase.owner, purchase__revision=purchase.revision,
        purchase=purchase, store=store, request_id=snapshot.ticket.request_id, status="ready",
    ).exists():
        return HttpResponse(status=409)
    scope = [purchase.pk, store, str(snapshot.ticket.request_id), line_id]
    alternatives = []
    selected_ids = {item.pid for item in snapshot.basket.all_at(index)}
    for candidate in result.choices[0]:
        if candidate.pid in selected_ids:
            continue
        if store == "vv":
            candidate = replace(candidate, stock=None)
        alternatives.append({**analog_card(candidate),
                             "token": signing.dumps([scope, asdict(candidate)], salt="comparison-analog", compress=True)})
    return render(request, "storefront/_analog_cards.html", {
        "substitute_options": alternatives, "purchase": purchase, "store": store,
        "can_add": snapshot.basket.at(index) is not None, "row": {"line_id": line_id}, "ticket": snapshot.ticket, "offer_revision": purchase.revision,
    })


@require_GET
@never_cache
def comparison_product_photo(request, purchase_id, store, product_id):
    current_owner = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=current_owner)
    if store not in LIVE_STORE_IDS or not STORES[store].photos:
        return HttpResponse(status=404)
    snapshot = fresh_live_snapshot(current_owner, purchase, store)
    if not snapshot or not any(item.pid == product_id for item in snapshot.basket.selected):
        return HttpResponse(status=404)
    key = f"catalog-photo:{purchase.pk}:{purchase.revision}:{store}:{product_id}"
    url = cache.get_or_set(key, lambda: live_product_photo(store, product_id, purchase.address), timeout=300)
    return redirect(url) if url else HttpResponse(status=404)
