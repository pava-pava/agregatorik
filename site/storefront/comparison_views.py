import hashlib
import uuid
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.db.models import F
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from agregatorik.model import Basket, parse, rub, split_list
from agregatorik.stores import LENTA, VV

from .catalog import catalog_offer
from .comparison_presentation import render_demo
from .demo_comparison import test_substitute_options
from .demo import for_list, test_substitute
from .models import Purchase, PurchaseLine, PurchaseOfferChoice
from .services.ownership import owner
from .services.purchases import current_purchase
from .services.quantities import DEMO_BASE, common_quantity_basis, common_quantity_count, effective_needs, removal_key
from .services.store_searches import fresh_live_snapshot, read_store_search_status


@require_GET
@never_cache
def purchase_comparison(request, purchase_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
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
        needs = parse(purchase.text)
    except ValueError:
        request.session["demo_error"] = "Проверьте сохранённый список: в нём есть ошибка."
        return redirect("home")

    lines = list(purchase.lines.all())
    expected_text = split_list(purchase.text)
    line_ids = [str(line.pk) for line in lines] if [line.text for line in lines] == expected_text and len(lines) == len(needs) else []
    if request.GET.get("live") == "1":
        live_stores = {}
        baskets = []
        current_owner = owner(request)
        for store, label in (("lenta", LENTA), ("vv", VV)):
            snapshot = fresh_live_snapshot(current_owner, purchase, store)
            status = read_store_search_status(owner_id=current_owner, purchase_id=purchase.pk, store=store)
            state = "ready" if snapshot else status.status if status else "idle"
            if not snapshot and state == "ready":
                state = "expired"
            live_stores[store] = {"snapshot": snapshot, "status": state}
            if snapshot:
                baskets.append(replace(snapshot.basket, store=label))
            else:
                baskets.append(Basket(label, needs, [[] for _ in needs]))
        return render_demo(request, needs, *baskets, purchase=purchase, line_ids=line_ids,
                           edit_available=bool(line_ids), offer_revision=purchase.revision, live_stores=live_stores)
    edit_line = request.GET.get("edit_line", "")
    feedback = request.session.pop("line_feedback", {})
    if edit_line:
        try:
            edit_line = str(uuid.UUID(edit_line))
        except (ValueError, AttributeError):
            from django.http import Http404
            raise Http404
        line = get_object_or_404(PurchaseLine, pk=edit_line, purchase=purchase)
        if edit_line not in line_ids:
            edit_line = ""
            feedback = {"error": "Строка не совпала с текущим списком. Обновите список перед правкой."}
        elif feedback.get("id") != edit_line:
            feedback = {}
    updated_line = ""
    updated_kind = ""
    pending_update = request.session.pop("comparison_updated", None) if request.GET.get("updated") == "1" else None
    if (type(pending_update) is dict and pending_update.get("purchase") == purchase.pk
            and isinstance(pending_update.get("line"), str)
            and pending_update["line"] in line_ids):
        updated_line = pending_update["line"]
        updated_kind = pending_update.get("kind", "edit")
    _, lenta, vv = for_list(needs)
    lines_by_position = {line.position: line for line in lines}
    choices_by_position = {}
    for pos, line in lines_by_position.items():
        for choice in line.offer_choices.filter(revision=purchase.revision, store__in=("lenta", "vv")):
            choices_by_position[(pos, choice.store)] = choice.offer_key
    alternative_rows = {}
    active_store = request.GET.get("store", "")
    active_line = request.GET.get("substitute", "")
    if active_store not in ("vv", "lenta") or active_line not in line_ids:
        active_store = active_line = ""
    from agregatorik.model import Offer
    baskets = {"vv": vv, "lenta": lenta}
    for pos, line in lines_by_position.items():
        for store in ("lenta", "vv"):
            key = choices_by_position.get((pos, store))
            if not key:
                if (pos == len(needs) - 1 and store == "vv" and needs[pos].query.casefold() == "хлеб"
                        and needs[pos].amount == 1 and needs[pos].unit == "уп"):
                    alternative_rows[(pos, store)] = {"key": "test-bread", "name": "Вымышленное тестовое предложение «Хлеб»", "price": rub(26000), "packaging": "1 уп"}
                continue
            offer = catalog_offer(store, key, line.text, quantity_changed=True)
            if offer is None:
                quantities = line.quantities
                original = quantities.get(DEMO_BASE)
                base_need = (replace(needs[pos], amount=original[0], unit=original[1])
                             if original and original[1] == needs[pos].unit else needs[pos])
                option = test_substitute(base_need, key, pos, store)
                if option:
                    count = common_quantity_count(needs[pos], common_quantity_basis(needs[pos], quantities))
                    original_count = common_quantity_count(base_need, common_quantity_basis(base_need, quantities))
                    count = max(1, (count + original_count - 1) // original_count)
                    offer = Offer(91000 + pos, option["name"], count,
                                  option["cost"] * count, base_need.amount * count, base_need.unit, None)
            if offer is not None:
                basket = baskets[store]
                offers = [basket.at(i) for i in range(len(needs))]
                offers[pos] = offer
                baskets[store] = Basket(basket.store, needs, [[offer] if offer is not None else [] for offer in offers], errors=basket.errors)
    for store, basket in baskets.items():
        requested = effective_needs(purchase.text, lines, store)
        for i, target in enumerate(requested):
            if i < len(lines) and lines[i].quantities.get(removal_key(store)):
                basket.picks[i] = None
            selected = basket.at(i)
            if selected is None:
                continue
            quantities = lines[i].quantities if i < len(lines) else {}
            basis = quantities.get(DEMO_BASE)
            if selected.pid < 80000:
                need = needs[i]
                original = replace(need, amount=basis[0]) if basis and basis[1] == need.unit else need
                pack_basis = common_quantity_basis(need, quantities, [basket.at(i)])
                original_basis = common_quantity_basis(original, quantities, [basket.at(i)])
                count = common_quantity_count(need, pack_basis)
                original_count = common_quantity_count(original, original_basis)
                selected = replace(
                    selected, count=count,
                    cost=None if selected.cost is None else int(
                        (Decimal(selected.cost) * count / original_count).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    ),
                )
            if target != needs[i]:
                is_test_substitute = selected.pid >= 91000
                factor = common_quantity_count(target, common_quantity_basis(target, quantities)) if is_test_substitute else target.amount
                original_count = selected.count
                selected = replace(
                    selected, count=factor,
                    amount=int(selected.amount * factor / original_count),
                    cost=None if selected.cost is None else int(
                        (Decimal(selected.cost) * factor / original_count).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    ),
                )
            basket.choices[i] = [selected]
        basket.needs = requested
    lenta, vv = baskets["lenta"], baskets["vv"]
    for pos, line in lines_by_position.items():
        for store in ("lenta", "vv"):
            key = choices_by_position.get((pos, store))
            if key and key != "test-bread" and not key.startswith("catalog-"):
                option = test_substitute(needs[pos], key, pos, store)
                alternative_rows[(pos, store)] = {"key": key, "selected": True, **option}
    return render_demo(request, needs, lenta, vv, purchase=purchase,
                       line_ids=line_ids, edit_line=edit_line, line_feedback=feedback,
                       snapshot=hashlib.sha256(purchase.text.encode()).hexdigest(),
                       edit_available=bool(line_ids), updated_line=updated_line,
                       alternative_rows=alternative_rows, offer_revision=purchase.revision,
                       substitute_line=active_line, substitute_store=active_store,
                       choice_options={str(lines_by_position[pos].pk): {store: choices_by_position.get((pos, store), "") for store in ("lenta", "vv")} for pos in lines_by_position},
                       updated_kind=updated_kind,
                       issues_only=request.GET.get("issues_only") == "1",
                       restore_focus=request.GET.get("return_focus") == "1")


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
