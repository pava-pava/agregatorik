import re
from dataclasses import dataclass

from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse

from .models import Purchase
from .purchase_conflicts import create_purchase_conflict
from .services.address_book import store_address_draft, take_address_draft, update_address_book


def purchase_editor_action(form):
    for action in ("rename_address", "delete_address", "select_address", "set_primary"):
        if form.get(action, ""):
            return action
    return form.get("intent", "")


@dataclass
class AddressBookPost:
    address_book: list
    primary_address: str
    address: str
    error: str
    keep_draft: bool
    text: str
    label: str
    new_address: str
    catalog_choices: list[str]


def handle_address_book_post(request, current_owner, account, action, address_book, primary_address):
    if action not in ("save_address", "select_address", "set_primary", "rename_address", "delete_address"):
        return None

    form = request.POST
    raw_purchase_id = form.get("purchase_id", "")
    purchase_id = None
    if raw_purchase_id:
        if not re.fullmatch("[0-9]{1,18}", raw_purchase_id):
            return HttpResponse(status=404)
        purchase_id = int(raw_purchase_id)
        if not Purchase.objects.filter(pk=purchase_id, owner=current_owner).exists():
            return HttpResponse(status=404)

    text = form.get("text", "")[:4000]
    address_book, primary_address, address, error = update_address_book(
        request, account, action, address_book, primary_address,
    )
    keep_draft = bool(error) or action in ("set_primary", "rename_address", "delete_address")
    if keep_draft and purchase_id is not None:
        draft_id = store_address_draft(
            current_owner, purchase_id, form, address=address, text=text, error=error,
        )
        return redirect(f"{reverse('home')}?purchase_id={purchase_id}&address_draft={draft_id}")

    # An unsaved draft stays in the submitting tab, even if another tab saved a purchase.
    return AddressBookPost(
        address_book, primary_address, address, error, keep_draft, text,
        form.get("label", "Дом") if error else "Дом",
        form.get("new_address", "") if error else "",
        form.getlist("catalog_choice")[:30] if keep_draft else [],
    )


def restore_address_draft(request, current_owner, purchase):
    draft = take_address_draft(current_owner, purchase.pk, request.GET.get("address_draft", ""))
    if draft and purchase.revision != draft.get("revision"):
        return create_purchase_conflict(
            purchase, address=draft.get("address", ""), text=draft.get("text", ""),
            base_revision=draft.get("revision"), catalog_choices=draft.get("catalog_choices", []),
        )
    return draft
