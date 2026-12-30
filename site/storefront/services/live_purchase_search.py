import re
import uuid
from dataclasses import asdict, dataclass, replace

from django.core import signing
from django.core.cache import cache

from agregatorik.model import Offer, parse, split_list
from agregatorik.stores import LIVE_STORE_IDS, STORES, StoreError

from ..models import Purchase, PurchaseOfferChoice, PurchaseStoreSearch
from .live_search import PIN_UNVERIFIED, live_product_photo, search_guest_pyaterochka, search_live_comparison, search_store
from .quantities import effective_needs, extra_need, pin_target_key, removal_key, replacement_need, stored_extras
from .store_searches import (
    StaleStoreSearch, begin_store_search, choose_store_offer, finish_store_search, fresh_live_snapshot, read_store_search_status,
)


def search_saved_live_basket(purchase, store):
    store_key = PurchaseOfferChoice.LIVE_STORES[store]
    choices = dict(PurchaseOfferChoice.objects.filter(
            line__purchase=purchase, revision=purchase.revision, store=store_key,
        ).values_list("line_id", "offer_key"))
    lines = list(purchase.lines.all())
    pinned = {
        index: int(choices[line.pk].removeprefix("live-"))
        for index, line in enumerate(lines) if line.pk in choices
    }
    custom = {}
    if pinned:
        custom["pinned"] = pinned
    stored_needs = effective_needs(purchase.text, lines, store_key)
    if any(store_key in line.quantities for line in lines):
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
            fallback = line.quantities.get(pin_target_key(store))
            if line.quantities.get(store_key) or fallback:
                basket.needs[index] = stored_need
            if basket.errors.get(index) == PIN_UNVERIFIED and fallback and index in pinned:
                target = replace(basket.needs[index], amount=fallback[0], unit=fallback[1])
                current = _find_saved_offer(line.text, store, purchase.address, pinned[index], target)
                if current and current.pid == pinned[index]:
                    basket.choices[index] = [current, *(item for item in basket.choices[index] if item.pid != current.pid)]
                    basket.errors.pop(index, None)
            if line.quantities.get(removal_key(store_key)):
                basket.picks[index] = None
            for extra in stored_extras(line, store):
                target = extra_need(basket.needs[index], extra)
                current = _find_saved_offer(line.text, store, purchase.address, extra.pid, target)
                if not current or current.pid != extra.pid:
                    # A stale promotion must not turn a failed lookup into a known price.
                    current = replace(extra, cost=None, promotion="", promo_unit_cost=None)
                basket.extras.setdefault(index, []).append(current)
    return basket


def _find_saved_offer(text, store, address, product_id, need):
    try:
        result = search_live_comparison(text, store, address, pinned={0: product_id}, needs=[need])
        return result.at(0)
    except (StoreError, ValueError):
        return None


@dataclass(frozen=True)
class StoreRefreshResult:
    accepted: bool
    pilot_payload: dict | None = None


def refresh_saved_live_basket(purchase, store, current_owner, *, first_only):
    try:
        ticket = begin_store_search(owner_id=current_owner, purchase_id=purchase.pk, store=store,
                                    first_only=first_only)
    except (StaleStoreSearch, Purchase.DoesNotExist):
        return StoreRefreshResult(accepted=False)
    if ticket is None:
        return StoreRefreshResult(accepted=True)
    if ticket.revision != purchase.revision:
        finish_store_search(owner_id=current_owner, ticket=ticket, failed=True)
        return StoreRefreshResult(accepted=False)
    if store == "5ka":
        return _refresh_guest_pyaterochka(purchase, ticket, current_owner)
    try:
        basket = search_saved_live_basket(purchase, store)
    except (ValueError, StoreError):
        accepted = finish_store_search(owner_id=current_owner, ticket=ticket, failed=True)
    else:
        accepted = finish_store_search(owner_id=current_owner, ticket=ticket, basket=basket)
    if not accepted:
        return StoreRefreshResult(accepted=False)
    return StoreRefreshResult(accepted=True)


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
        return StoreRefreshResult(accepted=False)
    status = read_store_search_status(**lookup)
    if status is None or status.ticket != ticket:
        return StoreRefreshResult(accepted=False)
    if status.status == "failed":
        return StoreRefreshResult(accepted=True, pilot_payload={"store": "5ka", "status": "failed", "error": status.failure_code})
    snapshot = fresh_live_snapshot(current_owner, purchase, ticket.store)
    if snapshot is None or snapshot.ticket != ticket:
        return StoreRefreshResult(accepted=False)
    return StoreRefreshResult(accepted=True, pilot_payload={"store": "5ka", "status": "ready", "sap": sap,
                         "choices": [[asdict(offer) for offer in row] for row in snapshot.basket.choices],
                         "errors": snapshot.basket.errors})


def saved_live_analog_target(purchase, store, request_id, line_id):
    snapshot = fresh_live_snapshot(purchase.owner, purchase, store)
    lines = list(purchase.lines.all())
    line_ids = [str(line.pk) for line in lines]
    if not snapshot or str(snapshot.ticket.request_id) != request_id or line_id not in line_ids:
        return None
    index = line_ids.index(line_id)
    if snapshot.basket.picks.get(index, 0) is None or (
        index in snapshot.basket.errors and snapshot.basket.errors[index] != PIN_UNVERIFIED
    ):
        return None
    return snapshot, index, lines[index]


def saved_live_analog_snapshot_is_current(purchase, store, request_id):
    return PurchaseStoreSearch.objects.filter(
        purchase__owner=purchase.owner, purchase__revision=purchase.revision,
        purchase=purchase, store=store, request_id=request_id, status="ready",
    ).exists()


def search_saved_live_analogs(purchase, store, query, saved_need, quantities):
    address = purchase.address
    spec = STORES[store]
    if spec.address_catalog and not re.search(r"\bмосква\b", address, re.I):
        address = f"Москва, {address}"
    need = replacement_need(saved_need, quantities, store)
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
        return None
    if result.errors:
        return None
    return result.choices[0]


def apply_live_offer_choice(purchase, current_owner, store, form):
    searched = None
    try:
        request_id = uuid.UUID(form.get("request_id", ""))
        line_id = uuid.UUID(form.get("line_id", ""))
        if token := form.get("searched_offer"):
            scope, data = signing.loads(token, salt="comparison-analog", max_age=900)
            if scope != [purchase.pk, store, str(request_id), str(line_id)]:
                return "wrong_scope", None
            searched = Offer(**data)
            product_id = searched.pid
        else:
            product_id = None if form.get("action") == "undo" else int(form.get("offer_key", ""))
    except (ValueError, signing.BadSignature, TypeError):
        return "invalid", None
    if not choose_store_offer(owner_id=current_owner, purchase_id=purchase.pk, revision=purchase.revision,
                              store=store, request_id=request_id, line_id=line_id, product_id=product_id, searched=searched,
                              add=form.get("action") == "add"):
        return "stale", None
    return "selected", line_id


def saved_live_product_photo(purchase, current_owner, store, product_id):
    if store not in LIVE_STORE_IDS or not STORES[store].photos:
        return None
    snapshot = fresh_live_snapshot(current_owner, purchase, store)
    if not snapshot or not any(item.pid == product_id for item in snapshot.basket.selected):
        return None
    key = f"catalog-photo:{purchase.pk}:{purchase.revision}:{store}:{product_id}"
    return cache.get_or_set(key, lambda: live_product_photo(store, product_id, purchase.address), timeout=300)
