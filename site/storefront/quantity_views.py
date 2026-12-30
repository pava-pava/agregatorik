from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from agregatorik.model import split_list
from agregatorik.stores import LIVE_STORE_IDS, StoreError
from .models import Purchase, PurchaseLine
from .services.ownership import owner
from .services.purchase_quantities import refresh_single_quantity, update_common_quantity, update_test_quantity


_STALE = "Список или предложение изменились. Обновите сравнение и повторите правку."


@require_POST
def comparison_quantity(request, purchase_id, line_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    line = get_object_or_404(PurchaseLine, pk=line_id, purchase=purchase)
    if request.POST.get("revision") != str(purchase.revision):
        return HttpResponse(_STALE, status=409)
    lines = list(purchase.lines.all())
    if [row.text for row in lines] != split_list(purchase.text):
        return HttpResponse(_STALE, status=409)
    position = next(i for i, row in enumerate(lines) if row.pk == line.pk)
    store = request.POST.get("store", "")
    raw_quantity = request.POST.get("quantity", "")
    try:
        product_id = int(request.POST["product_id"]) if request.POST.get("product_id") else None
        expected_product_id = int(request.POST["expected_product_id"]) if request.POST.get("expected_product_id") else None
    except ValueError:
        return HttpResponse(status=400)
    step = request.POST.get("step", "")
    if step not in ("", "-1", "1", "remove", "restore") or (store == "all" and step in ("remove", "restore")):
        return HttpResponse(status=400)
    live = request.POST.get("live") == "1"
    destination = reverse("purchase_comparison", args=[purchase.pk])
    try:
        if store == "all":
            stored = update_common_quantity(purchase, line, lines, position, raw_quantity, step, live=live)
        elif store in LIVE_STORE_IDS and live:
            stored = refresh_single_quantity(
                purchase, line, position, store, request.POST.get("request_id", ""), raw_quantity, step,
                product_id=product_id, expected_product_id=expected_product_id,
            )
        elif store in LIVE_STORE_IDS and not live:
            stored = update_test_quantity(purchase, line, store, raw_quantity, step)
            if stored is None:
                return HttpResponse(status=400)
        else:
            return HttpResponse(status=400)
    except (ValueError, StoreError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "Не удалось проверить количество. Повторите попытку."
        request.session["quantity_feedback"] = {"purchase": purchase.pk, "line": str(line.pk), "store": store,
                                                "message": message, "product_id": product_id}
    else:
        if not stored:
            return HttpResponse(_STALE, status=409)
    return redirect(f"{destination}{'?live=1' if live else ''}#product-{line.pk}")
