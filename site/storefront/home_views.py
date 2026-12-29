from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .demo import example
from .home_presentation import home_context
from .models import AccountOwner, Purchase
from .purchase_editing import (
    editor_get_feedback, handle_address_book_post, handle_purchase_conflict, load_editor_purchase,
    purchase_editor_action, restore_address_draft, save_purchase_editor,
)
from .services.address_book import address_problem
from .services.ownership import owner


@never_cache
def home(request):
    current_owner = owner(request)
    account = AccountOwner.objects.get(user=request.user) if request.user.is_authenticated else None
    purchase = load_editor_purchase(request, current_owner)
    if isinstance(purchase, HttpResponse):
        return purchase
    error, needs, line_errors, list_error, address_error = editor_get_feedback(request, purchase)
    form_text = purchase.text if purchase else ""
    form_address = purchase.address if purchase else ""
    address_book = [entry.copy() for entry in account.addresses] if account else request.session.get("site_addresses", [])
    address_book_error = ""
    address_form_label = "Дом"
    address_form_new = ""
    form_catalog_choices = []
    if request.method == "GET" and purchase:
        draft = restore_address_draft(request, current_owner, purchase)
        if isinstance(draft, HttpResponse):
            return draft
        if draft:
            form_text, form_address = draft.get("text", ""), draft.get("address", "")
            address_book_error = draft.get("error", "")
            address_form_label = draft.get("label", "Дом")
            address_form_new = draft.get("new", "")
            form_catalog_choices = draft.get("catalog_choices", [])
    primary_address = account.primary_address if account else request.session.get("site_primary_address", "")
    address_draft = False
    if request.method == "POST":
        action = purchase_editor_action(request.POST)
        address_post = handle_address_book_post(
            request, current_owner, account, action, address_book, primary_address,
        )
        if isinstance(address_post, HttpResponse):
            return address_post
        if address_post is not None:
            address_book = address_post.address_book
            primary_address = address_post.primary_address
            current_address = address_post.address
            address_book_error = address_post.error
            address_draft = address_post.keep_draft
            if address_draft:
                purchase = None
                form_text, form_address = address_post.text, address_post.address
                address_form_label = address_post.label
                address_form_new = address_post.new_address
                form_catalog_choices = address_post.catalog_choices
    if request.method == "POST" and not address_draft:
        posted_id = request.POST.get("purchase_id", "")
        if action in ("resolve_conflict", "discard_conflict"):
            return handle_purchase_conflict(request, current_owner, posted_id, action)

        form_address = request.POST.get("address", "")[:200]
        form_text = request.POST.get("text", "")[:4000]
        if action in ("select_address", "save_address"):
            form_address = current_address
            form_text = request.POST.get("text", "")[:4000]
        elif action == "set_primary":
            form_address = request.POST.get("address", "")[:200]
            form_text = request.POST.get("text", "")[:4000]
        elif action == "" and form_address == "" and primary_address and not address_problem(primary_address):
            # An explicitly empty ordinary editor uses the selected default address.
            form_address = primary_address
        saved = save_purchase_editor(
            request, current_owner, purchase, posted_id=posted_id, action=action,
            form_address=form_address, form_text=form_text,
        )
        if isinstance(saved, HttpResponse):
            return saved
        purchase = saved.purchase
        needs, line_errors = saved.needs, saved.line_errors
        error, list_error, address_error = saved.error, saved.list_error, saved.address_error
        form_catalog_choices = saved.form_catalog_choices
    context = home_context(
        request, current_owner, purchase, example(),
        form_text=form_text, form_address=form_address,
        form_catalog_choices=form_catalog_choices, address_book=address_book,
        primary_address=primary_address,
    )
    return render(request, "storefront/home.html", {
        **context,
        "purchase": purchase,
        "error": error,
        "needs": needs,
        "form_text": form_text,
        "list_line_errors": line_errors,
        "list_error": list_error,
        "address_error": address_error,
        "address_book": address_book,
        "primary_address": primary_address,
        "address_book_error": address_book_error,
        "address_form_label": address_form_label,
        "address_form_new": address_form_new,
    })


@require_POST
def new_purchase(request):
    purchase = Purchase.objects.create(owner=owner(request))
    request.session["site_purchase"] = purchase.pk
    return redirect("home")


@require_POST
def resume_purchase(request, purchase_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    request.session["site_purchase"] = purchase.pk
    return redirect("home")
