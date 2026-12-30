from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from agregatorik.model import Basket, Offer
from agregatorik.service import Market
from agregatorik.stores import StoreError
from .models import Purchase
from .services.handoff import SELLERS, load_handoff_context, review_handoff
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
    session_key, fees = handoff.session_key, handoff.fees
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
        error = review_handoff(request.session, purchase, source, handoff)
        if error:
            return page(error, 409)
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
