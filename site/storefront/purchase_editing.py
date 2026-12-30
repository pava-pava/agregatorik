from dataclasses import dataclass

from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from agregatorik.model import parse, split_list

from .models import Purchase, PurchaseLine
from .purchase_conflicts import create_purchase_conflict, redirect_to_purchase_comparison
from .purchase_editor_forms import posted_revision, validate_purchase_input
from .services.address_book import address_problem
from .services.ownership import owner
from .services.purchases import create_purchase, current_purchase, update_purchase_at_revision, update_purchase_line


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


@dataclass
class PurchaseEditorResult:
    purchase: Purchase | None
    needs: list
    line_errors: list
    error: str
    list_error: str
    address_error: str
    form_catalog_choices: list[str]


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

    changed = False
    if target is None:
        if posted_id or request.POST.get("revision", ""):
            error = "Не удалось определить сохранённую покупку. Откройте её заново и повторите ввод."
        else:
            purchase = create_purchase(
                current_owner, address=form_address, text=form_text,
                catalog_choices=request.POST.getlist("catalog_choice"),
            )
            request.session["site_purchase"] = purchase.pk
            changed = True
    else:
        purchase = target
        request.session["site_purchase"] = purchase.pk
        expected_revision = posted_revision(request) if posted_id else None
        invalid_address = (expected_revision == purchase.revision
                           and address_problem(form_address)
                           and not address_problem(purchase.address))
        if invalid_address:
            needs, line_errors, list_error, address_error = validate_purchase_input(form_address, form_text)
            error = address_error
            form_catalog_choices = request.POST.getlist("catalog_choice")[:30]
        elif expected_revision is not None:
            changed = update_purchase_at_revision(
                purchase, current_owner, expected_revision, address=form_address, text=form_text,
                load_choices=lambda: request.POST.getlist("catalog_choice"),
            )
        if not changed and not invalid_address:
            # Persist each conflict independently: concurrent requests with the
            # same Django session cookie can overwrite session snapshots.
            return create_purchase_conflict(
                purchase, address=form_address, text=form_text,
                base_revision=expected_revision, catalog_choices=request.POST.getlist("catalog_choice")[:30],
            )
    if changed:
        if action in ("save_address", "select_address"):
            return redirect("home")
        needs, line_errors, list_error, address_error = validate_purchase_input(purchase.address, purchase.text)
        if address_error or line_errors or list_error:
            error = address_error or list_error or "Исправьте отмеченные строки списка."
        if action == "compare" and not error:
            return redirect_to_purchase_comparison(purchase)
    return PurchaseEditorResult(
        purchase, needs, line_errors, error, list_error, address_error, form_catalog_choices,
    )


@require_POST
def change_line(request, purchase_id, line_id):
    current_owner = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=current_owner)
    line = get_object_or_404(PurchaseLine, pk=line_id, purchase=purchase)
    submitted = request.POST.get("line_text", "").strip()
    action = request.POST.get("action", "")
    expected = request.POST.get("snapshot", "")
    expected_revision = posted_revision(request)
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
    if not error:
        error = update_purchase_line(
            purchase, line, current_owner, text=submitted, delete=action == "delete",
            snapshot=expected, revision=expected_revision,
        )
    if error:
        request.session["line_feedback"] = {"id": str(line.pk), "value": submitted, "error": error}
    request.session["site_purchase"] = purchase.pk
    if return_to_comparison:
        destination = reverse("purchase_comparison", kwargs={"purchase_id": purchase.pk})
        if request.session.get("line_feedback", {}).get("id") == str(line.pk):
            return redirect(f"{destination}?edit_line={line.pk}#edit-{line.pk}")
        request.session["comparison_updated"] = {"purchase": purchase.pk, "line": str(line.pk), "kind": "edit"}
        return redirect(f"{destination}?updated=1#product-{line.pk}")
    return redirect("home")
