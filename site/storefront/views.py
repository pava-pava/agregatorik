import uuid
import hashlib
import secrets
from decimal import Decimal, ROUND_HALF_UP
from difflib import SequenceMatcher
from django.db import transaction
from django.utils import timezone
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST
from agregatorik.model import parse, split_list, rub
from .demo import example, for_list
from .models import Purchase, PurchaseLine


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


def sync_lines(purchase):
    """Keep identities for unchanged rows and pair edited rows in place."""
    old = list(purchase.lines.all())
    new = split_list(purchase.text)
    matcher = SequenceMatcher(a=[item.text for item in old], b=new, autojunk=False)
    retained = set()
    result = []
    for tag, a, b, c, d in matcher.get_opcodes():
        if tag == "equal":
            pairs = zip(old[a:b], new[c:d])
        elif tag == "replace":
            pairs = zip(old[a:b], new[c:d])
        else:
            pairs = []
        paired = list(pairs)
        for item, text in paired:
            retained.add(item.pk)
            item.text = text
            result.append(item)
        if tag in ("replace", "insert"):
            for text in new[c + len(paired):d]:
                result.append(PurchaseLine(purchase=purchase, text=text))
    purchase.lines.exclude(pk__in=retained).delete()
    for position, item in enumerate(result):
        item.position = position
        item.save()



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
        with transaction.atomic():
            purchase.save()
            sync_lines(purchase)
        request.session["site_purchase"] = purchase.pk
        try:
            if not purchase.address:
                raise ValueError("Укажите улицу и дом.")
            needs = parse(purchase.text)
            if request.POST.get("intent") == "compare":
                return redirect("purchase_comparison", purchase_id=purchase.pk)
        except ValueError as exc:
            error = str(exc)
    demo_error = request.session.pop("demo_error", "")
    line_feedback = request.session.pop("line_feedback", {})
    line_rows = []
    if purchase:
        for line in purchase.lines.all():
            feedback = line_feedback if line_feedback.get("id") == str(line.pk) else {}
            line_rows.append({"item": line, "value": feedback.get("value", line.text), "error": feedback.get("error", "")})
    previous = Purchase.objects.filter(owner=current_owner).exclude(text="")
    if purchase is not None:
        previous = previous.exclude(pk=purchase.pk)
    previous = [(item, len(split_list(item.text))) for item in previous[:20]]
    sample_needs, sample_lenta, sample_vv = example()
    sample = {"lenta_sum": rub(sample_lenta.subtotal), "vv_sum": rub(sample_vv.subtotal), "lenta_count": len(sample_lenta.selected), "vv_count": len(sample_vv.selected), "count": len(sample_needs)}
    return render(request, "storefront/home.html", {"sample": sample, "purchase": purchase, "error": error, "needs": needs, "previous": previous, "demo_error": demo_error, "line_rows": line_rows, "snapshot": hashlib.sha256(purchase.text.encode()).hexdigest() if purchase else "", "line_general_error": line_feedback.get("general", "")})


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
    return render_demo(request, *example())


