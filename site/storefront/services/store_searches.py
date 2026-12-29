"""Owner- and revision-scoped storage for independent store search results.

Each purchase/store slot stores a sanitized product result and its request token.
Addresses, list text, links, credentials, and raw error messages are not stored.
"""

from dataclasses import asdict, dataclass, replace
from datetime import timedelta
import uuid

from agregatorik.model import Basket, Need, Offer, parse, split_list
from agregatorik.stores import STORES, LIVE_CHOICE_KEYS, StoreError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from storefront.models import Purchase, PurchaseOfferChoice, PurchaseStoreSearch
from .live_search import PIN_UNVERIFIED, search_live_comparison
from .quantities import effective_needs, extra_key, extra_need, offer_matches_need, pin_target_key, replacement_need, undo_target_key


class StaleStoreSearch(Exception):
    """The purchase changed while a search request was being registered."""


@dataclass(frozen=True)
class StoreSearchTicket:
    purchase_id: int
    revision: int
    store: str
    request_id: uuid.UUID


@dataclass(frozen=True)
class StoreSearchSnapshot:
    ticket: StoreSearchTicket
    basket: Basket
    refresh_status: str
    request_id: uuid.UUID
    last_success_at: object
    failure_code: str
    payload: dict

    @property
    def is_stale(self) -> bool:
        return self.refresh_status != "ready" or self.request_id != self.ticket.request_id


@dataclass(frozen=True)
class StoreSearchStatus:
    ticket: StoreSearchTicket
    status: str
    last_success_at: object | None
    failure_code: str


def begin_store_search(*, owner_id, purchase_id, store, first_only=False) -> StoreSearchTicket | None:
    """Register the latest request for one store without changing purchase revision."""
    if store not in STORES:
        raise ValueError("неизвестная сеть")

    request_id = uuid.uuid4()
    purchase = Purchase.objects.filter(pk=purchase_id, owner=owner_id).first()
    if purchase is None:
        raise Purchase.DoesNotExist

    slot, created = PurchaseStoreSearch.objects.get_or_create(
        purchase_id=purchase.pk,
        store=store,
        defaults={
            "request_id": request_id,
            "revision": purchase.revision,
            "status": "pending",
        },
    )
    if not created:
        if first_only and slot.revision == purchase.revision:
            return None
        changed = PurchaseStoreSearch.objects.filter(
            pk=slot.pk,
            request_id=slot.request_id,
            purchase__owner=owner_id,
            purchase__revision=purchase.revision,
        ).update(
            request_id=request_id,
            revision=purchase.revision,
            status="pending",
            failure_code="",
            handoff=None,
            started_at=timezone.now(),
            finished_at=None,
        )
        if changed != 1:
            raise StaleStoreSearch

    current_revision = Purchase.objects.filter(
        pk=purchase.pk, owner=owner_id
    ).values_list("revision", flat=True).first()
    if current_revision != purchase.revision:
        if created:
            PurchaseStoreSearch.objects.filter(
                purchase_id=purchase.pk, store=store, request_id=request_id, status="pending",
            ).delete()
        raise StaleStoreSearch

    return StoreSearchTicket(purchase.pk, purchase.revision, store, request_id)


def _error_code(message) -> str:
    text = str(message).casefold()
    if text == PIN_UNVERIFIED.casefold():
        return "pinned_unverified"
    if "429" in text:
        return "rate_limited"
    if text.startswith("http "):
        return "http_error"
    if "соедин" in text or "тайм-аут" in text or "timeout" in text or "сбой" in text:
        return "unavailable"
    return "search_error"


