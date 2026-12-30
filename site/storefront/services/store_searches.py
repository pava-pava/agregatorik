"""Owner- and revision-scoped storage for independent store search results.

Each purchase/store slot stores a sanitized product result and its request token.
Addresses, list text, links, credentials, and raw error messages are not stored.
"""

from dataclasses import dataclass
from datetime import timedelta
import uuid

from agregatorik.model import Basket, parse
from agregatorik.stores import STORES, LIVE_CHOICE_KEYS
from django.db.models import F
from django.utils import timezone

from storefront.models import Purchase, PurchaseStoreSearch
from .basket_snapshot import decode_basket, encode_basket, search_error_code
from .quantities import effective_needs


_LIVE_SNAPSHOT_TTL = timedelta(minutes=15)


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


def _is_full_failure(basket: Basket) -> bool:
    """Market reports a total network refusal as errors for every empty row."""
    size = len(basket.needs)
    return (
        size > 0
        and len(basket.choices) == size
        and all(not row for row in basket.choices)
        and not any(item.cost is not None for item in basket.selected)
        and set(basket.errors) == set(range(size))
        and all(search_error_code(message) != "pinned_unverified" for message in basket.errors.values())
    )


def ready_store_slots(*, owner_id, purchase_id, revision, store):
    return PurchaseStoreSearch.objects.filter(
        purchase_id=purchase_id, purchase__owner=owner_id, purchase__revision=revision,
        store=store, status="ready", revision=revision,
        request_id=F("last_success_request_id"), last_success_revision=revision,
        last_success_at__gte=timezone.now() - _LIVE_SNAPSHOT_TTL,
    )


def replace_saved_snapshot(slots, saved, payload, ticket, *, revision=None):
    updates = {
        "request_id": ticket,
        "last_success_request_id": ticket,
        "last_success_payload": payload,
        "handoff": None,
    }
    if revision is not None:
        updates.update(revision=revision, last_success_revision=revision)
    return slots.filter(last_success_payload=saved).update(**updates)


def _search_result_status(basket, failed):
    status = "failed" if failed or isinstance(basket, Basket) and _is_full_failure(basket) else "ready"
    failure_code = ""
    if status == "failed":
        if isinstance(basket, Basket):
            codes = {search_error_code(message) for message in basket.errors.values()}
            failure_code = codes.pop() if len(codes) == 1 else "network_error"
        else:
            failure_code = "unavailable"
    return status, failure_code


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
    status, failure_code = _search_result_status(basket, failed)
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
            payload = encode_basket(basket, parse(purchase.text))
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
    basket = decode_basket(store, needs, slot.last_success_payload)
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
            and snapshot.last_success_at >= timezone.now() - _LIVE_SNAPSHOT_TTL):
        return snapshot
    return None