@require_GET
def purchase_comparison(request, purchase_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    request.session["site_purchase"] = purchase.pk
    if not purchase.address:
        request.session["demo_error"] = "Сначала сохраните адрес."
        return redirect("home")
    try:
        needs = parse(purchase.text)
    except ValueError:
        request.session["demo_error"] = "Проверьте сохранённый список: в нём есть ошибка."
        return redirect("home")

    lines = list(purchase.lines.all())
    expected_text = split_list(purchase.text)
    line_ids = [str(line.pk) for line in lines] if [line.text for line in lines] == expected_text and len(lines) == len(needs) else []
    edit_line = request.GET.get("edit_line", "")
    feedback = request.session.pop("line_feedback", {})
    if edit_line:
        try:
            edit_line = str(uuid.UUID(edit_line))
        except (ValueError, AttributeError):
            from django.http import Http404
            raise Http404
        line = get_object_or_404(PurchaseLine, pk=edit_line, purchase=purchase)
        if edit_line not in line_ids:
            edit_line = ""
            feedback = {"error": "Строка не совпала с текущим списком. Обновите список перед правкой."}
        elif feedback.get("id") != edit_line:
            feedback = {}
    updated_line = ""
    pending_update = request.session.pop("comparison_updated", None) if request.GET.get("updated") == "1" else None
    if (type(pending_update) is dict and pending_update.get("purchase") == purchase.pk
            and isinstance(pending_update.get("line"), str)
            and pending_update["line"] in line_ids):
        updated_line = pending_update["line"]
    return render_demo(request, needs, *for_list(needs)[1:], purchase=purchase,
                       line_ids=line_ids, edit_line=edit_line, line_feedback=feedback,
                       snapshot=hashlib.sha256(purchase.text.encode()).hexdigest(),
                       edit_available=bool(line_ids), updated_line=updated_line)


def render_demo(request, needs, lenta, vv, *, purchase=None, line_ids=None,
                edit_line="", line_feedback=None, snapshot="", edit_available=False,
                updated_line=""):
    from agregatorik.model import LABEL, size

    def amount_details(offer, need):
        unit = offer.unit
        amount = offer.amount
        known_unit = unit in LABEL
        known_amount = known_unit and isinstance(amount, (int, float)) and amount > 0
        actual = size(amount, unit) if known_amount else None
        per_unit = None
        if offer.cost is not None and known_amount and unit in ("г", "мл", "шт"):
            factor = 1000 if unit in ("г", "мл") else 1
            rate = int((Decimal(offer.cost * factor) / Decimal(str(amount))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            per_unit = f"{rub(rate)}/{LABEL[unit]}"
        difference = None
        quantity_problem = not known_amount or need.unit != unit
        shortage = False
        if known_amount and need.unit == unit:
            delta = amount - need.amount
            if delta > 0:
                difference = f"На {size(delta, unit)} больше запроса"
            elif delta < 0:
                difference = f"На {size(-delta, unit)} меньше запроса"
                shortage = True
            else:
                difference = "Количество совпадает с запросом"
        sale_count = None
        integral_count = isinstance(offer.count, int) or (
            isinstance(offer.count, float) and offer.count.is_integer()
        )
        if not offer.weighted and integral_count and offer.count > 0:
            sale_count = str(int(offer.count))
        return {"actual": actual, "amount_unknown": not known_amount,
                "rate": per_unit, "difference": difference, "sale_count": sale_count,
                "quantity_problem": quantity_problem, "shortage": shortage}

    def details(basket, index):
        offer = basket.at(index)
        if index in basket.errors:
            return {"problem": "Не удалось проверить предложение", "unresolved": True}
        if offer is None:
            return {"problem": "Не найдено", "unresolved": True}
        problems = []
        if offer.cost is None:
            problems.append("Цена не подтверждена")
        if offer.stock is not None and basket.quantities[offer.pid] > offer.stock:
            problems.append("Недостаточно товара")
        offer_details = amount_details(offer, needs[index])
        if offer_details["shortage"]:
            problems.append("Недостаточное количество для запроса")
        elif offer_details["quantity_problem"]:
            problems.append("Количество нельзя сопоставить с запросом")
        return {"name": offer.name, **offer_details,
                "price": rub(offer.cost) if offer.cost is not None else None,
                "problem": ". ".join(problems), "unresolved": bool(problems)}

    rows = []
    for i, need in enumerate(needs):
        left, right = details(lenta, i), details(vv, i)
        line_id = line_ids[i] if line_ids and i < len(line_ids) else ""
        rows.append({"id": i + 1, "line_id": line_id, "label": need.label(), "left": left, "right": right,
                     "unresolved": left["unresolved"] or right["unresolved"]})
    rows.sort(key=lambda row: not row["unresolved"])
    unresolved_count = sum(row["unresolved"] for row in rows)

    def summary(basket):
        selected = [basket.at(i) for i in range(len(needs))
                    if i not in basket.errors and basket.at(i) is not None]
        prices = [offer.cost for offer in selected if offer.cost is not None]
        return {"selected": len(selected), "known": len(prices),
                "sum": rub(sum(prices)) if prices else None}
    common = [(lenta.at(i), vv.at(i)) for i in range(len(needs))
              if i not in lenta.errors and i not in vv.errors
              and lenta.at(i) is not None and vv.at(i) is not None
              and lenta.at(i).cost is not None and vv.at(i).cost is not None]
    common_lenta = rub(sum(left.cost for left, _ in common)) if common else None
    common_vv = rub(sum(right.cost for _, right in common)) if common else None
    if line_feedback is None:
        line_feedback = {}
    if edit_line:
        line = purchase.lines.get(pk=edit_line)
        line_feedback.setdefault("value", line.text)
    return render(request, "storefront/demo.html", {"common_count": len(common), "common_lenta": common_lenta, "common_vv": common_vv, "rows": rows, "lenta": summary(lenta), "vv": summary(vv), "unresolved_count": unresolved_count, "purchase": purchase, "edit_line": edit_line, "line_feedback": line_feedback, "snapshot": snapshot, "edit_available": edit_available, "updated_line": updated_line})


@require_POST
def change_line(request, purchase_id, line_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    line = get_object_or_404(PurchaseLine, pk=line_id, purchase=purchase)
    submitted = request.POST.get("line_text", "").strip()
    action = request.POST.get("action", "")
    expected = request.POST.get("snapshot", "")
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
            elif not secrets.compare_digest(expected, hashlib.sha256(purchase.text.encode()).hexdigest()) or not Purchase.objects.filter(pk=purchase.pk, owner=owner(request), text=purchase.text).update(text=new_text, updated=timezone.now()):
                request.session["line_feedback"] = {"id": str(line.pk), "value": submitted, "error": "Список изменился в другой вкладке. Проверьте текущий состав и повторите действие."}
            else:
                if action == "delete":
                    line.delete()
                else:
                    line.text = submitted
                    line.save(update_fields=["text"])
    request.session["site_purchase"] = purchase.pk
    if return_to_comparison:
        destination = reverse("purchase_comparison", kwargs={"purchase_id": purchase.pk})
        if request.session.get("line_feedback", {}).get("id") == str(line.pk):
            return redirect(f"{destination}?edit_line={line.pk}#edit-{line.pk}")
        request.session["comparison_updated"] = {"purchase": purchase.pk, "line": str(line.pk)}
        return redirect(f"{destination}?updated=1#product-{line.pk}")
    return redirect("home")


@require_POST
def compare_test(request):
    purchase = current_purchase(request, owner(request))
    if purchase is None or not purchase.address:
        request.session["demo_error"] = "Сначала сохраните список и адрес."
        return redirect("home")
    try:
        needs = parse(purchase.text)
    except ValueError:
        request.session["demo_error"] = "Проверьте сохранённый список: в нём есть ошибка."
        return redirect("home")
    return redirect("purchase_comparison", purchase_id=purchase.pk)
