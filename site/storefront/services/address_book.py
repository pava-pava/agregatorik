import re
import uuid

from django.core.cache import cache

from agregatorik.stores import AddressError, validate_moscow_address

from ..models import AccountOwner


def address_problem(address):
    try:
        validate_moscow_address(address)
    except AddressError as exc:
        return str(exc)
    return ""


def _save_address_book(request, account, addresses, primary):
    if account is None:
        request.session["site_addresses"] = addresses
        request.session["site_primary_address"] = primary
        return True
    return AccountOwner.objects.filter(pk=account.pk, addresses=account.addresses,
                                       primary_address=account.primary_address).update(
        addresses=addresses, primary_address=primary,
    ) == 1


def update_address_book(request, account, action, address_book, primary_address):
    address_book_error = ""
    current_address = request.POST.get("address", "")[:200].strip()
    address_book_changed = False
    if action == "save_address":
        new_address = request.POST.get("new_address", "")[:200].strip()
        label = request.POST.get("label", "")[:40].strip() or new_address or "Адрес"
        duplicate = any(x.get("address", "").casefold() == new_address.casefold() for x in address_book)
        new_address_error = address_problem(new_address) if new_address else ""
        if not new_address:
            address_book_error = "Укажите улицу и дом, чтобы сохранить адрес."
        elif new_address_error:
            address_book_error = new_address_error
        elif len(address_book) >= 10:
            address_book_error = "В адресной книге можно сохранить не больше 10 адресов."
        elif duplicate:
            address_book_error = "Этот адрес уже сохранён."
        else:
            first_address = not address_book
            address_book.append({"address": new_address, "label": label})
            address_book_changed = True
            current_address = new_address
            if (account and first_address) or (not account and "site_primary_address" not in request.session):
                primary_address = new_address
    elif action == "select_address":
        chosen = request.POST.get("select_address", "") or request.POST.get("chosen_address", "")
        if any(x.get("address") == chosen for x in address_book):
            current_address = chosen
    elif action == "set_primary":
        chosen = request.POST.get("set_primary", "") or request.POST.get("chosen_address", "")
        if any(x.get("address") == chosen for x in address_book):
            primary_address = chosen
            address_book_changed = True
    elif action == "rename_address":
        renamed_address = request.POST.get("rename_address", "")
        for item in address_book:
            if item.get("address") == renamed_address:
                item["label"] = request.POST.get(f"rename_label_{renamed_address}", "").strip()[:40] or item["address"]
                address_book_changed = True
                break
    elif action == "delete_address":
        deleted_address = request.POST.get("delete_address", "")
        address_book = [item for item in address_book if item.get("address") != deleted_address]
        if primary_address == deleted_address:
            primary_address = ""
        address_book_changed = True
    if address_book_changed and not _save_address_book(request, account, address_book, primary_address):
        address_book_error = "Адресная книга изменилась в другой вкладке. Проверьте её и повторите действие."
    return address_book, primary_address, current_address, address_book_error



def _address_draft_key(owner_id, purchase_id, draft_id):
    return f"address_draft:{owner_id}:{purchase_id}:{draft_id}"


def store_address_draft(owner_id, purchase_id, form, *, address, text, error):
    try:
        revision = int(form.get("revision", ""))
    except ValueError:
        revision = None
    # Each redirect consumes its own copy, even for two tabs on the same purchase.
    draft_id = uuid.uuid4().hex
    cache.set(_address_draft_key(owner_id, purchase_id, draft_id), {
        "revision": revision,
        "text": text,
        "address": address,
        "error": error,
        "label": form.get("label", "Дом") if error else "Дом",
        "new": form.get("new_address", "") if error else "",
        "catalog_choices": form.getlist("catalog_choice")[:30],
    }, timeout=300)
    return draft_id


def take_address_draft(owner_id, purchase_id, draft_id):
    if not re.fullmatch("[0-9a-f]{32}", draft_id):
        return None
    key = _address_draft_key(owner_id, purchase_id, draft_id)
    draft = cache.get(key)
    if draft and cache.delete(key):
        return draft
    return None
