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

from agregatorik.model import Offer, parse, split_list
from agregatorik.stores import LIVE_STORE_IDS, STORES, StoreError

from .comparison_presentation import _analog_card
from .models import Purchase, PurchaseOfferChoice, PurchaseStoreSearch
from .services.live_search import PIN_UNVERIFIED, live_product_photo, search_guest_pyaterochka, search_live_comparison, search_store
from .services.ownership import owner
from .services.quantities import effective_needs, extra_need, pin_target_key, removal_key, replacement_need, stored_extras
from .services.store_searches import (
    StaleStoreSearch, begin_store_search, choose_store_offer, finish_store_search, fresh_live_snapshot, read_store_search_status,
)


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
    try:
        ticket = begin_store_search(owner_id=current_owner, purchase_id=purchase.pk, store=store,
                                    first_only=request.POST.get("first") == "1")
    except (StaleStoreSearch, Purchase.DoesNotExist):
        return HttpResponse(status=409)
    if ticket is None:
        return redirect(destination)
    if ticket.revision != purchase.revision:
        finish_store_search(owner_id=current_owner, ticket=ticket, failed=True)
        return HttpResponse(status=409)
    if store == "5ka":
        return _refresh_guest_pyaterochka(purchase, ticket, current_owner)
    try:
        choices = dict(PurchaseOfferChoice.objects.filter(
                line__purchase=purchase, revision=purchase.revision, store=PurchaseOfferChoice.LIVE_STORES[store],
            ).values_list("line_id", "offer_key"))
        lines = list(purchase.lines.all())
        pinned = {
            index: int(choices[line.pk].removeprefix("live-"))
            for index, line in enumerate(lines) if line.pk in choices
        }
        custom = {}
        if pinned:
            custom["pinned"] = pinned
        stored_needs = effective_needs(purchase.text, lines, PurchaseOfferChoice.LIVE_STORES[store])
        if any(PurchaseOfferChoice.LIVE_STORES[store] in line.quantities for line in lines):
            custom["needs"] = stored_needs
        matching_lines = [line.text for line in lines] == split_list(purchase.text)
        if pinned and matching_lines:
            alternatives = stored_needs.copy()
            for index in pinned:
                alternatives[index] = replacement_need(stored_needs[index], lines[index].quantities, store)
            if alternatives != stored_needs:
                custom.update(needs=stored_needs, alternative_needs=alternatives)
        basket = search_live_comparison(purchase.text, store, purchase.address, **custom)
        if matching_lines:
            for index, line in enumerate(lines):
                stored_need = stored_needs[index]
                if line.quantities.get(PurchaseOfferChoice.LIVE_STORES[store]) or line.quantities.get(pin_target_key(store)):
                    basket.needs[index] = stored_need
                fallback = line.quantities.get(pin_target_key(store))
                if basket.errors.get(index) == PIN_UNVERIFIED and fallback and index in pinned:
                    target = replace(basket.needs[index], amount=fallback[0], unit=fallback[1])
                    try:
                        result = search_live_comparison(line.text, store, purchase.address,
                                                        pinned={0: pinned[index]}, needs=[target])
                        current = result.at(0)
                    except (StoreError, ValueError):
                        current = None
                    if current and current.pid == pinned[index]:
                        basket.choices[index] = [current, *(item for item in basket.choices[index] if item.pid != current.pid)]
                        basket.errors.pop(index, None)
                if line.quantities.get(removal_key(PurchaseOfferChoice.LIVE_STORES[store])):
                    basket.picks[index] = None
                for extra in stored_extras(line, store):
                    target = extra_need(basket.needs[index], extra)
                    try:
                        result = search_live_comparison(line.text, store, purchase.address,
                                                        pinned={0: extra.pid}, needs=[target])
                        current = result.at(0)
                    except (StoreError, ValueError):
                        current = None
                    if not current or current.pid != extra.pid:
                        # A stale promotion must not turn a failed lookup into a known price.
                        current = replace(extra, cost=None, promotion="", promo_unit_cost=None)
                    basket.extras.setdefault(index, []).append(current)
    except (ValueError, StoreError):
        accepted = finish_store_search(owner_id=current_owner, ticket=ticket, failed=True)
    else:
        accepted = finish_store_search(owner_id=current_owner, ticket=ticket, basket=basket)
    if not accepted:
        return HttpResponse(status=409)
    return redirect(destination)


def _refresh_guest_pyaterochka(purchase, ticket, current_owner):
    lookup = {"owner_id": current_owner, "purchase_id": purchase.pk, "store": ticket.store}
    try:
        needs = effective_needs(purchase.text, purchase.lines.all(), PurchaseOfferChoice.LIVE_STORES["5ka"])
        basket, sap = search_guest_pyaterochka(needs, purchase.address)
    except (ValueError, StoreError):
        accepted = finish_store_search(owner_id=current_owner, ticket=ticket, failed=True)
    else:
        accepted = finish_store_search(owner_id=current_owner, ticket=ticket, basket=basket)
    if not accepted:
        return HttpResponse(status=409)
    status = read_store_search_status(**lookup)
    if status is None or status.ticket != ticket:
        return HttpResponse(status=409)
    if status.status == "failed":
        return JsonResponse({"store": "5ka", "status": "failed", "error": status.failure_code}, status=502)
    snapshot = fresh_live_snapshot(current_owner, purchase, ticket.store)
    if snapshot is None or snapshot.ticket != ticket:
        return HttpResponse(status=409)
    return JsonResponse({"store": "5ka", "status": "ready", "sap": sap,
                         "choices": [[asdict(offer) for offer in row] for row in snapshot.basket.choices],
                         "errors": snapshot.basket.errors})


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
        alternatives.append({**_analog_card(candidate),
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
