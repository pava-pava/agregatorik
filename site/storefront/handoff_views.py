import uuid
from dataclasses import asdict
from datetime import timedelta

from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from agregatorik.model import Basket, Offer
from agregatorik.service import Market
from agregatorik.stores import StoreError
from .models import Purchase, PurchaseStoreSearch
from .services.handoff import SELLERS, recheck
from .services.quantities import included_basket
from .services.ownership import owner
from .services.fees import _fee_key, _fee_signature, _live_fee_choices
from .services.store_searches import fresh_live_snapshot


@never_cache
@require_http_methods(["GET", "POST"])
def seller_handoff(request, purchase_id, store):
    if store not in SELLERS:
        raise Http404
    buyer = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=buyer)
    destination = reverse("seller_handoff", args=[purchase.pk, store])
    snapshot = fresh_live_snapshot(buyer, purchase, store)
    slots = PurchaseStoreSearch.objects.filter(
        purchase_id=purchase.pk, purchase__owner=buyer, purchase__revision=purchase.revision,
        store=store, status="ready", revision=purchase.revision,
        request_id=F("last_success_request_id"), last_success_revision=purchase.revision,
        last_success_at__gte=timezone.now() - timedelta(minutes=15),
    )
    fee_key = _fee_key(purchase, store, True)
    session_key = fee_key + ":handoff"
    fee_info = request.session.get(fee_key, {})
    signature = _fee_signature(purchase.address, purchase.text, _live_fee_choices(snapshot))
    has_fees = fee_info.get("signature") == signature
    fees = fee_info["fees"] if has_fees else [None, None, None]
    fee_version = fee_info.get("version") if has_fees else None
    slot = slots.filter(request_id=snapshot.ticket.request_id).first() if snapshot else None
    if slot:
        # A concurrent offer choice can change the payload without changing the search UUID.
        if slot.last_success_payload.get("picks", {}) != {
            str(index): pick for index, pick in snapshot.basket.picks.items()
        } or slot.last_success_payload.get("extras", {}) != {
            str(index): [asdict(item) for item in items] for index, items in snapshot.basket.extras.items()
        }:
            slot = None
        else:
            slots = slots.filter(pk=slot.pk, last_success_payload=slot.last_success_payload)
    state = slot.handoff if slot else None
    now = timezone.now().timestamp()
    current = (state and state.get("fee_version") == fee_version and state["fees_at_check"] == fees
               and now - state["created"] < 900)
    busy = state and (
        state["status"] == "checking" and now - state["started"] < 480
        or state["status"] == "sending" and now - state["started"] < 120
    )

    def page(message="", status=200):
        review = state if current else None
        saved = request.session.get(session_key, {})
        link = saved.get("link") if review and review["status"] == "sent" and saved.get("id") == review["id"] else ""
        return render(request, "storefront/handoff.html", {
            "purchase": purchase, "store": store, "seller": SELLERS[store], "review": review,
            "link": link, "available": slot is not None, "busy": busy, "message": message,
        }, status=status)

    if request.method == "GET":
        return page()
    if not slot or request.POST.get("revision") != str(purchase.revision):
        return page("Список, адрес или выдача изменились. Обновите предложения в сравнении.", 409)
    source = included_basket(snapshot.basket, check_quantity=True)
    if not source.needs:
        return page("В этой корзине нет товаров для передачи.", 409)
    if request.POST.get("action") == "review":
        if busy:
            return page("Проверка или передача уже выполняется. Обновите страницу через несколько секунд.", 409)
        pending = {
            "id": uuid.uuid4().hex, "status": "checking", "created": now, "started": now,
            "fees_at_check": fees, "fee_version": fee_version,
        }
        claim = slots.filter(handoff=state) if state else slots.filter(handoff__isnull=True)
        if not claim.update(handoff=pending):
            return page("Состав изменился. Вернитесь к сравнению и повторите проверку.", 409)
        request.session.pop(session_key, None)
        try:
            data = recheck(purchase, source, fees)
        except (StoreError, AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
            data = {"issue": "Сеть не подтвердила состав. Повторите проверку.", "rows": []}
        checked = {**pending, **data, "status": "reviewed", "created": timezone.now().timestamp()}
        if not slots.filter(handoff=pending).update(handoff=checked):
            return page("Состав изменился во время проверки. Вернитесь к сравнению.", 409)
        return redirect(destination)
    if request.POST.get("action") != "confirm":
        return page("Неизвестное действие.", 400)
    if not current or request.POST.get("review_id") != state["id"]:
        return page("Подтверждение устарело. Проверьте состав заново.", 409)
    if state["status"] in ("sending", "sent", "failed"):
        return redirect(destination)
    if state["status"] != "reviewed" or state["issue"] or not state["offers"]:
        return page("Состав пока нельзя передать.", 409)

    sending = {**state, "status": "sending", "started": now}
    if not slots.filter(handoff=state).update(handoff=sending):
        return redirect(destination)
    selected = [Offer(**item) for item in state["offers"]]
    basket = Basket(SELLERS[store], source.needs, [[item] for item in selected], fees=fees)
    try:
        link = Market().share(basket)
    except (StoreError, AttributeError, KeyError, TypeError, ValueError):
        slots.filter(handoff=sending).update(handoff={**sending, "status": "failed"})
    else:
        if slots.filter(handoff=sending).update(handoff={**sending, "status": "sent"}):
            request.session[session_key] = {"id": state["id"], "link": link}
    return redirect(destination)
