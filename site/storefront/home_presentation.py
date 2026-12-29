import hashlib
import uuid

from agregatorik.model import rub, size, split_list
from agregatorik.stores import STORES

from .catalog import CATEGORIES, catalog_pack_line, store_catalogs
from .demo import x5_examples
from .models import Purchase, PurchaseOfferChoice
from .services.address_book import address_problem
from .services.purchases import catalog_live_pack, catalog_selections


def home_context(request, current_owner, purchase, sample_basket, *,
                 form_text, form_address, form_catalog_choices, address_book, primary_address):
    demo_error = request.session.pop("demo_error", "")
    line_feedback = request.session.pop("line_feedback", {})
    line_rows = []
    if purchase:
        for line in purchase.lines.all():
            feedback = line_feedback if line_feedback.get("id") == str(line.pk) else {}
            line_rows.append({"item": line, "value": feedback.get("value", line.text), "error": feedback.get("error", "")})
    previous = Purchase.objects.filter(owner=current_owner).exclude(text="")
    if purchase is not None:
        previous = previous.exclude(pk=purchase.pk)
    previous = [(item, len(split_list(item.text))) for item in previous[:20]]
    pending_conflicts = list(purchase.conflicts.all()) if purchase else []
    notice_id = ""
    requested_conflict = request.GET.get("conflict", "")
    if pending_conflicts and requested_conflict:
        try:
            requested_conflict = str(uuid.UUID(requested_conflict))
        except (ValueError, AttributeError):
            requested_conflict = ""
        if any(str(item.pk) == requested_conflict for item in pending_conflicts):
            notice_id = requested_conflict
    for draft in pending_conflicts:
        draft.is_notice = str(draft.pk) == notice_id
        draft.version_moved = draft.base_revision is None or draft.base_revision != purchase.revision
        draft.address_error = ("Укажите адрес доставки." if not draft.address.strip() else address_problem(draft.address))
    sample_needs, sample_lenta, sample_vv = sample_basket
    sample_baskets = {"lenta": sample_lenta, "vv": sample_vv, **x5_examples(sample_needs)}
    sample = {
        "text": "\n".join(f"{need.query.capitalize()} {size(need.amount, need.unit)}" for need in sample_needs),
        "count": len(sample_needs),
        "stores": [
            {"name": STORES[key].label, "sum": rub(basket.subtotal),
             "found": sum(basket.at(i) is not None for i in range(len(sample_needs))),
             "missing": ", ".join(need.query for i, need in enumerate(sample_needs) if basket.at(i) is None)}
            for key, basket in sample_baskets.items()
        ],
    }
    effective_address = form_address or primary_address
    saved_address = next((item for item in address_book if item.get("address", "").casefold() == effective_address.strip().casefold()), None)
    address_label = saved_address.get("label", "").strip() if saved_address else ""
    if saved_address and (not address_label or address_label.casefold() == "адрес"):
        address_label = effective_address
    address_label = address_label or "Адрес"
    entries = split_list(form_text)
    read_saved_choices = not form_catalog_choices and purchase is not None and form_text == purchase.text
    if read_saved_choices:
        live_stores = {value: key for key, value in PurchaseOfferChoice.LIVE_STORES.items()}
        saved = PurchaseOfferChoice.objects.filter(line__purchase=purchase, revision=purchase.revision).select_related("line")
        for choice in saved:
            key, store, line = choice.offer_key, choice.store, choice.line
            if not (key.startswith("catalog-") or store in live_stores and key.startswith("live-")):
                continue
            pack_hint = line.quantities.get("home_catalog_packs", {}).get(store)
            pack_line = pack_hint[1] if pack_hint and pack_hint[0] == key else ""
            form_catalog_choices.append(f"{line.position}:{live_stores.get(store, store)}:{key}:{pack_line}")
    form_catalog_choices = [
        {"value": f"{index}:{store}:{key}", "line": entries[index], "expected": expected,
         "saved_live": read_saved_choices and key.startswith("live-"),
         "pack": (catalog_live_pack(entries[index], pack_line) if key.startswith("live-")
                  else catalog_pack_line(store, key))}
        for index, store, key, pack_line, expected in catalog_selections(form_catalog_choices, entries)
    ]
    return {
        "sample": sample,
        "previous": previous,
        "demo_error": demo_error,
        "line_rows": line_rows,
        "snapshot": hashlib.sha256(purchase.text.encode()).hexdigest() if purchase else "",
        "line_general_error": line_feedback.get("general", ""),
        "form_address": effective_address,
        "form_catalog_choices": form_catalog_choices,
        "header_address_label": address_label,
        "pending_conflicts": pending_conflicts,
        "conflict_notice_id": notice_id,
        "store_catalogs": store_catalogs(),
        "catalog_categories": CATEGORIES,
    }