_ERROR_MESSAGES = {
    "pinned_unverified": PIN_UNVERIFIED,
    "rate_limited": "Сервис ограничил частоту запросов.",
    "http_error": "Сервис вернул ошибку.",
    "unavailable": "Не удалось связаться с сервисом.",
    "search_error": "Не удалось проверить эту позицию.",
}
_OFFER_FIELDS = {
    "pid", "name", "count", "cost", "amount", "unit", "stock",
    "weighted", "ean", "promotion", "promo_unit_cost",
}
_OFFER_REQUIRED_FIELDS = _OFFER_FIELDS - {"promo_unit_cost"}
_OFFER_FIELDS |= {"available", "stock_limit", "max_qty_per_order", "sale_step", "min_sale_qty",
                  "initial_sale_qty", "regular_unit_cost", "promo_min_qty"}


def _encode_basket(basket: Basket, base_needs=None) -> dict:
    choices = []
    for row in basket.choices:
        if not isinstance(row, (list, tuple)) or any(not isinstance(offer, Offer) for offer in row):
            raise ValueError("корзина содержит некорректный результат")
        choices.append([asdict(offer) for offer in row])
    errors = {}
    for index, message in basket.errors.items():
        if type(index) is not int or index < 0 or index >= len(choices):
            raise ValueError("корзина содержит некорректный индекс ошибки")
        errors[str(index)] = _error_code(message)
    quantities = {str(i): [need.amount, need.unit] for i, need in enumerate(basket.needs)
                  if base_needs is not None and need != base_needs[i]}
    payload = {"choices": choices, "errors": errors}
    if quantities:
        payload["quantities"] = quantities
    if basket.picks:
        payload["picks"] = {str(index): value for index, value in basket.picks.items()}
    if basket.extras:
        payload["extras"] = {str(index): [asdict(item) for item in items] for index, items in basket.extras.items() if items}
    if basket.originals:
        payload["originals"] = {str(index): pid for index, pid in basket.originals.items()}
    return payload


def _is_full_failure(basket: Basket) -> bool:
    """Market reports a total network refusal as errors for every empty row."""
    size = len(basket.needs)
    return (
        size > 0
        and len(basket.choices) == size
        and all(not row for row in basket.choices)
        and not any(item.cost is not None for item in basket.selected)
        and set(basket.errors) == set(range(size))
        and all(_error_code(message) != "pinned_unverified" for message in basket.errors.values())
    )


def _decode_basket(store: str, needs: list[Need], payload) -> Basket | None:
    if not isinstance(payload, dict) or set(payload) - {"choices", "errors", "picks", "quantities", "extras", "originals"}:
        return None
    choices_payload = payload.get("choices")
    errors_payload = payload.get("errors")
    if not isinstance(choices_payload, list) or len(choices_payload) != len(needs):
        return None
    if not isinstance(errors_payload, dict):
        return None
    choices = []
    for row in choices_payload:
        if not isinstance(row, list):
            return None
        decoded_row = []
        for item in row:
            if not isinstance(item, dict) or not _OFFER_REQUIRED_FIELDS <= set(item) <= _OFFER_FIELDS | {"image"}:
                return None
            try:
                offer = Offer(**item)
            except (TypeError, ValueError):
                return None
            if offer.promotion and offer.promo_unit_cost is None:
                return None
            decoded_row.append(offer)
        choices.append(decoded_row)
    errors = {}
    for raw_index, code in errors_payload.items():
        if not isinstance(raw_index, str) or not raw_index.isdecimal() or code not in _ERROR_MESSAGES:
            return None
        index = int(raw_index)
        if str(index) != raw_index or index >= len(needs):
            return None
        errors[index] = _ERROR_MESSAGES[code]
    picks = {}
    picks_payload = payload.get("picks", {})
    if not isinstance(picks_payload, dict):
        return None
    for position, index in picks_payload.items():
        if not position.isascii() or not position.isdecimal() or len(position) > 2:
            return None
        position = int(position)
        if position >= len(choices) or index is not None and (type(index) is not int or not 0 < index < len(choices[position])):
            return None
        picks[position] = index
    quantities = payload.get("quantities", {})
    if not isinstance(quantities, dict):
        return None
    effective = list(needs)
    for position, quantity in quantities.items():
        if (not position.isascii() or not position.isdecimal() or len(position) > 2
                or int(position) >= len(effective) or not isinstance(quantity, list) or len(quantity) != 2):
            return None
        amount, unit = quantity
        if type(amount) is not int or not 1 <= amount <= 100000 or unit not in ("г", "мл", "шт", "уп"):
            return None
        effective[int(position)] = replace(effective[int(position)], amount=amount, unit=unit)
    extras = {}
    extras_payload = payload.get("extras", {})
    if not isinstance(extras_payload, dict):
        return None
    for raw_index, items in extras_payload.items():
        if not isinstance(raw_index, str) or not raw_index.isascii() or not raw_index.isdecimal() or len(raw_index) > 2:
            return None
        index = int(raw_index)
        if index >= len(choices) or not isinstance(items, list):
            return None
        if any(not isinstance(item, dict) or not _OFFER_REQUIRED_FIELDS <= set(item) <= _OFFER_FIELDS | {"image"} for item in items):
            return None
        try:
            extras[index] = [Offer(**item) for item in items]
        except (TypeError, ValueError):
            return None
        if any(item.promotion and item.promo_unit_cost is None for item in extras[index]):
            return None
    originals = payload.get("originals", {})
    if not isinstance(originals, dict):
        return None
    try:
        originals = {int(index): pid for index, pid in originals.items()
                     if index.isascii() and index.isdecimal() and int(index) < len(choices)
                     and type(pid) is int and pid >= 0}
    except (AttributeError, ValueError):
        return None
    return Basket(store, effective, choices, errors=errors, picks=picks, extras=extras, originals=originals)


