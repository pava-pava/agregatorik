import uuid

from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from agregatorik.model import Basket, Offer
from agregatorik.service import Market
from agregatorik.stores import StoreError
from .models import Purchase
from .services.handoff import SELLERS, load_handoff_context, recheck
from .services.quantities import included_basket
from .services.ownership import owner


@never_cache
@require_http_methods(["GET", "POST"])
def seller_handoff(request, purchase_id, store):
    if store not in SELLERS:
        raise Http404
    buyer = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=buyer)
    destination = reverse("seller_handoff", args=[purchase.pk, store])
    handoff = load_handoff_context(request.session, purchase, buyer, store)
    snapshot, slots, slot = handoff.snapshot, handoff.slots, handoff.slot
    session_key, fees, fee_version = handoff.session_key, handoff.fees, handoff.fee_version
    state, now, current, busy = handoff.state, handoff.now, handoff.current, handoff.busy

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
