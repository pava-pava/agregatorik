import uuid
from dataclasses import asdict, replace

from django.db import transaction
from django.db.models import F
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from agregatorik.model import parse, split_list
from agregatorik.stores import LIVE_STORE_IDS, StoreError
from .models import Purchase, PurchaseLine, PurchaseOfferChoice, PurchaseStoreSearch
from .services.live_search import search_live_comparison
from .services.quantities import COMMON_BASE, DEMO_BASE, common_quantity_basis, common_quantity_count, extra_key, extra_need, pin_target_key, parse_quantity, quantity_increment, removal_key, replacement_need, step_quantity, undo_target_key
from .services.store_searches import _decode_basket, _encode_basket
from .services.ownership import owner
from .services.store_searches import fresh_live_snapshot


_STALE = "Список или предложение изменились. Обновите сравнение и повторите правку."
_STORES = PurchaseOfferChoice.LIVE_STORES


def _update_common(purchase, lines, position, count, basis, *, live=False):
    line = lines[position]
    needs = parse(purchase.text)
    amount, unit = parse_quantity(str(count * basis), needs[position].unit)
    preserved = {key: value for key, value in line.quantities.items() if key.startswith(("removed:", "extra:", "original:", "pin-target:", "undo-target:"))}
    if needs[position].amount == amount and not set(line.quantities) - {DEMO_BASE, COMMON_BASE, *preserved}:
        return True
    tokens = split_list(purchase.text)
    tokens[position] = f"{needs[position].query} {amount} {unit}"
    text = "\n".join(tokens)
    if len(text) > 4000:
        raise ValueError("Список достиг предельной длины 4000 символов.")
    if parse(text)[position] != replace(needs[position], amount=amount, unit=unit):
        raise ValueError("Не удалось изменить количество в этой строке.")

    updated_slots = []
    target = replace(needs[position], amount=amount, unit=unit)
    store_quantities = {}
    for store in _STORES:
        # Zero records a manual choice for a previously missing item.
        if line.quantities.get(f"original:{store}") is None:
            continue
        store_quantities[undo_target_key(store)] = [target.amount, target.unit]
        pin_target = line.quantities.get(pin_target_key(store))
        if pin_target and pin_target[1] == "уп":
            store_target = [count, "уп"] if target.unit in ("г", "мл", "шт") else [target.amount, target.unit]
            store_quantities[pin_target_key(store)] = store_target
            store_quantities[_STORES[store]] = store_target
    if live:
        for store in LIVE_STORE_IDS:
            snapshot = fresh_live_snapshot(purchase.owner, purchase, store)
            if snapshot is None:
                continue
            basket = snapshot.basket
            saved = snapshot.payload
            chosen = basket.at(position)
            original_id = basket.originals.get(position, line.quantities.get(f"original:{store}"))
            store_target = target
            if chosen and not chosen.weighted and chosen.unit != target.unit and target.unit != "уп":
                store_target = replace(target, amount=count, unit="уп")
                store_quantities[_STORES[store]] = [count, "уп"]
                if line.quantities.get(pin_target_key(store)):
                    store_quantities[pin_target_key(store)] = [count, "уп"]
            custom = {"pinned": {0: chosen.pid}} if chosen else {}
            if original_id is not None and store_target != target:
                custom["alternative_needs"] = [target]
            if position in basket.errors and basket.choices[position]:
                basket.needs[position] = store_target
            elif basket.picks.get(position, 0) is not None and position not in basket.errors:
                fresh = search_live_comparison(tokens[position], store, purchase.address, needs=[store_target], **custom)
                if fresh.errors or (chosen and (not fresh.at(0) or fresh.at(0).pid != chosen.pid)):
                    raise ValueError("Магазин не подтвердил это количество выбранного товара. Повторите попытку.")
                basket.choices[position] = fresh.choices[0]
                basket.picks.pop(position, None)
                basket.errors.pop(position, None)
            basket.needs[position] = store_target
            if original_id is not None:
                basket.originals[position] = original_id
                store_quantities[undo_target_key(store)] = [target.amount, target.unit]
            updated_slots.append((store, snapshot.ticket.request_id, saved, _encode_basket(basket, parse(text))))

    with transaction.atomic():
        if not Purchase.objects.filter(pk=purchase.pk, owner=purchase.owner, revision=purchase.revision).update(
            revision=F("revision") + 1, text=text, updated=timezone.now(),
        ):
            return False
        # Capture the selected articles from the old baskets before the new revision is searched.
        revision = purchase.revision + 1
        PurchaseOfferChoice.objects.filter(line__purchase=purchase, revision=purchase.revision).update(revision=revision)
        slots = PurchaseStoreSearch.objects.filter(
            purchase=purchase, last_success_revision=purchase.revision, last_success_payload__isnull=False,
        )
        for slot in slots:
            basket = _decode_basket(slot.store, needs, slot.last_success_payload)
            if basket is None:
                continue
            for index, row in enumerate(lines):
                selected = basket.at(index)
                if selected is None and basket.originals.get(index):
                    selected = next((item for item in basket.choices[index]
                                     if item.pid == basket.originals[index]), None)
                if selected:
                    PurchaseOfferChoice.objects.update_or_create(
                        line=row, store=_STORES[slot.store],
                        defaults={"revision": revision, "offer_key": f"live-{selected.pid}"},
                    )
        for store, request_id, saved, payload in updated_slots:
            ticket = uuid.uuid4()
            if PurchaseStoreSearch.objects.filter(
                purchase=purchase, store=store, revision=purchase.revision,
                request_id=request_id, last_success_request_id=request_id,
                status="ready", last_success_payload=saved,
            ).update(revision=revision, last_success_revision=revision, request_id=ticket,
                     last_success_request_id=ticket, last_success_payload=payload, handoff=None) != 1:
                transaction.set_rollback(True)
                return False
        original = line.quantities.get(DEMO_BASE, [needs[position].amount, unit])
        current = PurchaseLine.objects.get(pk=line.pk)
        preserved = {key: value for key, value in current.quantities.items() if key.startswith(("removed:", "extra:", "original:", "pin-target:", "undo-target:"))}
        PurchaseLine.objects.filter(pk=line.pk).update(text=tokens[position], quantities={**preserved, **store_quantities, DEMO_BASE: original, COMMON_BASE: [basis, unit]})
    return True


