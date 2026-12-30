import uuid

from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse

from .models import Purchase, PurchaseConflict
from .purchase_editor_forms import posted_revision, validate_purchase_input
from .services.address_book import address_problem
from .services.purchases import update_purchase_at_revision


def redirect_to_purchase_comparison(purchase):
    destination = reverse("purchase_comparison", args=[purchase.pk])
    return redirect(f"{destination}?live=1")


def handle_purchase_conflict(request, current_owner, posted_id, action):
    if not posted_id.isdecimal():
        return HttpResponse(status=404)
    purchase = get_object_or_404(Purchase, pk=int(posted_id), owner=current_owner)
    try:
        conflict_id = uuid.UUID(request.POST.get("conflict_id", ""))
    except (ValueError, AttributeError):
        return HttpResponse(status=404)
    draft = get_object_or_404(PurchaseConflict, pk=conflict_id, purchase=purchase)
    request.session["site_purchase"] = purchase.pk
    if action == "discard_conflict":
        draft.delete()
        request.session.pop(f"site_conflict_catalog_choices_{draft.pk}", None)
        return redirect(f"{reverse('home')}?purchase_id={purchase.pk}#conflicts")

    proposed_address = request.POST.get("draft_address", draft.address)[:200]
    if proposed_address != draft.address:
        PurchaseConflict.objects.filter(pk=draft.pk, purchase=purchase).update(address=proposed_address)
        draft.address = proposed_address
    if address_problem(proposed_address) and not address_problem(purchase.address):
        return redirect(f"{reverse('home')}?purchase_id={purchase.pk}&conflict={draft.pk}&invalid_conflict_address=1#conflicts")

    expected_revision = posted_revision(request)
    changed = 0
    if expected_revision is not None:
        with transaction.atomic():
            changed = update_purchase_at_revision(
                purchase, current_owner, expected_revision, address=draft.address, text=draft.text,
                load_choices=lambda: draft.catalog_choices or request.session.pop(
                    f"site_conflict_catalog_choices_{draft.pk}", [],
                ),
            )
            if changed:
                draft.delete()
    if changed:
        _, line_errors, list_error, address_error = validate_purchase_input(purchase.address, purchase.text)
        invalid = bool(address_error or line_errors or list_error)
        if request.POST.get("after_resolve") == "compare" and not invalid:
            return redirect_to_purchase_comparison(purchase)
        if invalid:
            return redirect(f"{reverse('home')}?purchase_id={purchase.pk}&saved_invalid=1#result")
        return redirect(f"{reverse('home')}?purchase_id={purchase.pk}#result")
    # The draft row is deliberately retained. The next GET shows the
    # latest saved values and this draft so the user can confirm again.
    return redirect(f"{reverse('home')}?purchase_id={purchase.pk}&conflict={draft.pk}#conflicts")


def create_purchase_conflict(purchase, *, address, text, base_revision, catalog_choices):
    conflict = PurchaseConflict.objects.create(
        purchase=purchase, address=address, text=text,
        base_revision=base_revision, catalog_choices=catalog_choices,
    )
    return redirect(f"{reverse('home')}?purchase_id={purchase.pk}&conflict={conflict.pk}#conflicts")
