import hashlib

from django.contrib.auth import login, logout
from django.contrib.auth.forms import AuthenticationForm
from django.core.cache import cache
from django.db import transaction
from django.db.models import F
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from agregatorik.model import split_list
from .models import Purchase
from .views import current_purchase, owner, save_catalog_choices, sync_lines


_PENDING = "guest_import"
_STALE = "Гостевой список изменился. Откройте актуальный список и повторите вход."


def _guest_snapshot(request):
    guest_owner = owner(request)
    posted_id = request.POST.get("purchase_id")
    if posted_id is None:
        purchase = current_purchase(request, guest_owner)
    elif posted_id:
        if not posted_id.isascii() or not posted_id.isdecimal() or len(posted_id) > 18:
            raise ValueError(_STALE)
        purchase = Purchase.objects.filter(pk=int(posted_id), owner=guest_owner).first()
        if purchase is None or request.POST.get("revision") != str(purchase.revision):
            raise ValueError(_STALE)
    else:
        purchase = None

    text = request.POST.get("text", purchase.text if purchase else "")
    address = request.POST.get("address", purchase.address if purchase else "")
    if len(text) > 4000 or len(address) > 200:
        raise ValueError("Сократите список до 4000 символов, а адрес до 200.")
    if not split_list(text):
        return None

    if purchase is None:
        # Give an unsaved draft a guest-owned identity before the session changes.
        with transaction.atomic():
            purchase = Purchase.objects.create(owner=guest_owner, text=text, address=address, revision=1)
            sync_lines(purchase)
    return {
        "id": purchase.pk, "owner": guest_owner, "revision": purchase.revision,
        "text": text, "address": address,
        "choices": [value[:90] for value in request.POST.getlist("catalog_choice")[:30]],
    }


@require_POST
@never_cache
def account_login(request):
    if request.user.is_authenticated:
        return JsonResponse({"next": reverse("import_guest_purchase" if request.session.get(_PENDING) else "home")})

    username = request.POST.get("username", "")[:150].strip().casefold()
    throttle = "account-login:" + hashlib.sha256(username.encode()).hexdigest()
    cache.add(throttle, 0, timeout=300)
    try:
        attempts = cache.incr(throttle)
    except ValueError:
        cache.add(throttle, 1, timeout=300)
        attempts = 1
    if attempts > 8:
        return JsonResponse({"error": "Слишком много попыток. Повторите вход через несколько минут."}, status=429)
    form = AuthenticationForm(request, data=request.POST)
    if not form.is_valid():
        return JsonResponse({"error": "Проверьте логин и пароль и повторите вход."}, status=400)
    cache.delete(throttle)

    try:
        snapshot = _guest_snapshot(request)
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=409)
    request.session.flush()
    login(request, form.get_user())
    if snapshot:
        request.session[_PENDING] = snapshot
    return JsonResponse({"next": reverse("import_guest_purchase" if snapshot else "home")})


@require_http_methods(["GET", "POST"])
@never_cache
def import_guest_purchase(request):
    snapshot = request.session.get(_PENDING) if request.user.is_authenticated else None
    if not snapshot:
        return redirect("home")

    context = {"snapshot": snapshot, "lines": split_list(snapshot["text"])}
    if request.method == "GET":
        return render(request, "storefront/account_import.html", context)
    if request.POST.get("decision") == "skip":
        request.session.pop(_PENDING, None)
        return redirect("home")
    if request.POST.get("decision") != "add":
        return render(request, "storefront/account_import.html", context, status=400)

    account_owner = owner(request)
    with transaction.atomic():
        moved = Purchase.objects.filter(
            pk=snapshot["id"], owner=snapshot["owner"], revision=snapshot["revision"],
        ).update(owner=account_owner, text=snapshot["text"], address=snapshot["address"],
                 revision=F("revision") + 1, updated=timezone.now())
        purchase = Purchase.objects.filter(pk=snapshot["id"], owner=account_owner).first()
        if moved:
            lines = sync_lines(purchase, retain_all_choices=True)
            save_catalog_choices(snapshot["choices"], purchase, lines)

    if purchase is None:
        return render(request, "storefront/account_import.html", {**context, "error": _STALE}, status=409)

    request.session.pop(_PENDING, None)
    request.session["site_purchase"] = purchase.pk
    return redirect("home")


@require_POST
@never_cache
def account_logout(request):
    logout(request)
    return redirect("home")