def _search_selected(line, store, pid, target, address, chosen=None):
    alternative = replacement_need(target, line.quantities, store)
    if chosen and alternative != target and chosen.unit == alternative.unit:
        # A store-specific edit changes the original volume only for matching units.
        alternative = target if chosen.weighted else replace(
            alternative, amount=target.amount * chosen.amount // chosen.count,
        )
    custom = {"alternative_needs": [alternative]} if alternative != target else {}
    return search_live_comparison(line.text, store, address, pinned={0: pid}, needs=[target], **custom)


def _refresh_single_quantity(purchase, line, position, store, request_id, raw_quantity, step, product_id=None, expected_product_id=None):
    snapshot = fresh_live_snapshot(purchase.owner, purchase, store)
    if not snapshot or str(snapshot.ticket.request_id) != request_id:
        return False
    is_extra = product_id is not None
    if is_extra:
        chosen = next((item for item in snapshot.basket.extras.get(position, []) if item.pid == product_id), None)
        if chosen is None or step == "restore":
            return False
    else:
        chosen = snapshot.basket.at(position)
    removal = step in ("remove", "restore")
    if step == "restore":
        if snapshot.basket.picks.get(position, 0) is not None:
            return False
    elif chosen is None or (not is_extra and chosen.pid != expected_product_id):
        return False
    if step == "remove" and not is_extra and (chosen.weighted or chosen.count != 1):
        return False
    if removal:
        amount = unit = None
    elif step:
        amount, unit = step_quantity(chosen.amount if chosen.weighted else chosen.count,
                                     "г" if chosen.weighted else "уп", step, quantity_increment(chosen, store))
    else:
        amount, unit = parse_quantity(raw_quantity, "кг" if chosen.weighted else "уп")
    slots = PurchaseStoreSearch.objects.filter(
        purchase=purchase, purchase__owner=purchase.owner, purchase__revision=purchase.revision,
        revision=purchase.revision, store=store, request_id=snapshot.ticket.request_id,
        last_success_request_id=snapshot.ticket.request_id, status="ready",
    )
    saved = slots.values_list("last_success_payload", flat=True).first()
    if saved is None:
        return False
    base_needs = parse(purchase.text)
    basket = _decode_basket(store, base_needs, saved)
    if basket is None or basket.needs != snapshot.basket.needs:
        return False
    if (is_extra and chosen not in basket.extras.get(position, [])) or (not is_extra and basket.at(position) != chosen):
        return False
    promoted = None
    if is_extra:
        extras = basket.extras[position]
        index = extras.index(chosen)
        if step == "remove":
            extras.pop(index)
        else:
            target = replace(basket.needs[position], amount=amount, unit=unit)
            fresh = search_live_comparison(line.text, store, purchase.address, pinned={0: chosen.pid}, needs=[target])
            selected = fresh.at(0)
            if not selected or selected.pid != chosen.pid:
                raise ValueError("Магазин не подтвердил это количество выбранного товара. Попробуйте уменьшить количество.")
            extras[index] = selected
        if not extras:
            basket.extras.pop(position)
    elif step == "remove":
        extras = basket.extras.get(position, [])
        if extras:
            promoted = extras.pop(0)
            if not extras:
                basket.extras.pop(position)
            basket.choices[position] = [promoted, *(item for item in basket.choices[position] if item.pid not in (chosen.pid, promoted.pid))]
            basket.picks.pop(position, None)
            basket.needs[position] = extra_need(basket.needs[position], promoted)
        else:
            basket.choices[position] = [chosen, *(item for item in basket.choices[position] if item.pid != chosen.pid)]
            basket.picks[position] = None
    elif step == "restore":
        previous = basket.choices[position][0] if basket.choices[position] else None
        pinned = PurchaseOfferChoice.objects.filter(
            line=line, store=_STORES[store], revision=purchase.revision,
        ).values_list("offer_key", flat=True).first()
        pid = int(pinned.removeprefix("live-")) if pinned else previous.pid if previous else None
        if pid is None:
            raise ValueError("Не удалось определить удалённый товар. Обновите сравнение.")
        target = basket.needs[position]
        saved_quantity = line.quantities.get(_STORES[store])
        if saved_quantity:
            target = replace(target, amount=saved_quantity[0], unit=saved_quantity[1])
        if previous and previous.pid == pid and not previous.weighted and previous.unit != target.unit and target.unit != "уп":
            basis = common_quantity_basis(target, line.quantities)
            target = replace(target, amount=common_quantity_count(target, basis), unit="уп")
        fresh = _search_selected(line, store, pid, target, purchase.address)
        chosen = fresh.at(0)
        if fresh.errors or not chosen or chosen.pid != pid:
            raise ValueError("Магазин не подтвердил удалённый товар в текущем количестве. Повторите проверку.")
        basket.needs[position] = target
        basket.choices[position] = fresh.choices[0]
        basket.picks.pop(position, None)
        basket.errors.pop(position, None)
    else:
        target = replace(basket.needs[position], amount=amount, unit=unit)
        fresh = _search_selected(line, store, chosen.pid, target, purchase.address, chosen)
        selected = fresh.at(0)
        if not selected or selected.pid != chosen.pid:
            raise ValueError("Магазин не подтвердил это количество выбранного товара. Попробуйте уменьшить количество.")
        basket.needs[position] = target
        basket.choices[position] = fresh.choices[0]
        basket.picks.pop(position, None)
        basket.errors.pop(position, None)
    payload = _encode_basket(basket, base_needs)
    ticket = uuid.uuid4()
    with transaction.atomic():
        if not slots.filter(last_success_payload=saved).update(
            request_id=ticket, last_success_request_id=ticket, last_success_payload=payload, handoff=None,
        ):
            return False
        current = PurchaseLine.objects.get(pk=line.pk)
        flag = removal_key(_STORES[store])
        if is_extra or promoted:
            items = basket.extras.get(position, [])
            if items:
                current.quantities[extra_key(store)] = [asdict(item) for item in items]
            else:
                current.quantities.pop(extra_key(store), None)
        if promoted:
            target = basket.needs[position]
            current.quantities[_STORES[store]] = [target.amount, target.unit]
            current.quantities.pop(flag, None)
        elif is_extra:
            pass
        elif step == "remove":
            current.quantities[flag] = True
        elif step == "restore":
            current.quantities.pop(flag, None)
            target = basket.needs[position]
            if target == base_needs[position]:
                current.quantities.pop(_STORES[store], None)
            else:
                current.quantities[_STORES[store]] = [target.amount, target.unit]
        else:
            current.quantities[_STORES[store]] = [amount, unit]
        if not is_extra and step not in ("remove", "restore"):
            if line.quantities.get(pin_target_key(store)):
                current.quantities[pin_target_key(store)] = [amount, unit]
            if line.quantities.get(f"original:{store}") is not None:
                original_need = base_needs[position]
                selected = basket.at(position)
                if selected and selected.unit == original_need.unit:
                    current.quantities[undo_target_key(store)] = [selected.amount, selected.unit]
                else:
                    current.quantities.setdefault(undo_target_key(store), [original_need.amount, original_need.unit])
        current.save(update_fields=["quantities"])
        if chosen and not is_extra:
            PurchaseOfferChoice.objects.update_or_create(
                line=current, store=_STORES[store],
                defaults={"offer_key": f"live-{(promoted or chosen).pid}", "revision": purchase.revision},
            )
    return True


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
            need = parse(line.text)[0]
            offers = []
            if live and need.unit == "шт":
                for store_key in LIVE_STORE_IDS:
                    snapshot = fresh_live_snapshot(purchase.owner, purchase, store_key)
                    if snapshot:
                        offers.append(snapshot.basket.at(position))
            basis = common_quantity_basis(need, line.quantities, offers)
            count, _ = (step_quantity(common_quantity_count(need, basis), "шт", step) if step else
                        parse_quantity(raw_quantity, "шт"))
            stored = _update_common(purchase, lines, position, count, basis, live=live)
        elif store in LIVE_STORE_IDS and live:
            stored = _refresh_single_quantity(
                purchase, line, position, store, request.POST.get("request_id", ""), raw_quantity, step,
                product_id=product_id, expected_product_id=expected_product_id,
            )
        elif store in LIVE_STORE_IDS and not live:
            changes = dict(line.quantities)
            if step == "restore":
                changes.pop(removal_key(store), None)
            else:
                amount, unit = parse_quantity(raw_quantity, "уп")
                if step == "remove":
                    if amount != 1:
                        return HttpResponse(status=400)
                    changes[removal_key(store)] = True
                else:
                    if step:
                        amount, unit = step_quantity(amount, unit, step)
                    changes[store] = [amount, unit]
            stored = PurchaseLine.objects.filter(
                pk=line.pk, purchase__owner=purchase.owner, purchase__revision=purchase.revision,
                quantities=line.quantities,
            ).update(quantities=changes)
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
