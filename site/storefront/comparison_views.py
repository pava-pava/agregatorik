import hashlib
import uuid

from django.db import transaction
from django.db.models import F
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from agregatorik.model import parse, split_list

from .comparison_feedback import active_test_substitute, comparison_edit_state
from .comparison_presentation import render_demo
from .demo_comparison import test_substitute_options
from .models import Purchase, PurchaseLine, PurchaseOfferChoice
from .saved_comparison import saved_comparison_lines, saved_live_comparison, saved_test_comparison
from .services.ownership import owner
from .services.purchases import current_purchase


def _prepare_saved_comparison(request, purchase):
    requested_revision = request.GET.get("refresh_revision")
    if requested_revision is not None:
        try:
            requested_revision = int(requested_revision)
        except ValueError:
            return HttpResponse(status=400)
        if requested_revision != purchase.revision:
            return HttpResponse("Список изменился. Откройте актуальную покупку и сравните её снова.", status=409)
    request.session["site_purchase"] = purchase.pk
    if not purchase.address.strip():
        request.session["demo_error"] = "Сначала сохраните адрес."
        return redirect("home")
    try:
        return parse(purchase.text)
    except ValueError:
        request.session["demo_error"] = "Проверьте сохранённый список: в нём есть ошибка."
        return redirect("home")


def _saved_comparison_render_inputs(request, purchase, needs):
    lines, line_ids = saved_comparison_lines(purchase, needs)
    context = {
        "purchase": purchase,
        "line_ids": line_ids,
        "edit_available": bool(line_ids),
        "offer_revision": purchase.revision,
    }
    if request.GET.get("live") == "1":
        baskets, live_stores = saved_live_comparison(purchase, needs, owner(request))
        return baskets, {**context, "live_stores": live_stores}

    editing = comparison_edit_state(request, purchase, line_ids)
    active_store, active_line = active_test_substitute(request.GET, line_ids)
    lenta, vv, alternative_rows, choice_options = saved_test_comparison(purchase, needs, lines)
    return (lenta, vv), {
        **context,
        **editing,
        "snapshot": hashlib.sha256(purchase.text.encode()).hexdigest(),
        "alternative_rows": alternative_rows,
        "substitute_line": active_line,
        "substitute_store": active_store,
        "choice_options": choice_options,
        "issues_only": request.GET.get("issues_only") == "1",
        "restore_focus": request.GET.get("return_focus") == "1",
    }


@require_GET
@never_cache
def purchase_comparison(request, purchase_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    needs = _prepare_saved_comparison(request, purchase)
    if isinstance(needs, HttpResponse):
        return needs
    baskets, context = _saved_comparison_render_inputs(request, purchase, needs)
    return render_demo(request, needs, *baskets, **context)


@require_POST
def refresh_comparison(request, purchase_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    try:
        revision = int(request.POST.get("revision", ""))
    except (TypeError, ValueError):
        return HttpResponse("Обновите сравнение из актуальной страницы.", status=400)
    if revision != purchase.revision:
        return HttpResponse("Список или адрес изменился. Сравнение обновлено не было.", status=409)
    if not purchase.address.strip():
        return HttpResponse("Сначала сохраните адрес.", status=409)
    try:
        parse(purchase.text)
    except ValueError:
        return HttpResponse("Список изменился или содержит ошибку. Исправьте его перед сравнением.", status=409)
    issues_only = "1" if request.POST.get("issues_only") == "1" else "0"
    destination = reverse("purchase_comparison", kwargs={"purchase_id": purchase.pk})
    return redirect(f"{destination}?refresh_revision={revision}&issues_only={issues_only}&return_focus=1")


@require_POST
def choose_test_offer(request, purchase_id):
    current_owner = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=current_owner)
    try:
        revision = int(request.POST.get("revision", ""))
        line_id = uuid.UUID(request.POST.get("line_id", ""))
    except (TypeError, ValueError):
        return HttpResponse(status=400)
    if revision != purchase.revision:
        return HttpResponse("Список или адрес изменился; обновите сравнение.", status=409)
    line = get_object_or_404(PurchaseLine, pk=line_id, purchase=purchase)
    lines = list(purchase.lines.all())
    store = request.POST.get("store", "")
    offer_key = request.POST.get("offer_key", "")
    undo = request.POST.get("action") == "undo"
    if store not in ("vv", "lenta") or line not in lines:
        return HttpResponse(status=400)
    try:
        needs = parse(purchase.text)
    except ValueError:
        return HttpResponse(status=400)
    if len(needs) != len(lines) or line.text != split_list(purchase.text)[line.position]:
        return HttpResponse(status=400)
    eligible = {option["key"] for option in test_substitute_options(
        needs[line.position], line.position, store, line.position == len(lines) - 1
    )}
    if not undo and offer_key not in eligible:
        return HttpResponse(status=400)
    # Claim the revision with a compare-and-swap before writing the choice.
    # This serializes simultaneous choices and races with list/address edits.
    claimed_revision = revision + 1
    with transaction.atomic():
        claimed = Purchase.objects.filter(pk=purchase.pk, owner=current_owner,
                                          revision=revision).update(
            revision=F("revision") + 1, updated=timezone.now())
        if not claimed:
            return HttpResponse("Список или адрес изменился; обновите сравнение.", status=409)
        # Choices are a snapshot of the active comparison. Carry untouched rows
        # forward so a later selection doesn't erase earlier selections.
        PurchaseOfferChoice.objects.filter(line__purchase=purchase, revision=revision).exclude(
            line=line, store=store
        ).update(revision=claimed_revision)
        if undo:
            PurchaseOfferChoice.objects.filter(line=line, store=store).delete()
        else:
            PurchaseOfferChoice.objects.update_or_create(
                line=line, store=store,
                defaults={"offer_key": offer_key, "revision": claimed_revision})
    request.session["comparison_updated"] = {"purchase": purchase.pk, "line": str(line.pk), "kind": "undo" if undo else "offer"}
    return redirect(f"{reverse('purchase_comparison', kwargs={'purchase_id': purchase.pk})}?updated=1#product-{line.pk}")


@require_POST
def compare_test(request):
    current_owner = owner(request)
    posted_id = request.POST.get("purchase_id", "")
    if posted_id:
        if not posted_id.isdecimal():
            return HttpResponse(status=404)
        purchase = get_object_or_404(Purchase, pk=int(posted_id), owner=current_owner)
    else:
        purchase = current_purchase(request, current_owner)
    if purchase is None or not purchase.address.strip():
        request.session["demo_error"] = "Сначала сохраните список и адрес."
        return redirect("home")
    try:
        needs = parse(purchase.text)
    except ValueError:
        request.session["demo_error"] = "Проверьте сохранённый список: в нём есть ошибка."
        return redirect("home")
    return redirect("purchase_comparison", purchase_id=purchase.pk)