def choose_store_offer(*, owner_id, purchase_id, revision, store, request_id, line_id, product_id, searched=None, add=False):
    slots = PurchaseStoreSearch.objects.filter(
        purchase_id=purchase_id, purchase__owner=owner_id, purchase__revision=revision,
        store=store, request_id=request_id, revision=revision, status="ready",
        last_success_revision=revision, last_success_request_id=request_id,
        last_success_at__gte=timezone.now() - timedelta(minutes=15),
    )
    slot = slots.select_related("purchase").first()
    if slot is None:
        return False
    lines = list(slot.purchase.lines.all())
    line_ids = [line.pk for line in lines]
    if line_id not in line_ids or [line.text for line in lines] != split_list(slot.purchase.text):
        return False
    position = line_ids.index(line_id)
    basket = _decode_basket(store, parse(slot.purchase.text), slot.last_success_payload)
    if basket is None or position >= len(basket.choices):
        return False
    recovering = basket.errors.get(position) == PIN_UNVERIFIED
    if basket.picks.get(position, 0) is None or (position in basket.errors and not recovering):
        return False
    options = basket.choices[position]
    if add:
        candidate = searched or next((offer for offer in options if offer.pid == product_id), None)
        chosen = basket.at(position)
        if not chosen or not candidate or any(item.pid == candidate.pid for item in basket.all_at(position)):
            return False
        basket.extras.setdefault(position, []).append(candidate)
        payload = slot.last_success_payload
        update = _encode_basket(basket, parse(slot.purchase.text))
        line = lines[position]
        with transaction.atomic():
            ticket = uuid.uuid4()
            if slots.filter(last_success_payload=payload).update(
                request_id=ticket, last_success_request_id=ticket, last_success_payload=update, handoff=None,
            ) != 1:
                return False
            line.refresh_from_db()
            line.quantities[extra_key(store)] = [asdict(item) for item in basket.extras[position]]
            line.save(update_fields=["quantities"])
            PurchaseOfferChoice.objects.update_or_create(
                line=line, store=PurchaseOfferChoice.LIVE_STORES[store],
                defaults={"revision": revision, "offer_key": f"live-{chosen.pid}"},
            )
        return True
    if product_id is not None and any(item.pid == product_id for item in basket.extras.get(position, [])):
        return False
    line = lines[position]
    original_key = f"original:{store}"
    original_id = line.quantities.get(original_key)
    need = basket.needs[position]
    if original_id is not None:
        need = replacement_need(parse(slot.purchase.text)[position], line.quantities, store)
    if product_id is None and original_id == 0:
        payload = slot.last_success_payload
        extras = basket.extras.get(position, [])
        promoted = extras.pop(0) if extras else None
        if not extras:
            basket.extras.pop(position, None)
        basket.choices[position] = [promoted] if promoted else []
        if promoted:
            basket.needs[position] = extra_need(basket.needs[position], promoted)
        basket.picks.pop(position, None)
        basket.errors.pop(position, None)
        with transaction.atomic():
            ticket = uuid.uuid4()
            if slots.filter(last_success_payload=payload).update(
                request_id=ticket, last_success_request_id=ticket,
                last_success_payload=_encode_basket(basket, parse(slot.purchase.text)), handoff=None,
            ) != 1:
                return False
            line.refresh_from_db()
            line.quantities.pop(original_key, None)
            line.quantities.pop(pin_target_key(store), None)
            line.quantities.pop(undo_target_key(store), None)
            quantity_key = PurchaseOfferChoice.LIVE_STORES[store]
            if promoted:
                target = basket.needs[position]
                line.quantities[quantity_key] = [target.amount, target.unit]
                if extras:
                    line.quantities[extra_key(store)] = [asdict(item) for item in extras]
                else:
                    line.quantities.pop(extra_key(store), None)
                PurchaseOfferChoice.objects.update_or_create(
                    line=line, store=quantity_key,
                    defaults={"revision": revision, "offer_key": f"live-{promoted.pid}"},
                )
            else:
                line.quantities.pop(quantity_key, None)
                PurchaseOfferChoice.objects.filter(line=line, store=quantity_key).delete()
            line.save(update_fields=["quantities"])
        return True
    if product_id is None:
        if original_id is None and not recovering and basket.picks.get(position):
            original_id = options[0].pid
        if original_id is None:
            return False
        product_id = original_id
        undo = True
    else:
        undo = False
    restore_original = not undo and original_id not in (None, 0) and product_id == original_id
    current_offer = basket.at(position)
    initial_id = current_offer.pid if current_offer else options[0].pid if options else 0
    choice = next((i for i, offer in enumerate(options) if offer.pid == product_id), None)
    if searched is not None:
        if choice is None:
            choice = len(options)
            options.append(searched)
        else:
            options[choice] = searched
    if choice is None or not options:
        return False
    target = None
    if undo or restore_original:
        # Restore the requested quantity without treating store-specific packs as
        # units of the original request (e.g. 3 × 500 ml is 1.5 l, not 3 l).
        base = parse(slot.purchase.text)[position]
        target = basket.needs[position]
        selected = basket.at(position)
        saved_target = line.quantities.get(undo_target_key(store))
        saved_quantity = line.quantities.get(PurchaseOfferChoice.LIVE_STORES[store])
        if saved_target:
            target = replace(base, amount=saved_target[0], unit=saved_target[1])
        elif saved_quantity:
            if saved_quantity[1] == "уп" and base.unit != "уп":
                source_offer = options[choice]
                pin_target = line.quantities.get(pin_target_key(store))
                if selected and selected.unit == base.unit:
                    target = replace(base, amount=selected.amount, unit=selected.unit)
                elif not pin_target and source_offer.unit == base.unit and source_offer.count:
                    target = replace(base, amount=saved_quantity[0] * source_offer.amount // source_offer.count)
                else:
                    target = base
            else:
                target = replace(target, amount=saved_quantity[0], unit=saved_quantity[1])
        elif line.quantities.get(pin_target_key(store)):
            target = base
        if not offer_matches_need(target, options[choice]):
            # A cached card may cover the new request but still have stale price/quantity.
            try:
                restored = search_live_comparison(
                    line.text, store, slot.purchase.address,
                    pinned={0: product_id}, needs=[target],
                )
            except (StoreError, ValueError):
                return False
            offer = restored.at(0)
            if restored.errors or not offer or offer.pid != product_id:
                return False
            options[choice] = offer
    if any(item.pid == options[choice].pid for item in basket.extras.get(position, [])):
        return False
    if undo and choice:
        options.insert(0, options.pop(choice))
        choice = 0
    payload = slot.last_success_payload
    picks = dict(payload.get("picks", {}))
    if choice:
        picks[str(position)] = choice
    else:
        picks.pop(str(position), None)
    if searched is None and picks == payload.get("picks", {}) and not recovering and not undo:
        return True
    basket.picks = {int(index): value for index, value in picks.items()}
    basket.errors.pop(position, None)
    chosen = options[choice]
    if undo or restore_original:
        basket.originals.pop(position, None)
    elif original_id is None and not recovering:
        basket.originals[position] = initial_id
    base_needs = parse(slot.purchase.text)
    if undo or restore_original:
        basket.needs[position] = target
    elif chosen.unit != need.unit and (need.unit != "уп" or chosen.weighted):
        target = extra_need(need, chosen)
        basket.needs[position] = target
    else:
        target = need
        basket.needs[position] = need
    update = _encode_basket(basket, base_needs)
    with transaction.atomic():
        ticket = uuid.uuid4()
        if slots.filter(last_success_payload=payload).update(
            request_id=ticket, last_success_request_id=ticket, last_success_payload=update, handoff=None,
        ) != 1:
            return False
        line = lines[position]
        line.refresh_from_db()
        quantity_key = PurchaseOfferChoice.LIVE_STORES[store]
        if undo or restore_original:
            line.quantities.pop(original_key, None)
            line.quantities[quantity_key] = [target.amount, target.unit]
            line.quantities.pop(undo_target_key(store), None)
            line.quantities.pop(pin_target_key(store), None)
        elif original_id is None and not recovering:
            line.quantities[original_key] = initial_id
            line.quantities[undo_target_key(store)] = [need.amount, need.unit]
        # Retain the canonical request separately; the selected article can need
        # a package-count target for its own quantity checks.
        if undo or restore_original:
            line.quantities.pop(pin_target_key(store), None)
        elif chosen.unit != need.unit and (need.unit != "уп" or chosen.weighted):
            line.quantities[pin_target_key(store)] = [target.amount, target.unit]
            line.quantities[quantity_key] = [target.amount, target.unit]
        else:
            line.quantities.pop(pin_target_key(store), None)
            if original_id is not None:
                line.quantities[quantity_key] = [need.amount, need.unit]
        line.save(update_fields=["quantities"])
        PurchaseOfferChoice.objects.update_or_create(
            line=line, store=quantity_key,
            defaults={"revision": revision, "offer_key": f"live-{chosen.pid}"},
        )
    return True


def finish_store_search(*, owner_id, ticket, basket=None, failed=False) -> bool:
    """Persist one response only while its owner, revision and request ID match.

    True means the response was stored for the current token at transaction commit;
    it does not promise future freshness. Readers must use read_store_search, which
    checks the current owner, revision and request ID in the same database read.
    """
    if not isinstance(ticket, StoreSearchTicket):
        raise TypeError("нужен выданный сервером ticket поиска")
    if ticket.store not in STORES:
        return False
    if type(failed) is not bool:
        raise ValueError("failed должен быть bool")
    if failed and basket is not None or not failed and not isinstance(basket, Basket):
        raise ValueError("для успешного ответа нужна Basket, для сбоя Basket не передаётся")
    if isinstance(basket, Basket) and basket.store != ticket.store:
        return False
    status = "failed" if failed or isinstance(basket, Basket) and _is_full_failure(basket) else "ready"
    failure_code = ""
    if status == "failed":
        if isinstance(basket, Basket):
            codes = {_error_code(message) for message in basket.errors.values()}
            failure_code = codes.pop() if len(codes) == 1 else "network_error"
        else:
            failure_code = "unavailable"
    purchase = Purchase.objects.filter(
        pk=ticket.purchase_id, owner=owner_id, revision=ticket.revision,
    ).first()
    if purchase is None:
        return False
    payload = None
    if isinstance(basket, Basket):
        try:
            needs = effective_needs(purchase.text, purchase.lines.all(), LIVE_CHOICE_KEYS[ticket.store])
        except ValueError:
            return False
        if basket.store != ticket.store or basket.needs != needs or len(basket.choices) != len(needs):
            return False
        if status == "ready":
            payload = _encode_basket(basket, parse(purchase.text))
    updates = {"status": status, "failure_code": failure_code, "finished_at": timezone.now()}
    if status == "ready":
        updates.update(
            last_success_request_id=ticket.request_id,
            last_success_revision=ticket.revision,
            last_success_payload=payload,
            last_success_at=timezone.now(),
        )
    accepted = PurchaseStoreSearch.objects.filter(
        purchase_id=ticket.purchase_id,
        purchase__owner=owner_id,
        purchase__revision=ticket.revision,
        store=ticket.store,
        request_id=ticket.request_id,
        revision=ticket.revision,
        status="pending",
    ).update(**updates)
    return accepted == 1


def read_store_search(*, owner_id, purchase_id, store) -> StoreSearchSnapshot | None:
    """Read only a completed result still current for this owner and purchase.

    This is a point-in-time database check. A caller that delays applying the
    snapshot must re-read or revalidate its ticket before presenting it.
    """
    if store not in STORES:
        raise ValueError("неизвестная сеть")
    slot = PurchaseStoreSearch.objects.filter(
        purchase_id=purchase_id,
        purchase__owner=owner_id,
        purchase__revision=F("revision"),
        last_success_revision=F("revision"),
        store=store,
        last_success_payload__isnull=False,
        last_success_request_id__isnull=False,
    ).select_related("purchase").first()
    if slot is None:
        return None
    try:
        needs = parse(slot.purchase.text)
    except ValueError:
        return None
    basket = _decode_basket(store, needs, slot.last_success_payload)
    if basket is None:
        return None
    ticket = StoreSearchTicket(
        slot.purchase_id, slot.last_success_revision, slot.store, slot.last_success_request_id
    )
    return StoreSearchSnapshot(
        ticket, basket, slot.status, slot.request_id, slot.last_success_at, slot.failure_code, slot.last_success_payload
    )


def read_store_search_status(*, owner_id, purchase_id, store) -> StoreSearchStatus | None:
    """Read current request status, even before a network has succeeded once."""
    if store not in STORES:
        raise ValueError("неизвестная сеть")
    slot = PurchaseStoreSearch.objects.filter(
        purchase_id=purchase_id,
        purchase__owner=owner_id,
        purchase__revision=F("revision"),
        store=store,
    ).first()
    if slot is None:
        return None
    ticket = StoreSearchTicket(slot.purchase_id, slot.revision, slot.store, slot.request_id)
    last_success_at = (
        slot.last_success_at
        if slot.last_success_revision == slot.revision
        else None
    )
    return StoreSearchStatus(ticket, slot.status, last_success_at, slot.failure_code)


def fresh_live_snapshot(current_owner, purchase, store):
    snapshot = read_store_search(owner_id=current_owner, purchase_id=purchase.pk, store=store)
    if (snapshot and snapshot.ticket.revision == purchase.revision and not snapshot.is_stale
            and snapshot.last_success_at >= timezone.now() - timedelta(minutes=15)):
        return snapshot
    return None
