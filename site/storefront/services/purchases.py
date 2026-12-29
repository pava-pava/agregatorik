import hashlib
import re
import secrets
from difflib import SequenceMatcher
from itertools import combinations

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from agregatorik.model import parse, split_list

from ..catalog import catalog_offer
from ..models import Purchase, PurchaseLine, PurchaseOfferChoice


def current_purchase(request, current_owner):
    purchases = Purchase.objects.filter(owner=current_owner)
    selected = request.session.get("site_purchase")
    if selected is not None:
        return purchases.filter(pk=selected).first()
    return purchases.first()


def sync_lines(purchase, *, retain_all_choices=False):
    """Match exact rows in order, then pair remaining edited rows in place."""
    old = list(purchase.lines.all())
    new = split_list(purchase.text)
    by_new = {}
    unchanged = set()
    live_quantity_edits = set()
    old_by_text, new_by_text = {}, {}
    for item in old:
        old_by_text.setdefault(item.text, []).append(item)
    for index, text in enumerate(new):
        new_by_text.setdefault(text, []).append(index)
    for text, old_matches in old_by_text.items():
        new_matches = new_by_text.get(text, [])
        count = min(len(old_matches), len(new_matches))
        if not count:
            continue
        old_options = [old_matches] if len(old_matches) <= len(new_matches) else combinations(old_matches, count)
        new_options = [new_matches] if len(new_matches) <= len(old_matches) else combinations(new_matches, count)
        best_cost, best_pairs = None, None
        for selected_old in old_options:
            for selected_new in new_options:
                pairs = list(zip(selected_old, selected_new))
                cost = sum(abs(item.position - index) for item, index in pairs)
                if best_cost is None or cost < best_cost:
                    best_cost, best_pairs = cost, pairs
        for item, index in best_pairs:
            by_new[index] = item
            unchanged.add(item.pk)

    remaining_old = [item for item in old if item.pk not in unchanged]
    remaining_new = [(index, text) for index, text in enumerate(new) if index not in by_new]
    matcher = SequenceMatcher(a=[item.text for item in remaining_old],
                              b=[text for _, text in remaining_new], autojunk=False)
    for tag, a, b, c, d in matcher.get_opcodes():
        if tag != "replace":
            continue
        for offset in range(min(b - a, d - c)):
            item = remaining_old[a + offset]
            new_index, text = remaining_new[c + offset]
            if item.text != text:
                # A quantity edit keeps the current article, but resets
                # store-specific quantity overrides from the previous request.
                home_packs = item.quantities.get("home_catalog_packs")
                item.quantities = {}
                if catalog_live_pack(text, item.text):
                    live_quantity_edits.add(item.pk)
                    if home_packs:
                        item.quantities["home_catalog_packs"] = home_packs
            by_new[new_index] = item

    retained = {item.pk for item in by_new.values()}
    result = []
    for position, text in enumerate(new):
        item = by_new.get(position) or PurchaseLine(purchase=purchase, text=text)
        item.text = text
        item.position = position
        item.save()
        retained.add(item.pk)
        result.append(item)
    purchase.lines.exclude(pk__in=retained).delete()
    choices = PurchaseOfferChoice.objects.filter(line_id__in=unchanged, revision=purchase.revision - 1)
    if not retain_all_choices:
        choices = choices.filter(Q(offer_key__startswith="catalog-") | Q(store__in=PurchaseOfferChoice.LIVE_STORES.values()))
    choices.update(revision=purchase.revision)
    if live_quantity_edits:
        PurchaseOfferChoice.objects.filter(
            line_id__in=live_quantity_edits, revision=purchase.revision - 1,
            store__in=PurchaseOfferChoice.LIVE_STORES.values(),
        ).update(revision=purchase.revision)
    return result


def catalog_selections(values, lines):
    for value in values[:30]:
        position, _, selection = value.partition(":")
        store, _, key = selection.partition(":")
        key, _, pack_line = key.partition(":")
        key, _, expected = key.partition("@")
        if not re.fullmatch(r"[0-9]{1,2}", position) or not store or not key:
            continue
        index = int(position)
        if index < len(lines):
            yield index, store, key, pack_line, expected


def catalog_live_pack(line, pack_line):
    if not pack_line or len(pack_line) > 160:
        return ""
    try:
        need, = parse(line)
        pack, = parse(pack_line)
    except ValueError:
        return ""
    if (need.query, need.unit) == (pack.query, pack.unit):
        return pack_line
    return ""


