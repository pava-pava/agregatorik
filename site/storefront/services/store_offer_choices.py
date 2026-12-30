from dataclasses import asdict, replace
import uuid
from agregatorik.model import parse, split_list
from agregatorik.stores import StoreError
from django.db import transaction
from storefront.models import PurchaseOfferChoice
from .basket_snapshot import decode_basket, encode_basket
from .live_search import PIN_UNVERIFIED, search_live_comparison
from .quantities import extra_key, extra_need, offer_matches_need, pin_target_key, replacement_need, undo_target_key
from .store_searches import ready_store_slots, replace_saved_snapshot


def _add_extra_offer(slots, slot, basket, line, position, store, revision, candidate):
    chosen = basket.at(position)
    if not chosen or not candidate or any(item.pid == candidate.pid for item in basket.all_at(position)):
        return False
    basket.extras.setdefault(position, []).append(candidate)
    payload = slot.last_success_payload
    update = encode_basket(basket, parse(slot.purchase.text))
    with transaction.atomic():
        ticket = uuid.uuid4()
        if replace_saved_snapshot(slots, payload, update, ticket) != 1:
            return False
        line.refresh_from_db()
        line.quantities[extra_key(store)] = [asdict(item) for item in basket.extras[position]]
        line.save(update_fields=["quantities"])
        PurchaseOfferChoice.objects.update_or_create(
            line=line, store=PurchaseOfferChoice.LIVE_STORES[store],
            defaults={"revision": revision, "offer_key": f"live-{chosen.pid}"},
        )
    return True


def _undo_choice_without_original(slots, slot, basket, line, position, store, revision):
    original_key = f"original:{store}"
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
        update = encode_basket(basket, parse(slot.purchase.text))
        if replace_saved_snapshot(slots, payload, update, ticket) != 1:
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


