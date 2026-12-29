import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass

from django.db import transaction
from django.db.models import F
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from agregatorik.model import parse, split_list

from .models import Purchase, PurchaseConflict, PurchaseLine, PurchaseOfferChoice
from .services.address_book import address_problem, store_address_draft, take_address_draft, update_address_book
from .services.ownership import owner
from .services.purchases import current_purchase, save_catalog_choices, sync_lines


def load_editor_purchase(request, current_owner):
    requested_purchase_id = request.GET.get("purchase_id", "")
    if requested_purchase_id:
        if not requested_purchase_id.isdecimal():
            return HttpResponse(status=404)
        return get_object_or_404(Purchase, pk=int(requested_purchase_id), owner=current_owner)
    return current_purchase(request, current_owner)



def editor_get_feedback(request, purchase):
    error, needs = "", []
    line_errors, list_error, address_error = [], "", ""
    if request.method == "GET" and purchase and request.GET.get("saved_invalid") == "1":
        needs, line_errors, list_error, address_error = validate_purchase_input(purchase.address, purchase.text)
        error = list_error or ("Проверьте название и количество в отмеченных строках." if line_errors else "")
    if request.method == "GET" and purchase and request.GET.get("invalid_conflict_address") == "1":
        error = "Уточните адрес в поле черновика и повторите восстановление."
    return error, needs, line_errors, list_error, address_error


def redirect_to_purchase_comparison(purchase):
    destination = reverse("purchase_comparison", args=[purchase.pk])
    return redirect(f"{destination}?live=1")


def validate_purchase_input(address, text):
    """Validate site form rows without changing the shared bot/Mini App parser."""
    rows = [(number, product) for number, physical in enumerate(text.splitlines(), 1)
            for product in split_list(physical)]
    errors = []
    list_error = ""
    address_error = ""
    if not rows:
        list_error = "Добавьте хотя бы один продукт в список."
    elif len(rows) > 15:
        list_error = "В списке может быть не больше 15 продуктов."
    else:
        for number, value in rows:
            try:
                parse(value)
            except ValueError as exc:
                message = str(exc)
                if "одно количество" in message:
                    message = "Укажите одно количество для продукта, например «молоко 1 л»."
                elif "от 1 до 15" in message:
                    message = "Уточните название продукта и количество."
                errors.append({"line": number, "message": message})
    if not address.strip():
        address_error = "Укажите адрес доставки."
    else:
        address_error = address_problem(address)
    if list_error or errors or address_error:
        return [], errors, list_error, address_error
    # Per product validation above handles line errors and split_list gives the
    # same product boundaries as parse. Parse the entire list only once.
    return parse(text), [], "", ""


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

    try:
        expected_revision = int(request.POST.get("revision", ""))
    except (TypeError, ValueError):
        expected_revision = None
    changed = 0
    if expected_revision is not None:
        with transaction.atomic():
            changed = Purchase.objects.filter(
                pk=purchase.pk, owner=current_owner, revision=expected_revision
            ).update(address=draft.address, text=draft.text,
                     revision=F("revision") + 1, updated=timezone.now())
            if changed:
                purchase.address, purchase.text = draft.address, draft.text
                purchase.revision = expected_revision + 1
                save_catalog_choices(
                    draft.catalog_choices or request.session.pop(f"site_conflict_catalog_choices_{draft.pk}", []),
                    purchase, sync_lines(purchase),
                )
                draft.delete()
            else:
                purchase.refresh_from_db()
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



@dataclass
class PurchaseEditorResult:
    purchase: Purchase | None
    needs: list
    line_errors: list
    error: str
    list_error: str
    address_error: str
    form_catalog_choices: list[str]


def create_purchase_conflict(purchase, *, address, text, base_revision, catalog_choices):
    conflict = PurchaseConflict.objects.create(
        purchase=purchase, address=address, text=text,
        base_revision=base_revision, catalog_choices=catalog_choices,
    )
    return redirect(f"{reverse('home')}?purchase_id={purchase.pk}&conflict={conflict.pk}#conflicts")


def restore_address_draft(request, current_owner, purchase):
    draft = take_address_draft(current_owner, purchase.pk, request.GET.get("address_draft", ""))
    if draft and purchase.revision != draft.get("revision"):
        return create_purchase_conflict(
            purchase, address=draft.get("address", ""), text=draft.get("text", ""),
            base_revision=draft.get("revision"), catalog_choices=draft.get("catalog_choices", []),
        )
    return draft


