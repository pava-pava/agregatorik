import uuid
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST
from agregatorik.model import parse
from .models import Purchase


def owner(request):
    if "site_owner" not in request.session:
        request.session["site_owner"] = str(uuid.uuid4())
    return request.session["site_owner"]

@require_GET
def health(request):
    return HttpResponse("ok", content_type="text/plain")


def home(request):
    current_owner = owner(request)
    purchase = Purchase.objects.filter(owner=current_owner).first()
    error, needs = "", []
    if request.method == "POST":
        if purchase is None:
            purchase = Purchase(owner=current_owner)
        purchase.address = request.POST.get("address", "").strip()[:200]
        purchase.text = request.POST.get("text", "")[:4000]
        purchase.save()
        try:
            if not purchase.address:
                raise ValueError("Укажите улицу и дом.")
            needs = parse(purchase.text)
        except ValueError as exc:
            error = str(exc)
    return render(request, "storefront/home.html", {"purchase": purchase, "error": error, "needs": needs})

@require_POST
def new_purchase(request):
    Purchase.objects.create(owner=owner(request))
    return redirect("home")
