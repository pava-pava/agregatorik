import uuid
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST
from agregatorik.model import parse, split_list, rub
from .demo import example
from .models import Purchase


def owner(request):
    if "site_owner" not in request.session:
        request.session["site_owner"] = str(uuid.uuid4())
    return request.session["site_owner"]


def current_purchase(request, current_owner):
    purchases = Purchase.objects.filter(owner=current_owner)
    selected = request.session.get("site_purchase")
    if selected is not None:
        return purchases.filter(pk=selected).first()
    return purchases.first()


@require_GET
def health(request):
    return HttpResponse("ok", content_type="text/plain")


def home(request):
    current_owner = owner(request)
    purchase = current_purchase(request, current_owner)
    error, needs = "", []
    if request.method == "POST":
        if purchase is None:
            purchase = Purchase(owner=current_owner)
        purchase.address = request.POST.get("address", "").strip()[:200]
        purchase.text = request.POST.get("text", "")[:4000]
        purchase.save()
        request.session["site_purchase"] = purchase.pk
        try:
            if not purchase.address:
                raise ValueError("Укажите улицу и дом.")
            needs = parse(purchase.text)
        except ValueError as exc:
            error = str(exc)
    previous = Purchase.objects.filter(owner=current_owner).exclude(text="")
    if purchase is not None:
        previous = previous.exclude(pk=purchase.pk)
    previous = [(item, len(split_list(item.text))) for item in previous[:20]]
    return render(request, "storefront/home.html", {"purchase": purchase, "error": error, "needs": needs, "previous": previous})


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


@require_GET
def demo(request):
    needs, lenta, vv = example()
    def details(offer):
        if offer is None:
            return None
        return {"name": offer.name, "count": f"{offer.count:g}", "price": rub(offer.cost)}
    rows = [(need.label(), details(lenta.at(i)), details(vv.at(i))) for i, need in enumerate(needs)]
    return render(request, "storefront/demo.html", {"rows": rows, "lenta": lenta, "vv": vv, "lenta_sum": rub(lenta.subtotal), "vv_sum": rub(vv.subtotal)})