def save_purchase_editor(request, current_owner, purchase, *, posted_id, action, form_address, form_text):
    needs, line_errors = [], []
    error, list_error, address_error = "", "", ""
    form_catalog_choices = []
    target = None
    if posted_id:
        if not posted_id.isdecimal():
            return HttpResponse(status=404)
        target = Purchase.objects.filter(pk=int(posted_id), owner=current_owner).first()
        if target is None:
            return HttpResponse(status=404)
    elif purchase is not None:
        target = purchase
    elif Purchase.objects.filter(owner=current_owner).exists():
        target = Purchase.objects.filter(owner=current_owner).first()

    if target is None:
        if posted_id or request.POST.get("revision", ""):
            error = "Не удалось определить сохранённую покупку. Откройте её заново и повторите ввод."
        else:
            with transaction.atomic():
                purchase = Purchase.objects.create(owner=current_owner, address=form_address, text=form_text, revision=1)
                save_catalog_choices(request.POST.getlist("catalog_choice"), purchase, sync_lines(purchase))
            request.session["site_purchase"] = purchase.pk
            if action in ("save_address", "select_address"):
                return redirect("home")
            needs, line_errors, list_error, address_error = validate_purchase_input(purchase.address, purchase.text)
            if address_error or line_errors or list_error:
                error = address_error or list_error or "Исправьте отмеченные строки списка."
            if action == "compare" and not error:
                return redirect_to_purchase_comparison(purchase)
    else:
        purchase = target
        request.session["site_purchase"] = purchase.pk
        expected_revision = request.POST.get("revision", "")
        try:
            expected_revision = int(expected_revision)
        except (TypeError, ValueError):
            expected_revision = None
        if not posted_id:
            expected_revision = None
        changed = 0
        invalid_address = (expected_revision == purchase.revision
                           and address_problem(form_address)
                           and not address_problem(purchase.address))
        if invalid_address:
            needs, line_errors, list_error, address_error = validate_purchase_input(form_address, form_text)
            error = address_error
            form_catalog_choices = request.POST.getlist("catalog_choice")[:30]
        elif expected_revision is not None:
            with transaction.atomic():
                changed = Purchase.objects.filter(
                    pk=purchase.pk, owner=current_owner, revision=expected_revision
                ).update(address=form_address, text=form_text, revision=F("revision") + 1,
                         updated=timezone.now())
                if changed:
                    purchase.address = form_address
                    purchase.text = form_text
                    purchase.revision = expected_revision + 1
                    save_catalog_choices(request.POST.getlist("catalog_choice"), purchase, sync_lines(purchase))
                else:
                    purchase.refresh_from_db()
        if changed:
            if action in ("save_address", "select_address"):
                return redirect("home")
            needs, line_errors, list_error, address_error = validate_purchase_input(purchase.address, purchase.text)
            if address_error or line_errors or list_error:
                error = address_error or list_error or "Исправьте отмеченные строки списка."
            if action == "compare" and not error:
                return redirect_to_purchase_comparison(purchase)
        elif not invalid_address:
            purchase.refresh_from_db()
            # Persist each conflict independently: concurrent requests with the
            # same Django session cookie can overwrite session snapshots.
            return create_purchase_conflict(
                purchase, address=form_address, text=form_text,
                base_revision=expected_revision, catalog_choices=request.POST.getlist("catalog_choice")[:30],
            )
    return PurchaseEditorResult(
        purchase, needs, line_errors, error, list_error, address_error, form_catalog_choices,
    )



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
    text = form.get("text", "")[:4000]
    address_book, primary_address, address, error = update_address_book(
        request, account, action, address_book, primary_address,
    )
    keep_draft = bool(error) or action in ("set_primary", "rename_address", "delete_address")
    purchase_id = form.get("purchase_id", "")
    if keep_draft and purchase_id:
        if not re.fullmatch("[0-9]{1,18}", purchase_id):
            return HttpResponse(status=404)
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


@require_POST
def change_line(request, purchase_id, line_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    line = get_object_or_404(PurchaseLine, pk=line_id, purchase=purchase)
    submitted = request.POST.get("line_text", "").strip()
    action = request.POST.get("action", "")
    expected = request.POST.get("snapshot", "")
    try:
        expected_revision = int(request.POST.get("revision", ""))
    except (TypeError, ValueError):
        expected_revision = None
    error = ""
    if action not in ("save", "delete"):
        error = "Неизвестное действие."
    elif action == "save":
        try:
            if len(split_list(submitted)) != 1:
                raise ValueError("Укажите один продукт в строке.")
            parse(submitted)
        except ValueError as exc:
            error = str(exc)
    return_to_comparison = request.POST.get("return_to") == "comparison"
    if error:
        request.session["line_feedback"] = {"id": str(line.pk), "value": submitted, "error": error}
    else:
        with transaction.atomic():
            rows = list(purchase.lines.all())
            texts = [submitted if row.pk == line.pk else row.text for row in rows if action != "delete" or row.pk != line.pk]
            new_text = "\n".join(texts)
            if len(new_text) > 4000:
                request.session["line_feedback"] = {"id": str(line.pk), "value": submitted, "error": "Список слишком длинный."}
            else:
                updated = False
                if (expected_revision is not None
                        and secrets.compare_digest(expected, hashlib.sha256(purchase.text.encode()).hexdigest())):
                    updated = Purchase.objects.filter(
                        pk=purchase.pk, owner=owner(request), text=purchase.text,
                        revision=expected_revision,
                    ).update(text=new_text, revision=F("revision") + 1, updated=timezone.now()) == 1
                if not updated:
                    request.session["line_feedback"] = {"id": str(line.pk), "value": submitted,
                        "error": "Список или адрес изменился в другой вкладке. Проверьте сохранённое состояние и повторите действие."}
                else:
                    if action == "delete":
                        line.delete()
                    else:
                        if line.text != submitted:
                            line.quantities = {}
                            PurchaseOfferChoice.objects.filter(line=line).delete()
                        line.text = submitted
                        line.save(update_fields=["text", "quantities"])
                    purchase.refresh_from_db()
                    sync_lines(purchase, retain_all_choices=True)
    request.session["site_purchase"] = purchase.pk
    if return_to_comparison:
        destination = reverse("purchase_comparison", kwargs={"purchase_id": purchase.pk})
        if request.session.get("line_feedback", {}).get("id") == str(line.pk):
            return redirect(f"{destination}?edit_line={line.pk}#edit-{line.pk}")
        request.session["comparison_updated"] = {"purchase": purchase.pk, "line": str(line.pk), "kind": "edit"}
        return redirect(f"{destination}?updated=1#product-{line.pk}")
    return redirect("home")