def save_catalog_choices(values, purchase, lines):
    for index, store, key, pack_line, expected in catalog_selections(values, lines):
        line = lines[index]
        if store in PurchaseOfferChoice.LIVE_STORES and re.fullmatch(r"live-[1-9][0-9]{0,17}", key):
            store = PurchaseOfferChoice.LIVE_STORES[store]
            current = PurchaseOfferChoice.objects.filter(
                line=line, store=store, revision=purchase.revision,
            ).values_list("offer_key", flat=True).first() or ""
            # A re-posted choice can keep its own article. Only an explicit
            # selection that saw the current article may replace it.
            if current != key and current != ("" if expected == "none" else expected):
                continue
            # The original package is a Home UI hint. Live comparison verifies the
            # selected article and obtains its real package from the retailer.
            if pack_line := catalog_live_pack(line.text, pack_line):
                hints = line.quantities.setdefault("home_catalog_packs", {})
                if hints.get(store) != [key, pack_line]:
                    hints[store] = [key, pack_line]
                    line.save(update_fields=["quantities"])
        elif catalog_offer(store, key, line.text, quantity_changed=True) is None:
            continue
        PurchaseOfferChoice.objects.update_or_create(
            line=line, store=store,
            defaults={"offer_key": key, "revision": purchase.revision},
        )


def sync_lines_and_save_catalog_choices(purchase, values, *, retain_all_choices=False):
    """Save choices against the rows synchronized within the caller's transaction."""
    lines = sync_lines(purchase, retain_all_choices=retain_all_choices)
    save_catalog_choices(values, purchase, lines)


def create_purchase(owner_id, *, address, text, catalog_choices=()):
    with transaction.atomic():
        purchase = Purchase.objects.create(owner=owner_id, address=address, text=text, revision=1)
        sync_lines_and_save_catalog_choices(purchase, catalog_choices)
    return purchase


def transfer_guest_purchase(snapshot, account_owner):
    with transaction.atomic():
        moved = Purchase.objects.filter(
            pk=snapshot["id"], owner=snapshot["owner"], revision=snapshot["revision"],
        ).update(owner=account_owner, text=snapshot["text"], address=snapshot["address"],
                 revision=F("revision") + 1, updated=timezone.now())
        purchase = Purchase.objects.filter(pk=snapshot["id"], owner=account_owner).first()
        if moved:
            sync_lines_and_save_catalog_choices(purchase, snapshot["choices"], retain_all_choices=True)
    return purchase


def update_purchase_at_revision(purchase, owner_id, revision, *, address, text, load_choices):
    """Update the list and choices together, reading choices only after claiming the revision."""
    with transaction.atomic():
        changed = Purchase.objects.filter(pk=purchase.pk, owner=owner_id, revision=revision).update(
            address=address, text=text, revision=F("revision") + 1, updated=timezone.now(),
        )
        if not changed:
            purchase.refresh_from_db()
            return False
        purchase.address, purchase.text = address, text
        purchase.revision = revision + 1
        sync_lines_and_save_catalog_choices(purchase, load_choices())
        return True


def update_purchase_line(purchase, line, owner_id, *, text, delete, snapshot, revision):
    """Update the list and its rows together. Return a message if the edit is rejected."""
    with transaction.atomic():
        rows = list(purchase.lines.all())
        texts = [text if row.pk == line.pk else row.text for row in rows if not delete or row.pk != line.pk]
        new_text = "\n".join(texts)
        if len(new_text) > 4000:
            return "Список слишком длинный."

        updated = False
        if revision is not None and secrets.compare_digest(snapshot, hashlib.sha256(purchase.text.encode()).hexdigest()):
            updated = Purchase.objects.filter(
                pk=purchase.pk, owner=owner_id, text=purchase.text, revision=revision,
            ).update(text=new_text, revision=F("revision") + 1, updated=timezone.now()) == 1
        if not updated:
            return "Список или адрес изменился в другой вкладке. Проверьте сохранённое состояние и повторите действие."

        if delete:
            line.delete()
        else:
            if line.text != text:
                line.quantities = {}
                PurchaseOfferChoice.objects.filter(line=line).delete()
            line.text = text
            line.save(update_fields=["text", "quantities"])
        purchase.refresh_from_db()
        sync_lines(purchase, retain_all_choices=True)
    return ""