def _restored_quantity_target(base, target, selected, source_offer, quantities, store):
    # Restore the requested quantity without treating store-specific packs as
    # units of the original request (e.g. 3 × 500 ml is 1.5 l, not 3 l).
    saved_target = quantities.get(undo_target_key(store))
    saved_quantity = quantities.get(PurchaseOfferChoice.LIVE_STORES[store])
    if saved_target:
        target = replace(base, amount=saved_target[0], unit=saved_target[1])
    elif saved_quantity:
        if saved_quantity[1] == "уп" and base.unit != "уп":
            pin_target = quantities.get(pin_target_key(store))
            if selected and selected.unit == base.unit:
                target = replace(base, amount=selected.amount, unit=selected.unit)
            elif not pin_target and source_offer.unit == base.unit and source_offer.count:
                target = replace(base, amount=saved_quantity[0] * source_offer.amount // source_offer.count)
            else:
                target = base
        else:
            target = replace(target, amount=saved_quantity[0], unit=saved_quantity[1])
    elif quantities.get(pin_target_key(store)):
        target = base
    return target


def _update_selected_quantity_metadata(line, store, need, chosen, target, original_id, initial_id, *, restoring, recovering):
    original_key = f"original:{store}"
    quantity_key = PurchaseOfferChoice.LIVE_STORES[store]
    if restoring:
        line.quantities.pop(original_key, None)
        line.quantities[quantity_key] = [target.amount, target.unit]
        line.quantities.pop(undo_target_key(store), None)
        line.quantities.pop(pin_target_key(store), None)
        return quantity_key
    if original_id is None and not recovering:
        line.quantities[original_key] = initial_id
        line.quantities[undo_target_key(store)] = [need.amount, need.unit]
    # Retain the canonical request separately from its package-count target.
    if chosen.unit != need.unit and (need.unit != "уп" or chosen.weighted):
        line.quantities[pin_target_key(store)] = [target.amount, target.unit]
        line.quantities[quantity_key] = [target.amount, target.unit]
    else:
        line.quantities.pop(pin_target_key(store), None)
        if original_id is not None:
            line.quantities[quantity_key] = [need.amount, need.unit]
    return quantity_key


def _offer_at_restored_quantity(line, store, address, product_id, target, cached):
    if offer_matches_need(target, cached):
        return cached
    try:
        restored = search_live_comparison(line.text, store, address, pinned={0: product_id}, needs=[target])
    except (StoreError, ValueError):
        return None
    offer = restored.at(0)
    if restored.errors or not offer or offer.pid != product_id:
        return None
    return offer


def _replace_main_offer(slots, slot, basket, line, position, store, revision, product_id, searched, recovering):
    options = basket.choices[position]
    if product_id is not None and any(item.pid == product_id for item in basket.extras.get(position, [])):
        return False
    original_key = f"original:{store}"
    original_id = line.quantities.get(original_key)
    need = basket.needs[position]
    if original_id is not None:
        need = replacement_need(parse(slot.purchase.text)[position], line.quantities, store)
    if product_id is None and original_id == 0:
        return _undo_choice_without_original(slots, slot, basket, line, position, store, revision)
    if product_id is None:
        if original_id is None and not recovering and basket.picks.get(position):
            original_id = options[0].pid
        if original_id is None:
            return False
        product_id = original_id
        undo = True
    else:
        undo = False
    restoring = undo or (original_id not in (None, 0) and product_id == original_id)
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
    if restoring:
        target = _restored_quantity_target(
            parse(slot.purchase.text)[position], basket.needs[position], basket.at(position),
            options[choice], line.quantities, store,
        )
        restored = _offer_at_restored_quantity(line, store, slot.purchase.address, product_id, target, options[choice])
        if not restored:
            return False
        options[choice] = restored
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
    if restoring:
        basket.originals.pop(position, None)
    elif original_id is None and not recovering:
        basket.originals[position] = initial_id
    base_needs = parse(slot.purchase.text)
    if restoring:
        basket.needs[position] = target
    elif chosen.unit != need.unit and (need.unit != "уп" or chosen.weighted):
        target = extra_need(need, chosen)
        basket.needs[position] = target
    else:
        target = need
        basket.needs[position] = need
    update = encode_basket(basket, base_needs)
    with transaction.atomic():
        ticket = uuid.uuid4()
        if replace_saved_snapshot(slots, payload, update, ticket) != 1:
            return False
        line.refresh_from_db()
        quantity_key = _update_selected_quantity_metadata(
            line, store, need, chosen, target, original_id, initial_id,
            restoring=restoring, recovering=recovering,
        )
        line.save(update_fields=["quantities"])
        PurchaseOfferChoice.objects.update_or_create(
            line=line, store=quantity_key,
            defaults={"revision": revision, "offer_key": f"live-{chosen.pid}"},
        )
    return True


def choose_store_offer(*, owner_id, purchase_id, revision, store, request_id, line_id, product_id, searched=None, add=False):
    slots = ready_store_slots(
        owner_id=owner_id, purchase_id=purchase_id, revision=revision, store=store,
    ).filter(request_id=request_id)
    slot = slots.select_related("purchase").first()
    if slot is None:
        return False
    lines = list(slot.purchase.lines.all())
    line_ids = [line.pk for line in lines]
    if line_id not in line_ids or [line.text for line in lines] != split_list(slot.purchase.text):
        return False
    position = line_ids.index(line_id)
    basket = decode_basket(store, parse(slot.purchase.text), slot.last_success_payload)
    if basket is None or position >= len(basket.choices):
        return False
    recovering = basket.errors.get(position) == PIN_UNVERIFIED
    if basket.picks.get(position, 0) is None or (position in basket.errors and not recovering):
        return False
    options = basket.choices[position]
    if add:
        candidate = searched or next((offer for offer in options if offer.pid == product_id), None)
        return _add_extra_offer(slots, slot, basket, lines[position], position, store, revision, candidate)
    return _replace_main_offer(
        slots, slot, basket, lines[position], position, store, revision, product_id, searched, recovering,
    )
