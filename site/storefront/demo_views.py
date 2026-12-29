import re
from dataclasses import replace
from decimal import Decimal
from math import ceil

from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from agregatorik.stores import STORES

from .comparison_presentation import (
    _demo_baskets, _demo_common_count, _demo_fee_choices, _demo_offer_choices,
    _demo_quantities, _demo_weight_need, _test_substitute_options, render_demo,
)
from .demo import DEMO_BANANA_CHOICES, DEMO_OFFER_METADATA, example
from .services.fees import _fee_signature
from .services.quantities import quantity_increment


@require_GET
def demo(request):
    needs, lenta, vv = example()
    choices = _demo_offer_choices(request, needs)
    base_needs = needs
    original_lenta = lenta
    needs, baskets = _demo_baskets(request, needs, lenta, vv, choices)
    failed = set(request.session.get("demo_failed_stores", []))
    if request.GET.get("failure") in STORES:
        failed.add(request.GET["failure"])
        request.session["demo_failed_stores"] = sorted(failed)
    for key in failed.intersection(baskets):
        baskets[key] = replace(baskets[key], errors={i: "Демонстрационный сбой" for i in range(len(needs))})
    lenta, vv = baskets["lenta"], baskets["vv"]
    active_store = request.GET.get("substitute_store", "")
    active_position = request.GET.get("substitute_position", "")
    banana_pos = next((i for i, need in enumerate(needs) if need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г"), None)
    if request.GET.get("choose") == "bananas" and banana_pos is not None:
        active_store, active_position = "vv", str(banana_pos)
    updated_position = request.GET.get("offer_selected", "")
    if active_store not in STORES or not active_position.isdecimal() or int(active_position) >= len(needs):
        active_store, active_position = "", ""
    focus_product = str(int(updated_position) + 1) if updated_position.isdecimal() and int(updated_position) < len(needs) else ""
    if request.GET.get("focus") == "3":
        focus_product = "3"
    elif request.GET.get("choose") == "bananas" and banana_pos is not None:
        focus_product = str(banana_pos + 1)
    substitute_position = int(active_position) if active_position else (int(updated_position) if updated_position.isdecimal() and int(updated_position) < len(needs) else -1)
    demo_offer_metadata = dict(DEMO_OFFER_METADATA)
    selected_options = {store: choices[store] for store in STORES}
    return render_demo(
        request, needs, lenta, vv,
        offer_metadata=demo_offer_metadata,
        focus_product=focus_product,
        substitute_line=str(substitute_position) if substitute_position >= 0 else "",
        substitute_store=active_store,
        demo_offer_choices=selected_options, demo_baskets=baskets, demo_base_needs=base_needs, demo_original_lenta=original_lenta,
    )


@require_POST
def choose_demo_banana(request):
    choice_key = request.POST.get("offer_key", "")
    if choice_key not in DEMO_BANANA_CHOICES:
        return HttpResponse("Выберите один из предложенных вариантов.", status=400)
    request.session["demo_banana_choice"] = choice_key
    needs, _, _ = example()
    choices = _demo_offer_choices(request, needs)
    banana_pos = next(i for i, need in enumerate(needs) if need.query.casefold() == "бананы")
    choices["vv"][str(banana_pos)] = choice_key
    request.session["demo_offer_choices"] = choices
    return redirect(f"{reverse('demo')}?offer_selected={banana_pos}#product-{banana_pos + 1}")


@require_POST
def choose_demo_test_offer(request):
    needs, lenta, vv = example()
    store, position = request.POST.get("store", ""), request.POST.get("position", "")
    offer_key = request.POST.get("offer_key", "")
    undo = request.POST.get("action") == "undo"
    if store not in STORES or not position.isdecimal() or int(position) >= len(needs):
        return HttpResponse(status=400)
    pos = int(position)
    eligible = {option["key"] for option in _test_substitute_options(needs[pos], pos, store, pos == len(needs) - 1)}
    if not undo and offer_key not in eligible:
        return HttpResponse(status=400)
    choices = _demo_offer_choices(request, needs)
    current_signature = _fee_signature("Демонстрационный адрес", ";".join(need.label() for need in needs), _demo_fee_choices(choices, store, needs, _demo_quantities(request)))
    if request.POST.get("signature") != current_signature:
        return HttpResponse("Состав тестовой корзины изменился. Откройте её заново.", status=409)
    quantities = _demo_quantities(request)
    override = quantities.get(store, {}).get(position)
    if override is not None and override != 0:
        _, before = _demo_baskets(request, needs, lenta, vv, choices)
        previous = before[store].at(pos)
    else:
        previous = None
    if undo:
        choices[store].pop(position, None)
    else:
        choices[store][position] = offer_key
    if previous is not None:
        quantities[store].pop(position, None)
        _, after = _demo_baskets(request, needs, lenta, vv, choices)
        candidate = after[store].at(pos)
        if candidate and candidate.amount and previous.unit == candidate.unit:
            if candidate.weighted:
                increment = quantity_increment(candidate, store)
                quantities[store][position] = ceil(previous.amount / increment) * increment
            else:
                quantities[store][position] = max(1, ceil(previous.amount * candidate.count / candidate.amount))
        request.session["demo_quantities"] = quantities
    request.session["demo_offer_choices"] = choices
    if store == "vv" and needs[pos].query.casefold() == "бананы":
        if undo:
            request.session.pop("demo_banana_choice", None)
        else:
            request.session["demo_banana_choice"] = offer_key
    return redirect(f"{reverse('demo')}?offer_selected={pos}&offer_store={store}#product-{pos + 1}")


@require_POST
def change_demo_quantity(request):
    base, lenta, vv = example()
    position, scope = request.POST.get("position", ""), request.POST.get("store", "")
    if scope not in (*STORES, "all") or not position.isdecimal() or int(position) >= len(base):
        return HttpResponse(status=400)
    i = int(position)
    quantities = _demo_quantities(request)
    _, baskets = _demo_baskets(request, base, lenta, vv, _demo_offer_choices(request, base))
    weighted = _demo_weight_need(base[i])
    increment = 100 if weighted else 1
    if scope == "all":
        count = quantities.get("all", {}).get(position, _demo_common_count(lenta, i))
    else:
        offer = baskets[scope].at(i)
        if offer is None and position not in quantities.get(scope, {}):
            return HttpResponse(status=400)
        if offer and offer.weighted:
            increment = quantity_increment(offer, scope)
        count = (offer.amount if weighted else offer.count) if offer else 0
    step = request.POST.get("step", "")
    if step == "restore" and scope != "all":
        quantities.get(scope, {}).pop(position, None)
    else:
        value = request.POST.get("quantity", "")
        if step == "remove" and scope != "all":
            count = 0
        elif step in ("1", "-1"):
            count = max(increment, count + int(step) * increment)
        elif weighted and re.fullmatch(r"[0-9]{1,2}(?:[.,][0-9]{1,3})?", value):
            count = int(Decimal(value.replace(",", ".")) * 1000)
            count = max(increment, ceil(count / increment) * increment)
        elif not weighted and value.isdecimal() and 1 <= int(value) <= 99:
            count = int(value)
        else:
            return HttpResponse("Укажите допустимое количество.", status=400)
        if count > (99000 if weighted else 99):
            return HttpResponse("Количество превышает допустимый предел.", status=400)
        quantities.setdefault(scope, {})[position] = count
        if scope == "all":
            for key in STORES:
                quantities.get(key, {}).pop(position, None)
    request.session["demo_quantities"] = quantities
    return redirect(f"{reverse('demo')}?offer_selected={i}&offer_store={scope}#product-{i + 1}")


@require_POST
def refresh_demo_store(request):
    key = request.POST.get("store", "")
    if key not in (*STORES, "all"):
        return HttpResponse(status=400)
    failed = set(request.session.get("demo_failed_stores", []))
    request.session["demo_failed_stores"] = [] if key == "all" else sorted(failed - {key})
    return redirect(reverse("demo"))
