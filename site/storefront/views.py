import uuid
import hashlib
import secrets
import json
import re
from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from difflib import SequenceMatcher
from itertools import combinations
from math import ceil
from django.conf import settings
from django.core.cache import cache
from django.core import signing
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from agregatorik.model import Basket, Offer, parse, split_list, rub, size
from agregatorik.stores import AddressError, LENTA, VV, STORES, LIVE_STORE_IDS, StoreError, search_moscow_addresses, search_moscow_houses, search_moscow_streets, validate_moscow_address, store_spec
from .catalog import CATEGORIES, catalog_offer, catalog_pack_line, demo_catalog_photo, store_catalogs
from .demo import DEMO_BANANA_CHOICES, DEMO_OFFER_METADATA, example, for_list, x5_examples
from .models import AccountOwner, Purchase, PurchaseConflict, PurchaseLine, PurchaseOfferChoice, PurchaseStoreSearch
from .services.live_search import (
    PIN_UNVERIFIED, LentaAddressError, live_product_photo, search_guest_pyaterochka,
    search_live_comparison, search_public_lenta, search_public_vkusvill, search_store,
)
from .services.quantities import DEMO_BASE, common_quantity_basis, common_quantity_count, effective_needs, extra_need, included_basket, pin_target_key, quantity_control, quantity_increment, removal_key, replacement_need, stored_extras
from .services.store_searches import (
    StaleStoreSearch, begin_store_search, choose_store_offer, finish_store_search,
    read_store_search, read_store_search_status,
)


def _fee_key(purchase, store, live=False):
    return f"delivery_fees:{'demo' if purchase is None else purchase.pk}:{store}" + (":live" if live else "")


def _fresh_live_snapshot(current_owner, purchase, store):
    snapshot = read_store_search(owner_id=current_owner, purchase_id=purchase.pk, store=store)
    if (snapshot and snapshot.ticket.revision == purchase.revision and not snapshot.is_stale
            and snapshot.last_success_at >= timezone.now() - timedelta(minutes=15)):
        return snapshot
    return None


def _live_fee_choices(snapshot):
    return {"search": str(snapshot.ticket.request_id), "choices": snapshot.basket.picks, **({"extras": {str(i): [asdict(item) for item in items] for i, items in snapshot.basket.extras.items()}} if snapshot.basket.extras else {})} if snapshot else {}


def _saved_test_fee_choices(purchase, store):
    choices = {str(line_id): key for line_id, key in PurchaseOfferChoice.objects.filter(
        line__purchase=purchase, revision=purchase.revision, store=store,
    ).values_list("line_id", "offer_key")}
    for line_id, quantities in purchase.lines.values_list("pk", "quantities"):
        if store in quantities:
            choices[f"quantity:{line_id}"] = quantities[store]
        if quantities.get(removal_key(store)):
            choices[f"removed:{line_id}"] = True
    return choices


def _fee_signature(address, text, choices):
    raw = json.dumps([address, text, choices], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _fee_amount(value):
    value = value.strip()
    if not value:
        return None
    if len(value) > 16 or not re.fullmatch(r"\d+(?:[.,]\d{1,2})?", value):
        raise ValueError
    amount = Decimal(value.replace(',', '.'))
    if amount < 0:
        raise ValueError
    return int(amount * 100)


def _cashback_conditions(values):
    card, percent = values
    card = card.strip()
    rate = _fee_amount(percent)
    if len(card) > 60 or (rate is not None and rate > 10000):
        raise ValueError
    return {"card": card, "rate": rate}


def _cashback_review(conditions, total):
    rate = conditions.get("rate")
    result = {"card": conditions.get("card", ""),
              "rate": rub(rate).removesuffix(" ₽") if rate is not None else "",
              "return": None, "net": None, "estimated": False}
    if total is None or rate is None:
        return result
    amount = int((Decimal(total) * rate / 10000).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    result.update({"return": rub(amount), "net": rub(total - amount), "estimated": amount > 0})
    return result


@require_POST
def delivery_fees(request, purchase_id=None):
    live = purchase_id is not None and request.POST.get("live") == "1"
    if purchase_id is None:
        demo_needs, _, _ = example()
        address, text = "Демонстрационный адрес", ";".join(need.label() for need in demo_needs)
        store = request.POST.get("store", "")
        choices = _demo_fee_choices(_demo_offer_choices(request, demo_needs), store, demo_needs, _demo_quantities(request))
        destination = reverse("demo")
    else:
        purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
        store = request.POST.get("store", "")
        revision = request.POST.get("revision", "")
        if not revision.isdecimal() or int(revision) != purchase.revision:
            return HttpResponse("Список или адрес изменился. Обновите сравнение.", status=409)
        address, text = purchase.address, purchase.text
        choices = _saved_test_fee_choices(purchase, store) if store in ("lenta", "vv") and not live else {}
        destination = reverse("purchase_comparison", kwargs={"purchase_id": purchase.pk})
    if store not in (STORES if purchase_id is None else LIVE_STORE_IDS):
        return HttpResponse(status=400)
    if live:
        snapshot = _fresh_live_snapshot(owner(request), purchase, store)
        if snapshot is None:
            return HttpResponse("Обновите живую выдачу перед сверкой тарифа.", status=409)
        choices = _live_fee_choices(snapshot)
    signature = _fee_signature(address, text, choices)
    if request.POST.get("signature") != signature:
        return HttpResponse("Список, адрес или выбранные товары изменились. Обновите сравнение.", status=409)
    side = _demo_side(store)
    values = request.POST.getlist("fee")
    if len(values) != 3:
        return HttpResponse(status=400)
    cashback_fields = ("cashback_card", "cashback_rate")
    cashback_values = [request.POST.get(field, "") for field in cashback_fields] if any(field in request.POST for field in cashback_fields) else None
    cashback = None
    try:
        fees = [_fee_amount(value) for value in values]
        error = ""
    except (ValueError, ArithmeticError):
        fees, error = None, "Введите неотрицательные суммы не более чем с двумя знаками после запятой. Пустое поле означает неизвестную сумму."
    if not error and cashback_values is not None:
        try:
            cashback = _cashback_conditions(cashback_values)
        except (ValueError, ArithmeticError):
            error = "Укажите ставку кешбэка от 0 до 100% и название карты до 60 символов."
    key = _fee_key(None if purchase_id is None else purchase, store, live)
    if error:
        request.session[key + ":feedback"] = {"values": values, "error": error, "cashback_values": cashback_values}
    else:
        prior = request.session.get(key, {})
        version = prior.get("version") if prior.get("fees") == fees and prior.get("signature") == signature else None
        cashback = prior.get("cashback", {}) if cashback is None else cashback
        request.session[key] = {"fees": fees, "signature": signature, "needs_review": False,
                                "version": version or uuid.uuid4().hex, "cashback": cashback}
        if cashback.get("card"):
            names = request.session.get("cashback_cards", [])
            request.session["cashback_cards"] = [cashback["card"], *[name for name in names if name != cashback["card"]]][:10]
        request.session.pop(key + ":feedback", None)
    return redirect(f"{destination}?{'live=1&' if live else ''}fees_{'error' if error else 'saved'}={side}#fees-result-{side}")


def owner(request):
    if request.user.is_authenticated:
        return str(AccountOwner.objects.get_or_create(user=request.user)[0].owner_id)
    if "site_owner" not in request.session:
        request.session["site_owner"] = str(uuid.uuid4())
    return request.session["site_owner"]


def _test_substitute(need, key, position, store):
    if key == "test-bread":
        return {"name": "Вымышленное тестовое предложение «Хлеб»", "cost": 26000, "packaging": "1 уп"}
    if key in ("banana-a", "banana-b") and need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г":
        option = DEMO_BANANA_CHOICES[key]
        return {"name": option["name"], "cost": option["cost"], "packaging": option["packaging"]}
    if key not in tuple(f"test-sub-{i}" for i in range(6)):
        return None
    if key in ("test-sub-0", "test-sub-1") and need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г" and store == "vv":
        return _test_substitute(need, ("banana-a", "banana-b")[int(key[-1])], position, store)
    from agregatorik.model import size
    pack = size(need.amount, need.unit)
    index = int(key.removeprefix("test-sub-"))
    suffix = chr(ord("А") + index)
    price = (18000 + position * 7000) + (0, 4000, 7500, 10000, 12500, 15000)[index]
    return {"name": f"{need.query.capitalize()} · вариант {suffix}", "cost": price, "packaging": pack}


def _test_substitute_options(need, position, store="vv", bread_eligible=False, current_cost=None, quantity_factor=1):
    keys = ("banana-a", "banana-b", "test-sub-2", "test-sub-3", "test-sub-4", "test-sub-5") if store == "vv" and need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г" else tuple(f"test-sub-{i}" for i in range(6))
    result = []
    if store == "vv" and bread_eligible and need.query.casefold() == "хлеб" and need.amount == 1 and need.unit == "уп":
        option = _test_substitute(need, "test-bread", position, store)
        result.append({"key": "test-bread", **option, "price": rub(option["cost"])})
    for key in keys:
        option = _test_substitute(need, key, position, store)
        result.append({"key": key, **option, "price": rub(option["cost"])})
    if quantity_factor != 1:
        for option in result:
            option["cost"] = int((Decimal(option["cost"]) * Decimal(str(quantity_factor))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            option["price"] = rub(option["cost"])
            option["packaging"] = f"{option['packaging']} × {quantity_factor}"
    if current_cost is not None:
        for option in result:
            delta = option["cost"] - current_cost
            option["price_difference"] = rub(abs(delta))
            option["price_direction"] = 'up' if delta > 0 else ('down' if delta < 0 else 'equal')
            option["price_difference_description"] = (f"на {rub(abs(delta))} {'дороже' if delta > 0 else 'дешевле'}"
                                                       if delta else "та же цена")
    return result


def _demo_offer_choices(request, needs):
    saved = request.session.get("demo_offer_choices", {})
    choices = {store: dict(saved.get(store, {})) for store in STORES} if isinstance(saved, dict) else {store: {} for store in STORES}
    banana_pos = next((i for i, need in enumerate(needs) if need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г"), None)
    legacy_key = request.session.get("demo_banana_choice", "")
    if banana_pos is not None and legacy_key in DEMO_BANANA_CHOICES:
        choices["vv"].setdefault(str(banana_pos), legacy_key)
    cleaned = {store: {} for store in STORES}
    for store in cleaned:
        for position, key in choices[store].items():
            if str(position).isdecimal() and int(position) < len(needs):
                pos = int(position)
                eligible = {item["key"] for item in _test_substitute_options(needs[pos], pos, store, pos == len(needs) - 1)}
                if key in eligible:
                    cleaned[store][str(pos)] = key
    if cleaned != saved:
        request.session["demo_offer_choices"] = cleaned
    return cleaned


def _demo_fee_choices(choices, store, needs, quantities=None):
    banana_pos = next((i for i, need in enumerate(needs) if need.query.casefold() == "бананы" and need.amount == 1000 and need.unit == "г"), None)
    banana_key = choices.get("vv", {}).get(str(banana_pos), "") if banana_pos is not None else ""
    result = {"demo": banana_key if store == "vv" else ""}
    result.update({position: key for position, key in choices.get(store, {}).items()
                   if not (store == "vv" and banana_pos is not None and position == str(banana_pos))})
    for scope in ("all", store):
        for position, quantity in (quantities or {}).get(scope, {}).items():
            result[f"quantity:{scope}:{position}"] = quantity
    return result


def _demo_quantities(request):
    return request.session.get("demo_quantities", {})


def _demo_baskets(request, needs, lenta, vv, choices):
    quantities = _demo_quantities(request)
    factors = quantities.get("all", {})
    requested = []
    for i, need in enumerate(needs):
        base_count = _demo_common_count(lenta, i)
        target = factors.get(str(i), base_count)
        amount = target if _demo_weight_need(need) else round(need.amount * target / base_count)
        requested.append(replace(need, amount=amount))
    baskets = {"lenta": lenta, "vv": vv, **x5_examples(needs)}
    for key, basket in baskets.items():
        basket = _apply_demo_offer_choices(basket, needs, key, choices)
        rows = [list(row) for row in basket.choices]
        picks = dict(basket.picks)
        for i, row in enumerate(rows):
            if not row:
                continue
            offer = row[0]
            factor = requested[i].amount / needs[i].amount
            override = quantities.get(key, {}).get(str(i))
            if offer.weighted:
                step = quantity_increment(offer, key)
                amount = override if override is not None else (offer.amount if factor == 1 else ceil(requested[i].amount / step) * step)
                count = amount / 1000
            else:
                count = override if override is not None else (offer.count if factor == 1 else max(1, ceil(offer.count * factor)))
                amount = round(offer.amount * count / offer.count) if offer.count else offer.amount
            if count == 0:
                picks[i] = None
                continue
            if count != offer.count and offer.count:
                ratio = Decimal(str(count)) / Decimal(str(offer.count))
                cost = (Decimal(offer.regular_unit_cost) * Decimal(str(count)) if offer.weighted and offer.regular_unit_cost is not None
                        else Decimal(offer.cost) * ratio if offer.cost is not None else None)
                row[0] = replace(offer, count=count, amount=amount,
                                 cost=int(cost.quantize(Decimal("1"), rounding=ROUND_HALF_UP)) if cost is not None else None)
        baskets[key] = replace(basket, needs=requested, choices=rows, picks=picks)
    return requested, baskets


def _demo_weight_need(need):
    return need.query.casefold() == "бананы" and need.unit == "г"


def _demo_common_count(basket, index):
    if _demo_weight_need(basket.needs[index]):
        return basket.needs[index].amount
    offer = basket.at(index)
    return int(offer.count) if offer and not offer.weighted and offer.count >= 1 else 1


def _demo_side(store):
    return {"lenta": "left", "vv": "right"}.get(store, store)


def _apply_demo_offer_choices(basket, needs, store, choices):
    rows = [list(row) for row in basket.choices]
    picks = dict(basket.picks)
    errors = dict(basket.errors)
    for position, key in choices.get(store, {}).items():
        pos = int(position)
        option = _test_substitute(needs[pos], key, pos, store)
        if not option:
            continue
        need = needs[pos]
        weighted = _demo_weight_need(need)
        rows[pos] = [Offer(91000 + pos, option["name"], need.amount / 1000 if weighted else 1,
                           option["cost"], need.amount, need.unit, None, weighted=weighted,
                           sale_step=.1 if weighted else None)]
        picks[pos] = 0
        errors.pop(pos, None)
    return Basket(basket.store, needs, rows, errors=errors, fees=basket.fees, picks=picks)


def current_purchase(request, current_owner):
    purchases = Purchase.objects.filter(owner=current_owner)
    selected = request.session.get("site_purchase")
    if selected is not None:
        return purchases.filter(pk=selected).first()
    return purchases.first()


def sync_lines(purchase, *, retain_all_choices=False):
    """Match exact rows in order, then pair remaining edited rows in place."""
    old = list(purchase.lines.all())
    new = split_list(purchase.text)
    by_new = {}
    unchanged = set()
    live_quantity_edits = set()
    old_by_text, new_by_text = {}, {}
    for item in old:
        old_by_text.setdefault(item.text, []).append(item)
    for index, text in enumerate(new):
        new_by_text.setdefault(text, []).append(index)
    for text, old_matches in old_by_text.items():
        new_matches = new_by_text.get(text, [])
        count = min(len(old_matches), len(new_matches))
        if not count:
            continue
        old_options = [old_matches] if len(old_matches) <= len(new_matches) else combinations(old_matches, count)
        new_options = [new_matches] if len(new_matches) <= len(old_matches) else combinations(new_matches, count)
        best_cost, best_pairs = None, None
        for selected_old in old_options:
            for selected_new in new_options:
                pairs = list(zip(selected_old, selected_new))
                cost = sum(abs(item.position - index) for item, index in pairs)
                if best_cost is None or cost < best_cost:
                    best_cost, best_pairs = cost, pairs
        for item, index in best_pairs:
            by_new[index] = item
            unchanged.add(item.pk)

    remaining_old = [item for item in old if item.pk not in unchanged]
    remaining_new = [(index, text) for index, text in enumerate(new) if index not in by_new]
    matcher = SequenceMatcher(a=[item.text for item in remaining_old],
                              b=[text for _, text in remaining_new], autojunk=False)
    for tag, a, b, c, d in matcher.get_opcodes():
        if tag != "replace":
            continue
        for offset in range(min(b - a, d - c)):
            item = remaining_old[a + offset]
            new_index, text = remaining_new[c + offset]
            if item.text != text:
                # A quantity edit keeps the current article, but resets
                # store-specific quantity overrides from the previous request.
                home_packs = item.quantities.get("home_catalog_packs")
                item.quantities = {}
                if _catalog_live_pack(text, item.text):
                    live_quantity_edits.add(item.pk)
                    if home_packs:
                        item.quantities["home_catalog_packs"] = home_packs
            by_new[new_index] = item

    retained = {item.pk for item in by_new.values()}
    result = []
    for position, text in enumerate(new):
        item = by_new.get(position) or PurchaseLine(purchase=purchase, text=text)
        item.text = text
        item.position = position
        item.save()
        retained.add(item.pk)
        result.append(item)
    purchase.lines.exclude(pk__in=retained).delete()
    choices = PurchaseOfferChoice.objects.filter(line_id__in=unchanged, revision=purchase.revision - 1)
    if not retain_all_choices:
        choices = choices.filter(Q(offer_key__startswith="catalog-") | Q(store__in=PurchaseOfferChoice.LIVE_STORES.values()))
    choices.update(revision=purchase.revision)
    if live_quantity_edits:
        PurchaseOfferChoice.objects.filter(
            line_id__in=live_quantity_edits, revision=purchase.revision - 1,
            store__in=PurchaseOfferChoice.LIVE_STORES.values(),
        ).update(revision=purchase.revision)
    return result


def _catalog_selections(values, lines):
    for value in values[:30]:
        position, _, selection = value.partition(":")
        store, _, key = selection.partition(":")
        key, _, pack_line = key.partition(":")
        key, _, expected = key.partition("@")
        if not re.fullmatch(r"[0-9]{1,2}", position) or not store or not key:
            continue
        index = int(position)
        if index < len(lines):
            yield index, store, key, pack_line, expected


def _catalog_live_pack(line, pack_line):
    if not pack_line or len(pack_line) > 160:
        return ""
    try:
        need, = parse(line)
        pack, = parse(pack_line)
    except ValueError:
        return ""
    if (need.query, need.unit) == (pack.query, pack.unit):
        return pack_line
    return ""


def save_catalog_choices(values, purchase, lines):
    for index, store, key, pack_line, expected in _catalog_selections(values, lines):
        line = lines[index]
        if store in PurchaseOfferChoice.LIVE_STORES and re.fullmatch(r"live-[1-9][0-9]{0,17}", key):
            store = PurchaseOfferChoice.LIVE_STORES[store]
            current = PurchaseOfferChoice.objects.filter(
                line=line, store=store, revision=purchase.revision,
            ).values_list("offer_key", flat=True).first() or ""
            # A re-posted choice can keep its own article. Only an explicit
            # selection that saw the current article may replace it.
            if current != key and current != ("" if expected == "none" else expected):
                continue
            # The original package is a Home UI hint. Live comparison verifies the
            # selected article and obtains its real package from the retailer.
            if pack_line := _catalog_live_pack(line.text, pack_line):
                hints = line.quantities.setdefault("home_catalog_packs", {})
                if hints.get(store) != [key, pack_line]:
                    hints[store] = [key, pack_line]
                    line.save(update_fields=["quantities"])
        elif catalog_offer(store, key, line.text, quantity_changed=True) is None:
            continue
        PurchaseOfferChoice.objects.update_or_create(
            line=line, store=store,
            defaults={"offer_key": key, "revision": purchase.revision},
        )


def redirect_to_purchase_comparison(purchase):
    destination = reverse("purchase_comparison", args=[purchase.pk])
    return redirect(f"{destination}?live=1")


def _address_problem(address):
    try:
        validate_moscow_address(address)
    except AddressError as exc:
        return str(exc)
    return ""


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
        address_error = _address_problem(address)
    if list_error or errors or address_error:
        return [], errors, list_error, address_error
    # Per product validation above handles line errors and split_list gives the
    # same product boundaries as parse. Parse the entire list only once.
    return parse(text), [], "", ""



@require_GET
def health(request):
    return HttpResponse("ok", content_type="text/plain")


def save_address_book(request, account, addresses, primary):
    if account is None:
        request.session["site_addresses"] = addresses
        request.session["site_primary_address"] = primary
        return True
    return AccountOwner.objects.filter(pk=account.pk, addresses=account.addresses,
                                       primary_address=account.primary_address).update(
        addresses=addresses, primary_address=primary,
    ) == 1


@require_POST
def address_search(request):
    try:
        if request.POST.get("street"):
            return JsonResponse({"addresses": search_moscow_houses(request.POST["street"])})
        value = request.POST.get("address", "")
        try:
            addresses = search_moscow_addresses(value)
        except AddressError:
            return JsonResponse({"addresses": [], "streets": search_moscow_streets(value)})
    except AddressError as exc:
        return JsonResponse({"error": str(exc)}, status=422)
    except StoreError:
        message = ("Не удалось загрузить дома. Укажите номер дома вручную или повторите поиск."
                   if request.POST.get("street") else "Не удалось найти адрес. Повторите поиск.")
        return JsonResponse({"error": message}, status=502)
    return JsonResponse({"addresses": addresses})


@require_POST
def public_catalog_search(request, store):
    query = " ".join(request.POST.get("q", "").split())
    if not query or len(query) > 160:
        return JsonResponse({"error": "Введите запрос до 160 символов."}, status=400)

    purchase_id = request.POST.get("purchase_id", "")
    revision = request.POST.get("revision", "")
    if purchase_id or revision:
        if any(not value.isascii() or not value.isdecimal() or len(value) > 18
               for value in (purchase_id, revision)):
            return JsonResponse({"error": "Некорректная версия списка."}, status=400)
        purchase_version = Purchase.objects.filter(pk=int(purchase_id), owner=owner(request),
                                                   revision=int(revision))
        if not purchase_version.exists():
            return JsonResponse({"error": "Список изменился."}, status=409)
    else:
        purchase_version = None

    address = " ".join(request.POST.get("address", "").split()) if store == "lenta" else ""
    if store == "lenta" and (not address or len(address) > 200):
        return JsonResponse({"error": "Укажите московский адрес доставки в списке."}, status=422)
    try:
        result = search_public_lenta(query, address) if store == "lenta" else {"items": search_public_vkusvill(query)}
    except LentaAddressError:
        return JsonResponse({"error": "Лента не подтвердила магазин по этому адресу."}, status=422)
    except StoreError:
        return JsonResponse({"error": "Не удалось загрузить каталог."}, status=502)
    if purchase_version is not None and not purchase_version.exists():
        return JsonResponse({"error": "Список изменился."}, status=409)
    return JsonResponse(result)


@never_cache
def home(request):
    current_owner = owner(request)
    account = AccountOwner.objects.get(user=request.user) if request.user.is_authenticated else None
    requested_purchase_id = request.GET.get("purchase_id", "")
    if requested_purchase_id:
        if not requested_purchase_id.isdecimal():
            return HttpResponse(status=404)
        purchase = get_object_or_404(Purchase, pk=int(requested_purchase_id), owner=current_owner)
    else:
        purchase = current_purchase(request, current_owner)
    error, needs = "", []
    line_errors, list_error, address_error = [], "", ""
    if request.method == "GET" and purchase and request.GET.get("saved_invalid") == "1":
        needs, line_errors, list_error, address_error = validate_purchase_input(purchase.address, purchase.text)
        error = list_error or ("Проверьте название и количество в отмеченных строках." if line_errors else "")
    if request.method == "GET" and purchase and request.GET.get("invalid_conflict_address") == "1":
        error = "Уточните адрес в поле черновика и повторите восстановление."
    form_text = purchase.text if purchase else ""
    form_address = purchase.address if purchase else ""
    address_book = [entry.copy() for entry in account.addresses] if account else request.session.get("site_addresses", [])
    address_book_error = ""
    address_form_label = "Дом"
    address_form_new = ""
    form_catalog_choices = []
    draft_id = request.GET.get("address_draft", "")
    if request.method == "GET" and purchase and re.fullmatch("[0-9a-f]{32}", draft_id):
        key = f"address_draft:{current_owner}:{purchase.pk}:{draft_id}"
        draft = cache.get(key)
        if draft and cache.delete(key):
            if purchase.revision != draft.get("revision"):
                conflict = PurchaseConflict.objects.create(
                    purchase=purchase, address=draft.get("address", ""), text=draft.get("text", ""),
                    base_revision=draft.get("revision"), catalog_choices=draft.get("catalog_choices", []),
                )
                return redirect(f"{reverse('home')}?purchase_id={purchase.pk}&conflict={conflict.pk}#conflicts")
            form_text, form_address = draft.get("text", ""), draft.get("address", "")
            address_book_error = draft.get("error", "")
            address_form_label = draft.get("label", "Дом")
            address_form_new = draft.get("new", "")
            form_catalog_choices = draft.get("catalog_choices", [])
    primary_address = account.primary_address if account else request.session.get("site_primary_address", "")
    address_draft = False
    if request.method == "POST":
        action = request.POST.get("intent", "")
        selected_address = request.POST.get("select_address", "")
        primary_choice = request.POST.get("set_primary", "")
        if selected_address:
            action = "select_address"
        elif primary_choice:
            action = "set_primary"
        renamed_address = request.POST.get("rename_address", "")
        deleted_address = request.POST.get("delete_address", "")
        if renamed_address:
            action = "rename_address"
        elif deleted_address:
            action = "delete_address"
        if action in ("save_address", "select_address", "set_primary", "rename_address", "delete_address"):
            text = request.POST.get("text", "")[:4000]
            current_address = request.POST.get("address", "")[:200].strip()
            address_book_changed = False
            if action == "save_address":
                new_address = request.POST.get("new_address", "")[:200].strip()
                label = request.POST.get("label", "")[:40].strip() or new_address or "Адрес"
                duplicate = any(x.get("address", "").casefold() == new_address.casefold() for x in address_book)
                new_address_error = _address_problem(new_address) if new_address else ""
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
                chosen = selected_address or request.POST.get("chosen_address", "")
                if any(x.get("address") == chosen for x in address_book):
                    current_address = chosen
            elif action == "set_primary":
                chosen = primary_choice or request.POST.get("chosen_address", "")
                if any(x.get("address") == chosen for x in address_book):
                    primary_address = chosen
                    address_book_changed = True
            elif action == "rename_address":
                for item in address_book:
                    if item.get("address") == renamed_address:
                        item["label"] = request.POST.get(f"rename_label_{renamed_address}", "").strip()[:40] or item["address"]
                        address_book_changed = True
                        break
            elif action == "delete_address":
                address_book = [item for item in address_book if item.get("address") != deleted_address]
                if primary_address == deleted_address:
                    primary_address = ""
                address_book_changed = True
            if address_book_changed and not save_address_book(request, account, address_book, primary_address):
                address_book_error = "Адресная книга изменилась в другой вкладке. Проверьте её и повторите действие."
            address_draft = bool(address_book_error) or action in ("set_primary", "rename_address", "delete_address")
            purchase_id = request.POST.get("purchase_id", "")
            if address_draft and not purchase_id:
                # The first draft has no ID yet. Return it to the submitting tab
                # directly, even if another tab has since saved a purchase.
                purchase = None
                form_text, form_address = text, current_address
                if address_book_error:
                    address_form_label = request.POST.get("label", "Дом")
                    address_form_new = request.POST.get("new_address", "")
                form_catalog_choices = request.POST.getlist("catalog_choice")[:30]
            elif address_draft:
                if not re.fullmatch("[0-9]{1,18}", purchase_id):
                    raise Http404
                try:
                    revision = int(request.POST.get("revision", ""))
                except ValueError:
                    revision = None
                # Each redirect consumes its own copy, even for two tabs on the same purchase.
                draft_id = uuid.uuid4().hex
                cache.set(f"address_draft:{current_owner}:{purchase_id}:{draft_id}", {
                    "revision": revision,
                    "text": text, "address": current_address, "error": address_book_error,
                    "label": request.POST.get("label", "Дом") if address_book_error else "Дом",
                    "new": request.POST.get("new_address", "") if address_book_error else "",
                    "catalog_choices": request.POST.getlist("catalog_choice")[:30],
                }, timeout=300)
                return redirect(f"{reverse('home')}?purchase_id={purchase_id}&address_draft={draft_id}")
    if request.method == "POST" and not address_draft:
        posted_id = request.POST.get("purchase_id", "")
        if action in ("resolve_conflict", "discard_conflict"):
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
            if _address_problem(proposed_address) and not _address_problem(purchase.address):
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
                needs, line_errors, list_error, address_error = validate_purchase_input(purchase.address, purchase.text)
                if address_error or line_errors or list_error:
                    error = address_error or list_error or "Исправьте отмеченные строки списка."
                if request.POST.get("after_resolve") == "compare" and not error:
                    return redirect_to_purchase_comparison(purchase)
                if error:
                    return redirect(f"{reverse('home')}?purchase_id={purchase.pk}&saved_invalid=1#result")
                return redirect(f"{reverse('home')}?purchase_id={purchase.pk}#result")
            # The draft row is deliberately retained. The next GET shows the
            # latest saved values and this draft so the user can confirm again.
            return redirect(f"{reverse('home')}?purchase_id={purchase.pk}&conflict={draft.pk}#conflicts")

        form_address = request.POST.get("address", "")[:200]
        form_text = request.POST.get("text", "")[:4000]
        if action in ("select_address", "save_address"):
            form_address = current_address
            form_text = request.POST.get("text", "")[:4000]
        elif action == "set_primary":
            form_address = request.POST.get("address", "")[:200]
            form_text = request.POST.get("text", "")[:4000]
        elif action == "" and form_address == "" and primary_address and not _address_problem(primary_address):
            # An explicitly empty ordinary editor uses the selected default address.
            form_address = primary_address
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
                               and _address_problem(form_address)
                               and not _address_problem(purchase.address))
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
                conflict_draft = PurchaseConflict.objects.create(
                    purchase=purchase, address=form_address, text=form_text,
                    base_revision=expected_revision, catalog_choices=request.POST.getlist("catalog_choice")[:30],
                )
                return redirect(f"{reverse('home')}?purchase_id={purchase.pk}&conflict={conflict_draft.pk}#conflicts")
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
    pending_conflicts = list(purchase.conflicts.all()) if purchase else []
    notice_id = ""
    requested_conflict = request.GET.get("conflict", "")
    if pending_conflicts and requested_conflict:
        try:
            requested_conflict = str(uuid.UUID(requested_conflict))
        except (ValueError, AttributeError):
            requested_conflict = ""
        if any(str(item.pk) == requested_conflict for item in pending_conflicts):
            notice_id = requested_conflict
    for draft in pending_conflicts:
        draft.is_notice = str(draft.pk) == notice_id
        draft.version_moved = draft.base_revision is None or draft.base_revision != purchase.revision
        draft.address_error = ("Укажите адрес доставки." if not draft.address.strip() else _address_problem(draft.address))
    sample_needs, sample_lenta, sample_vv = example()
    sample_baskets = {"lenta": sample_lenta, "vv": sample_vv, **x5_examples(sample_needs)}
    sample = {
        "text": "\n".join(f"{need.query.capitalize()} {size(need.amount, need.unit)}" for need in sample_needs),
        "count": len(sample_needs),
        "stores": [
            {"name": STORES[key].label, "sum": rub(basket.subtotal),
             "found": sum(basket.at(i) is not None for i in range(len(sample_needs))),
             "missing": ", ".join(need.query for i, need in enumerate(sample_needs) if basket.at(i) is None)}
            for key, basket in sample_baskets.items()
        ],
    }
    effective_address = form_address or primary_address
    saved_address = next((item for item in address_book if item.get("address", "").casefold() == effective_address.strip().casefold()), None)
    address_label = saved_address.get("label", "").strip() if saved_address else ""
    if saved_address and (not address_label or address_label.casefold() == "адрес"):
        address_label = effective_address
    address_label = address_label or "Адрес"
    entries = split_list(form_text)
    read_saved_choices = not form_catalog_choices and purchase is not None and form_text == purchase.text
    if read_saved_choices:
        live_stores = {value: key for key, value in PurchaseOfferChoice.LIVE_STORES.items()}
        saved = PurchaseOfferChoice.objects.filter(line__purchase=purchase, revision=purchase.revision).select_related("line")
        for choice in saved:
            key, store, line = choice.offer_key, choice.store, choice.line
            if not (key.startswith("catalog-") or store in live_stores and key.startswith("live-")):
                continue
            pack_hint = line.quantities.get("home_catalog_packs", {}).get(store)
            pack_line = pack_hint[1] if pack_hint and pack_hint[0] == key else ""
            form_catalog_choices.append(f"{line.position}:{live_stores.get(store, store)}:{key}:{pack_line}")
    form_catalog_choices = [
        {"value": f"{index}:{store}:{key}", "line": entries[index], "expected": expected,
         "saved_live": read_saved_choices and key.startswith("live-"),
         "pack": (_catalog_live_pack(entries[index], pack_line) if key.startswith("live-")
                  else catalog_pack_line(store, key))}
        for index, store, key, pack_line, expected in _catalog_selections(form_catalog_choices, entries)
    ]
    return render(request, "storefront/home.html", {"sample": sample, "purchase": purchase, "error": error, "needs": needs, "previous": previous, "demo_error": demo_error, "line_rows": line_rows, "snapshot": hashlib.sha256(purchase.text.encode()).hexdigest() if purchase else "", "line_general_error": line_feedback.get("general", ""), "form_text": form_text, "form_address": effective_address, "form_catalog_choices": form_catalog_choices, "header_address_label": address_label, "pending_conflicts": pending_conflicts, "conflict_notice_id": notice_id, "list_line_errors": line_errors, "list_error": list_error, "address_error": address_error, "address_book": address_book, "primary_address": primary_address, "address_book_error": address_book_error, "address_form_label": address_form_label, "address_form_new": address_form_new, "store_catalogs": store_catalogs(), "catalog_categories": CATEGORIES})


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


@require_GET
@never_cache
def purchase_comparison(request, purchase_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    requested_revision = request.GET.get("refresh_revision")
    if requested_revision is not None:
        try:
            requested_revision = int(requested_revision)
        except ValueError:
            return HttpResponse(status=400)
        if requested_revision != purchase.revision:
            return HttpResponse("Список изменился. Откройте актуальную покупку и сравните её снова.", status=409)
    request.session["site_purchase"] = purchase.pk
    if not purchase.address.strip():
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
    if request.GET.get("live") == "1":
        live_stores = {}
        baskets = []
        current_owner = owner(request)
        for store, label in (("lenta", LENTA), ("vv", VV)):
            snapshot = _fresh_live_snapshot(current_owner, purchase, store)
            status = read_store_search_status(owner_id=current_owner, purchase_id=purchase.pk, store=store)
            state = "ready" if snapshot else status.status if status else "idle"
            if not snapshot and state == "ready":
                state = "expired"
            live_stores[store] = {"snapshot": snapshot, "status": state}
            if snapshot:
                baskets.append(replace(snapshot.basket, store=label))
            else:
                baskets.append(Basket(label, needs, [[] for _ in needs]))
        return render_demo(request, needs, *baskets, purchase=purchase, line_ids=line_ids,
                           edit_available=bool(line_ids), offer_revision=purchase.revision, live_stores=live_stores)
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
    updated_kind = ""
    pending_update = request.session.pop("comparison_updated", None) if request.GET.get("updated") == "1" else None
    if (type(pending_update) is dict and pending_update.get("purchase") == purchase.pk
            and isinstance(pending_update.get("line"), str)
            and pending_update["line"] in line_ids):
        updated_line = pending_update["line"]
        updated_kind = pending_update.get("kind", "edit")
    _, lenta, vv = for_list(needs)
    lines_by_position = {line.position: line for line in lines}
    choices_by_position = {}
    for pos, line in lines_by_position.items():
        for choice in line.offer_choices.filter(revision=purchase.revision, store__in=("lenta", "vv")):
            choices_by_position[(pos, choice.store)] = choice.offer_key
    alternative_rows = {}
    active_store = request.GET.get("store", "")
    active_line = request.GET.get("substitute", "")
    if active_store not in ("vv", "lenta") or active_line not in line_ids:
        active_store = active_line = ""
    from agregatorik.model import Offer
    baskets = {"vv": vv, "lenta": lenta}
    for pos, line in lines_by_position.items():
        for store in ("lenta", "vv"):
            key = choices_by_position.get((pos, store))
            if not key:
                if (pos == len(needs) - 1 and store == "vv" and needs[pos].query.casefold() == "хлеб"
                        and needs[pos].amount == 1 and needs[pos].unit == "уп"):
                    alternative_rows[(pos, store)] = {"key": "test-bread", "name": "Вымышленное тестовое предложение «Хлеб»", "price": rub(26000), "packaging": "1 уп"}
                continue
            offer = catalog_offer(store, key, line.text, quantity_changed=True)
            if offer is None:
                quantities = line.quantities
                original = quantities.get(DEMO_BASE)
                base_need = (replace(needs[pos], amount=original[0], unit=original[1])
                             if original and original[1] == needs[pos].unit else needs[pos])
                option = _test_substitute(base_need, key, pos, store)
                if option:
                    count = common_quantity_count(needs[pos], common_quantity_basis(needs[pos], quantities))
                    original_count = common_quantity_count(base_need, common_quantity_basis(base_need, quantities))
                    count = max(1, (count + original_count - 1) // original_count)
                    offer = Offer(91000 + pos, option["name"], count,
                                  option["cost"] * count, base_need.amount * count, base_need.unit, None)
            if offer is not None:
                basket = baskets[store]
                offers = [basket.at(i) for i in range(len(needs))]
                offers[pos] = offer
                baskets[store] = Basket(basket.store, needs, [[offer] if offer is not None else [] for offer in offers], errors=basket.errors)
    for store, basket in baskets.items():
        requested = effective_needs(purchase.text, lines, store)
        for i, target in enumerate(requested):
            if i < len(lines) and lines[i].quantities.get(removal_key(store)):
                basket.picks[i] = None
            selected = basket.at(i)
            if selected is None:
                continue
            quantities = lines[i].quantities if i < len(lines) else {}
            basis = quantities.get(DEMO_BASE)
            if selected.pid < 80000:
                need = needs[i]
                original = replace(need, amount=basis[0]) if basis and basis[1] == need.unit else need
                pack_basis = common_quantity_basis(need, quantities, [basket.at(i)])
                original_basis = common_quantity_basis(original, quantities, [basket.at(i)])
                count = common_quantity_count(need, pack_basis)
                original_count = common_quantity_count(original, original_basis)
                selected = replace(
                    selected, count=count,
                    cost=None if selected.cost is None else int(
                        (Decimal(selected.cost) * count / original_count).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    ),
                )
            if target != needs[i]:
                is_test_substitute = selected.pid >= 91000
                factor = common_quantity_count(target, common_quantity_basis(target, quantities)) if is_test_substitute else target.amount
                original_count = selected.count
                selected = replace(
                    selected, count=factor,
                    amount=int(selected.amount * factor / original_count),
                    cost=None if selected.cost is None else int(
                        (Decimal(selected.cost) * factor / original_count).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    ),
                )
            basket.choices[i] = [selected]
        basket.needs = requested
    lenta, vv = baskets["lenta"], baskets["vv"]
    for pos, line in lines_by_position.items():
        for store in ("lenta", "vv"):
            key = choices_by_position.get((pos, store))
            if key and key != "test-bread" and not key.startswith("catalog-"):
                option = _test_substitute(needs[pos], key, pos, store)
                alternative_rows[(pos, store)] = {"key": key, "selected": True, **option}
    return render_demo(request, needs, lenta, vv, purchase=purchase,
                       line_ids=line_ids, edit_line=edit_line, line_feedback=feedback,
                       snapshot=hashlib.sha256(purchase.text.encode()).hexdigest(),
                       edit_available=bool(line_ids), updated_line=updated_line,
                       alternative_rows=alternative_rows, offer_revision=purchase.revision,
                       substitute_line=active_line, substitute_store=active_store,
                       choice_options={str(lines_by_position[pos].pk): {store: choices_by_position.get((pos, store), "") for store in ("lenta", "vv")} for pos in lines_by_position},
                       updated_kind=updated_kind,
                       issues_only=request.GET.get("issues_only") == "1",
                       restore_focus=request.GET.get("return_focus") == "1")


@require_POST
def refresh_live_comparison(request, purchase_id):
    current_owner = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=current_owner)
    store = request.POST.get("store")
    if store == "5ka":
        if not request.user.is_authenticated or current_owner not in settings.X5_GUEST_PILOT_OWNER_IDS:
            return HttpResponse(status=409)
    elif store not in LIVE_STORE_IDS:
        return HttpResponse(status=409)
    if request.POST.get("revision") != str(purchase.revision):
        return HttpResponse(status=409)
    destination = f"{reverse('purchase_comparison', args=[purchase.pk])}?live=1"
    try:
        ticket = begin_store_search(owner_id=current_owner, purchase_id=purchase.pk, store=store,
                                    first_only=request.POST.get("first") == "1")
    except (StaleStoreSearch, Purchase.DoesNotExist):
        return HttpResponse(status=409)
    if ticket is None:
        return redirect(destination)
    if ticket.revision != purchase.revision:
        finish_store_search(owner_id=current_owner, ticket=ticket, failed=True)
        return HttpResponse(status=409)
    if store == "5ka":
        return _refresh_guest_pyaterochka(purchase, ticket, current_owner)
    try:
        choices = dict(PurchaseOfferChoice.objects.filter(
                line__purchase=purchase, revision=purchase.revision, store=PurchaseOfferChoice.LIVE_STORES[store],
            ).values_list("line_id", "offer_key"))
        lines = list(purchase.lines.all())
        pinned = {
            index: int(choices[line.pk].removeprefix("live-"))
            for index, line in enumerate(lines) if line.pk in choices
        }
        custom = {}
        if pinned:
            custom["pinned"] = pinned
        stored_needs = effective_needs(purchase.text, lines, PurchaseOfferChoice.LIVE_STORES[store])
        if any(PurchaseOfferChoice.LIVE_STORES[store] in line.quantities for line in lines):
            custom["needs"] = stored_needs
        matching_lines = [line.text for line in lines] == split_list(purchase.text)
        if pinned and matching_lines:
            alternatives = stored_needs.copy()
            for index in pinned:
                alternatives[index] = replacement_need(stored_needs[index], lines[index].quantities, store)
            if alternatives != stored_needs:
                custom.update(needs=stored_needs, alternative_needs=alternatives)
        basket = search_live_comparison(purchase.text, store, purchase.address, **custom)
        if matching_lines:
            for index, line in enumerate(lines):
                stored_need = stored_needs[index]
                if line.quantities.get(PurchaseOfferChoice.LIVE_STORES[store]) or line.quantities.get(pin_target_key(store)):
                    basket.needs[index] = stored_need
                fallback = line.quantities.get(pin_target_key(store))
                if basket.errors.get(index) == PIN_UNVERIFIED and fallback and index in pinned:
                    target = replace(basket.needs[index], amount=fallback[0], unit=fallback[1])
                    try:
                        result = search_live_comparison(line.text, store, purchase.address,
                                                        pinned={0: pinned[index]}, needs=[target])
                        current = result.at(0)
                    except (StoreError, ValueError):
                        current = None
                    if current and current.pid == pinned[index]:
                        basket.choices[index] = [current, *(item for item in basket.choices[index] if item.pid != current.pid)]
                        basket.errors.pop(index, None)
                if line.quantities.get(removal_key(PurchaseOfferChoice.LIVE_STORES[store])):
                    basket.picks[index] = None
                for extra in stored_extras(line, store):
                    target = extra_need(basket.needs[index], extra)
                    try:
                        result = search_live_comparison(line.text, store, purchase.address,
                                                        pinned={0: extra.pid}, needs=[target])
                        current = result.at(0)
                    except (StoreError, ValueError):
                        current = None
                    if not current or current.pid != extra.pid:
                        # A stale promotion must not turn a failed lookup into a known price.
                        current = replace(extra, cost=None, promotion="", promo_unit_cost=None)
                    basket.extras.setdefault(index, []).append(current)
    except (ValueError, StoreError):
        accepted = finish_store_search(owner_id=current_owner, ticket=ticket, failed=True)
    else:
        accepted = finish_store_search(owner_id=current_owner, ticket=ticket, basket=basket)
    if not accepted:
        return HttpResponse(status=409)
    return redirect(destination)


def _refresh_guest_pyaterochka(purchase, ticket, current_owner):
    lookup = {"owner_id": current_owner, "purchase_id": purchase.pk, "store": ticket.store}
    try:
        needs = effective_needs(purchase.text, purchase.lines.all(), PurchaseOfferChoice.LIVE_STORES["5ka"])
        basket, sap = search_guest_pyaterochka(needs, purchase.address)
    except (ValueError, StoreError):
        accepted = finish_store_search(owner_id=current_owner, ticket=ticket, failed=True)
    else:
        accepted = finish_store_search(owner_id=current_owner, ticket=ticket, basket=basket)
    if not accepted:
        return HttpResponse(status=409)
    status = read_store_search_status(**lookup)
    if status is None or status.ticket != ticket:
        return HttpResponse(status=409)
    if status.status == "failed":
        return JsonResponse({"store": "5ka", "status": "failed", "error": status.failure_code}, status=502)
    snapshot = _fresh_live_snapshot(current_owner, purchase, ticket.store)
    if snapshot is None or snapshot.ticket != ticket:
        return HttpResponse(status=409)
    return JsonResponse({"store": "5ka", "status": "ready", "sap": sap,
                         "choices": [[asdict(offer) for offer in row] for row in snapshot.basket.choices],
                         "errors": snapshot.basket.errors})


@require_POST
def choose_live_offer(request, purchase_id):
    current_owner = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=current_owner)
    store = request.POST.get("store")
    if store not in LIVE_STORE_IDS or request.POST.get("revision") != str(purchase.revision):
        return HttpResponse(status=409)
    searched = None
    try:
        request_id = uuid.UUID(request.POST.get("request_id", ""))
        line_id = uuid.UUID(request.POST.get("line_id", ""))
        if token := request.POST.get("searched_offer"):
            scope, data = signing.loads(token, salt="comparison-analog", max_age=900)
            if scope != [purchase.pk, store, str(request_id), str(line_id)]:
                return HttpResponse(status=409)
            searched = Offer(**data)
            product_id = searched.pid
        else:
            product_id = None if request.POST.get("action") == "undo" else int(request.POST.get("offer_key", ""))
    except (ValueError, signing.BadSignature, TypeError):
        return HttpResponse(status=400)
    if not choose_store_offer(owner_id=current_owner, purchase_id=purchase.pk, revision=purchase.revision,
                              store=store, request_id=request_id, line_id=line_id, product_id=product_id, searched=searched,
                              add=request.POST.get("action") == "add"):
        return HttpResponse("Выдача изменилась. Обновите предложения.", status=409)
    return redirect(f"{reverse('purchase_comparison', args=[purchase.pk])}?live=1#product-{line_id}")


@require_POST
@never_cache
def search_live_analog(request, purchase_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    store = request.POST.get("store", "")
    if store not in LIVE_STORE_IDS or not STORES[store].substitutes or request.POST.get("revision") != str(purchase.revision):
        return HttpResponse(status=409)
    snapshot = _fresh_live_snapshot(purchase.owner, purchase, store)
    lines = list(purchase.lines.all())
    line_ids = [str(line.pk) for line in lines]
    line_id = request.POST.get("line_id", "")
    if not snapshot or str(snapshot.ticket.request_id) != request.POST.get("request_id") or line_id not in line_ids:
        return HttpResponse(status=409)
    index = line_ids.index(line_id)
    if snapshot.basket.picks.get(index, 0) is None or (
        index in snapshot.basket.errors and snapshot.basket.errors[index] != PIN_UNVERIFIED
    ):
        return HttpResponse(status=409)
    query = " ".join(request.POST.get("q", "").split()).casefold()
    if not query or len(query) > 70:
        return HttpResponse(status=400)
    address = purchase.address
    spec = STORES[store]
    if spec.address_catalog and not re.search(r"\bмосква\b", address, re.I):
        address = f"Москва, {address}"
    need = replacement_need(snapshot.basket.needs[index], lines[index].quantities, store)
    need = replace(need, query=query)
    try:
        seller = spec.label
        lookup = {"address": address if spec.address_catalog else None, "include_images": spec.photos}
        result = search_store(purchase.text, seller, needs=[need], **lookup).basket
        if not result.errors and not result.choices[0]:
            try:
                parsed = parse(query)
            except ValueError:
                parsed = []
            fallback = parsed[0] if len(parsed) == 1 else replace(need, amount=1, unit="уп")
            if fallback != need:
                result = search_store(purchase.text, seller, needs=[fallback], **lookup).basket
    except (StoreError, ValueError):
        return HttpResponse(status=502)
    if result.errors:
        return HttpResponse(status=502)
    if not PurchaseStoreSearch.objects.filter(
        purchase__owner=purchase.owner, purchase__revision=purchase.revision,
        purchase=purchase, store=store, request_id=snapshot.ticket.request_id, status="ready",
    ).exists():
        return HttpResponse(status=409)
    scope = [purchase.pk, store, str(snapshot.ticket.request_id), line_id]
    alternatives = []
    selected_ids = {item.pid for item in snapshot.basket.all_at(index)}
    for candidate in result.choices[0]:
        if candidate.pid in selected_ids:
            continue
        if store == "vv":
            candidate = replace(candidate, stock=None)
        alternatives.append({**_analog_card(candidate),
                             "token": signing.dumps([scope, asdict(candidate)], salt="comparison-analog", compress=True)})
    return render(request, "storefront/_analog_cards.html", {
        "substitute_options": alternatives, "purchase": purchase, "store": store,
        "can_add": snapshot.basket.at(index) is not None, "row": {"line_id": line_id}, "ticket": snapshot.ticket, "offer_revision": purchase.revision,
    })


@require_GET
@never_cache
def comparison_product_photo(request, purchase_id, store, product_id):
    current_owner = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=current_owner)
    if store not in LIVE_STORE_IDS or not STORES[store].photos:
        return HttpResponse(status=404)
    snapshot = _fresh_live_snapshot(current_owner, purchase, store)
    if not snapshot or not any(item.pid == product_id for item in snapshot.basket.selected):
        return HttpResponse(status=404)
    key = f"catalog-photo:{purchase.pk}:{purchase.revision}:{store}:{product_id}"
    url = cache.get_or_set(key, lambda: live_product_photo(store, product_id, purchase.address), timeout=300)
    return redirect(url) if url else HttpResponse(status=404)


@require_POST
def refresh_comparison(request, purchase_id):
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=owner(request))
    try:
        revision = int(request.POST.get("revision", ""))
    except (TypeError, ValueError):
        return HttpResponse("Обновите сравнение из актуальной страницы.", status=400)
    if revision != purchase.revision:
        return HttpResponse("Список или адрес изменился. Сравнение обновлено не было.", status=409)
    if not purchase.address.strip():
        return HttpResponse("Сначала сохраните адрес.", status=409)
    try:
        parse(purchase.text)
    except ValueError:
        return HttpResponse("Список изменился или содержит ошибку. Исправьте его перед сравнением.", status=409)
    issues_only = "1" if request.POST.get("issues_only") == "1" else "0"
    destination = reverse("purchase_comparison", kwargs={"purchase_id": purchase.pk})
    return redirect(f"{destination}?refresh_revision={revision}&issues_only={issues_only}&return_focus=1")


def _offer_unit_price(offer):
    if offer.cost is None or not offer.count or (offer.weighted and not offer.amount):
        return ""
    price = (Decimal(offer.cost) * 1000 / Decimal(str(offer.amount)) if offer.weighted
             else Decimal(offer.cost) / Decimal(str(offer.count)))
    return rub(int(price.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def render_demo(request, needs, lenta, vv, *, purchase=None, line_ids=None,
                edit_line="", line_feedback=None, snapshot="", edit_available=False,
                updated_line="", alternative_rows=None, offer_revision=None, updated_kind="",
                issues_only=False, restore_focus=False, offer_metadata=None,
                demo_banana_options=None, demo_banana_choice_open=False,
                demo_banana_selected=None, focus_product="", focus_target="",
                substitute_line="", substitute_store="", choice_options=None, demo_banana_key="",
                demo_offer_choices=None, live_stores=None, demo_baskets=None, demo_base_needs=None, demo_original_lenta=None):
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
        by_pack = not offer.weighted and (need.unit == "уп" or need.unit == "шт" and unit != "шт")
        quantity_problem = not known_amount or (need.unit != unit and not by_pack)
        shortage = False
        if known_amount and not quantity_problem:
            delta = (offer.count if by_pack else amount) - need.amount
            difference_unit = "шт" if by_pack else unit
            if delta > 0:
                difference = f"На {size(delta, difference_unit)} больше запроса"
            elif delta < 0:
                difference = f"На {size(-delta, difference_unit)} меньше запроса"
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

    live_labels = {
        "idle": "Ожидает проверки",
        "pending": "Идёт проверка",
        "expired": "Нужна повторная проверка",
        "failed": "Не удалось проверить предложение",
    }

    def basket_store_key(basket):
        return store_spec(basket.store).id

    def details(basket, index, extra=None):
        key = basket_store_key(basket)
        if live_stores and (state := live_stores[key]["status"]) != "ready":
            return {"problem": live_labels[state], "unresolved": state in ("expired", "failed"),
                    "action": "retry" if state in ("expired", "failed") else "waiting", "store": key}
        if basket.picks.get(index, 0) is None:
            request_id = live_stores[key]["snapshot"].ticket.request_id if live_stores else ""
            return {"removed": True, "unresolved": False, "request_id": request_id}
        offer = extra if extra is not None else basket.at(index)
        if index in basket.errors and extra is None:
            problem = (PIN_UNVERIFIED if basket.errors[index] == PIN_UNVERIFIED
                       else "Не удалось проверить предложение")
            return {"problem": problem, "unresolved": True,
                    "action": "recover" if basket.errors[index] == PIN_UNVERIFIED else "retry",
                    "recover": basket.errors[index] == PIN_UNVERIFIED, "store": key}
        if offer is None:
            return {"problem": "Не найдено", "unresolved": True}
        metadata = (offer_metadata or {}).get((basket.store, offer.pid, offer.name), {})
        if live_stores is not None:
            metadata = {"packaging": size(offer.amount, "шт" if offer.unit == "уп" else offer.unit)}
            if not offer.weighted and offer.count > 1 and offer.unit != "уп":
                metadata["packaging"] = f"{offer.count:g} шт. · всего {metadata['packaging']}"
        elif demo_baskets and key in ("5ka", "perek") and offer.pid < 80000:
            if offer.weighted:
                packaging = "Весовой товар"
                if offer.sale_step:
                    packaging += f" · шаг {size(round(offer.sale_step * 1000), 'г')}"
            else:
                packaging = size(round(offer.amount / offer.count), offer.unit) if offer.count else None
            metadata = {"packaging": packaging}
        elif 80000 <= offer.pid < 91000:
            metadata = {"packaging": size(offer.amount, offer.unit)}
        elif offer.pid >= 91000:
            metadata = {"brand": "Демонстрационный вариант", "packaging": size(needs[index].amount, needs[index].unit)}
        problems = []
        if offer.cost is None:
            problems.append("Цена не подтверждена")
        stock_shortage = offer.stock is not None and basket.quantities[offer.pid] > offer.stock
        if stock_shortage:
            problems.append("Недостаточно товара")
        offer_details = amount_details(offer, extra_need(basket.needs[index], offer) if extra is not None else basket.needs[index])
        if offer_details["shortage"]:
            problems.append("Недостаточное количество для запроса")
        elif offer_details["quantity_problem"]:
            problems.append("Количество нельзя сопоставить с запросом")
        quantity_issue = stock_shortage or offer_details["shortage"] or offer_details["quantity_problem"]
        action = "edit" if quantity_issue else ""
        photo_lookup = (reverse("comparison_product_photo", args=[purchase.pk, key, offer.pid])
                        if live_stores else "")
        increment = quantity_increment(offer, key)
        control = quantity_control(offer.amount if offer.weighted else offer.count,
                                   "г" if offer.weighted else "уп", increment=increment)
        if live_stores:
            control["request_id"] = live_stores[key]["snapshot"].ticket.request_id
            if extra is None:
                control["expected_product_id"] = offer.pid
            if extra is not None:
                control["product_id"] = offer.pid
        return {"name": offer.name, "brand": metadata.get("brand"), "image": offer.image if live_stores else "",
                "photo_lookup": photo_lookup, "demo_photo": "" if live_stores else demo_catalog_photo(needs[index], offer),
                "quantity_control": control, "stock": offer.stock if live_stores and not offer.weighted else None,
                "promotion": offer.promotion if demo_baskets else "",
                "packaging": metadata.get("packaging"), **offer_details,
                "cost": offer.cost,
                "unit_price": _offer_unit_price(offer), "price_unit": "кг" if offer.weighted else "шт",
                "price": rub(offer.cost) if offer.cost is not None else None,
                "problem": ". ".join(problems), "unresolved": bool(problems), "quantity_issue": quantity_issue,
                "availability_unknown": offer.stock is None, "action": action}

    baskets = demo_baskets or {"lenta": lenta, "vv": vv}
    quantities_by_line = {str(pk): values for pk, values in purchase.lines.values_list("pk", "quantities")} if purchase else {}
    rows = []
    for i, need in enumerate(needs):
        left, right = details(lenta, i), details(vv, i)
        if live_stores:
            for basket, card in ((lenta, left), (vv, right)):
                extras = [details(basket, i, item) for item in basket.extras_at(i)]
                card["extras"] = extras
                if any(item.get("unresolved") for item in extras):
                    card["unresolved"] = True
                card["primary_quantity_issue"] = card.get("quantity_issue", False)
                if any(item.get("quantity_issue") for item in extras):
                    card["quantity_issue"] = True
        line_id = line_ids[i] if line_ids and i < len(line_ids) else ""
        options = (alternative_rows or {}).get((i, "vv"))
        left_options = (alternative_rows or {}).get((i, "lenta"))
        banana_demo_row = (
            purchase is None
            and bool(demo_banana_options)
            and need.query.casefold() == "бананы"
            and need.amount == 1000
            and need.unit == "г"
        )
        position = i
        if live_stores is not None:
            left_substitutes = _live_substitute_options(lenta, i) if line_id else []
            right_substitutes = _live_substitute_options(vv, i) if line_id else []
            selected_keys = {store: selected.pid for store, basket in (("lenta", lenta), ("vv", vv))
                             if i in basket.picks and line_id and (selected := basket.at(i))
                             and not any(extra.pid == basket.choices[i][0].pid for extra in basket.extras.get(i, []))}
        else:
            line_quantities = quantities_by_line.get(line_id, {})
            base_quantity = line_quantities.get(DEMO_BASE)
            substitute_need = (replace(need, amount=base_quantity[0], unit=base_quantity[1])
                               if purchase is not None and base_quantity and base_quantity[1] == need.unit else demo_base_needs[i] if demo_baskets else need)
            quantity_factor = 1
            left_quantity_factor = right_quantity_factor = quantity_factor
            if demo_baskets:
                quantity_factor = max(1, ceil(need.amount / substitute_need.amount))
                left_quantity_factor = right_quantity_factor = quantity_factor
            if purchase is not None and not live_stores:
                original_count = common_quantity_count(
                    substitute_need, common_quantity_basis(substitute_need, line_quantities)
                )
                requested_count = common_quantity_count(
                    need, common_quantity_basis(need, line_quantities)
                )
                quantity_factor = max(1, (requested_count + original_count - 1) // original_count)
                left_quantity_factor = (line_quantities.get("lenta") or [quantity_factor, ""])[0]
                right_quantity_factor = (line_quantities.get("vv") or [quantity_factor, ""])[0]
                if not line_quantities.get("lenta") or line_quantities["lenta"][1] != "уп":
                    left_quantity_factor = quantity_factor
                if not line_quantities.get("vv") or line_quantities["vv"][1] != "уп":
                    right_quantity_factor = quantity_factor
            right_substitutes = _test_substitute_options(
                substitute_need, i, "vv", i == len(needs) - 1, right.get("cost"), right_quantity_factor,
            )
            left_substitutes = _test_substitute_options(
                substitute_need, i, "lenta", current_cost=left.get("cost"), quantity_factor=left_quantity_factor,
            )
            selected_keys = ((choice_options or {}).get(line_id, {}) if purchase is not None else
                             {store: picks.get(str(position), "") for store, picks in (demo_offer_choices or {}).items()})
        if live_stores is not None:
            for key, basket in (("lenta", lenta), ("vv", vv)):
                original = quantities_by_line.get(line_id, {}).get(f"original:{key}")
                if original == 0:
                    selected_keys[key] = True
                elif original is not None:
                    current = basket.at(i)
                    selected_keys[key] = (any(item.pid == original for item in basket.choices[i])
                                          and not any(item.pid == original for item in basket.extras.get(i, []))
                                          and (current is None or current.pid != original))
                else:
                    selected_keys.pop(key, None)
        left_selected_key = selected_keys.get("lenta", "")
        right_selected_key = selected_keys.get("vv", "")
        common_basis = common_quantity_basis(
            need, quantities_by_line.get(line_id, {}),
            [basket.at(i) for basket in (lenta, vv)] if live_stores else (),
        )
        rows.append({"id": i + 1, "line_id": line_id, "name": need.query, "label": need.label(), "left": left, "right": right,
                     "request_size": size(need.amount, need.unit),
                     "photo": left.get("demo_photo") or right.get("demo_photo"),
                     "quantity_common": quantity_control(common_quantity_count(need, common_basis), "шт"),
                     "alternative": options, "left_alternative": left_options,
                     "substitute_open": bool(line_id and line_id == substitute_line),
                     "substitute_store": substitute_store,
                     "substitute_options": right_substitutes,
                     "left_substitute_options": left_substitutes,
                     "demo_banana": banana_demo_row,
                     "position": position,
                     "demo_substitute": purchase is None,
                     "left_demo_substitute_open": purchase is None and str(position) == str(substitute_line) and substitute_store == "lenta",
                     "right_demo_substitute_open": purchase is None and str(position) == str(substitute_line) and substitute_store == "vv",
                     "left_demo_substitute_options": left_substitutes,
                     "right_demo_substitute_options": right_substitutes,
                     "left_demo_selected_key": left_selected_key,
                     "right_demo_selected_key": right_selected_key,
                     "banana_choice_open": banana_demo_row and demo_banana_choice_open,
                     "banana_selected": banana_demo_row and bool(demo_banana_selected),
                     "focus": str(i + 1) == str(focus_product),
                     "unresolved": left["unresolved"] or right["unresolved"]})
        if demo_baskets:
            row = rows[-1]
            row["quantity_common"] = quantity_control(_demo_quantities(request).get("all", {}).get(str(i), _demo_common_count(demo_original_lenta, i)),
                                                      "г" if _demo_weight_need(need) else "шт")
            cards = []
            for key, basket in baskets.items():
                side = _demo_side(key)
                card = row.get(side) if side in ("left", "right") else details(basket, i)
                row[side] = card
                selected = selected_keys.get(key, "")
                offer = basket.at(i)
                overridden = str(i) in _demo_quantities(request).get(key, {})
                amount = offer.amount if offer and overridden else need.amount
                candidate_factor = amount / substitute_need.amount
                if not _demo_weight_need(need):
                    candidate_factor = max(1, ceil(candidate_factor))
                options = _test_substitute_options(substitute_need, i, key, i == len(needs) - 1,
                                                   card.get("cost"), candidate_factor)
                if side == "left":
                    row["left_substitute_options"] = row["left_demo_substitute_options"] = options
                elif side == "right":
                    row["substitute_options"] = row["right_demo_substitute_options"] = options
                row[f"{side}_options"] = options
                cards.append({"key": key, "name": STORES[key].label, "side": side, "offer": card,
                              "options": options, "selected": selected,
                              "opened": str(i) == str(substitute_line) and substitute_store == key})
                row["unresolved"] = row["unresolved"] or card["unresolved"]
            row["cards"] = cards
    if not live_stores:
        rows.sort(key=lambda row: not row["unresolved"])
    unresolved_count = sum(row["unresolved"] for row in rows)

    def summary(basket):
        if live_stores and (state := live_stores[basket_store_key(basket)]["status"]) != "ready":
            return {"selected": 0, "known": 0, "sum": None, "failed": state == "failed",
                    "coverage_label": live_labels[state], "sum_label": "—", "known_label": "Известно цен: 0"}
        side = _demo_side(basket_store_key(basket))
        invalid_rows = {i for i in range(len(needs))
                        if live_stores is not None
                        if i not in basket.errors and rows[i][side].get("quantity_issue")}
        incomplete = set(basket.errors) | invalid_rows
        selected_rows = [i for i in range(len(needs)) if i not in incomplete and basket.all_at(i)]
        selected = [offer for i in selected_rows for offer in basket.all_at(i)]
        prices = [offer.cost for offer in selected if offer.cost is not None]
        failures = len(basket.errors)
        total_failure = bool(needs) and failures == len(needs) and not selected
        partial_failure = bool(failures or invalid_rows) and not total_failure
        total = rub(sum(prices)) if prices else None
        if total_failure:
            coverage_label, sum_label = "Не удалось проверить", "Сумма неизвестна"
        elif partial_failure:
            coverage_label = f"Подобрано {len(selected_rows)} из {len(needs)} · неполная проверка"
            sum_label = f"Найденные товары: {total}" if total is not None else "Сумма неизвестна"
        elif not selected:
            coverage_label, sum_label = f"Подобрано 0 из {len(needs)}", "Товары не найдены"
        elif total is None:
            coverage_label, sum_label = f"Подобрано {len(selected_rows)} из {len(needs)}", "Нет известных цен"
        else:
            coverage_label, sum_label = f"Подобрано {len(selected_rows)} из {len(needs)}", total
        status = ("Ошибка" if total_failure else "Неполная корзина" if len(selected_rows) < len(needs)
                  or len(prices) != len(selected) or any(row[side]["unresolved"] for row in rows) else "Готово")
        return {"selected": len(selected_rows), "known": len(prices), "status": status,
                "sum": total,
                "failed": total_failure,
                "coverage_label": coverage_label,
                "sum_label": sum_label,
                "known_label": f"Известно цен: {len(prices)}"}
    rows_by_position = {row["position"]: row for row in rows}
    common = [i for i in range(len(needs)) if all(
        i not in basket.errors and basket.all_at(i)
        and not rows_by_position[i][_demo_side(key)].get("quantity_issue")
        and all(item.cost is not None for item in basket.all_at(i))
        for key, basket in baskets.items())]
    common_values = [{"key": key, "name": STORES[key].label,
                      "sum": rub(sum(item.cost for i in common for item in basket.all_at(i))) if common else None}
                     for key, basket in baskets.items()]
    common_lenta = common_values[0]["sum"]
    common_vv = common_values[1]["sum"]

    def composition(store, summary_data, side):
        products, missing = [], []
        for row in rows:
            offer_details = row[side]
            store_key = store_spec(store).id
            position = row["id"] - 1
            line_id = line_ids[position] if line_ids and position < len(line_ids) else ""
            selected_key = (choice_options or {}).get(line_id, {}).get(store_key, "") if line_id else ""
            if live_stores is not None:
                selected_key = row["left_demo_selected_key" if side == "left" else "right_demo_selected_key"]
            options = row[f"{side}_options"] if demo_baskets else row["left_substitute_options" if side == "left" else "substitute_options"]
            action = not offer_details.get("removed") and offer_details.get("action") != "retry"
            picker = {
                "demo_substitute": purchase is None and action,
                "substitute_store": store_key,
                "position": position,
                "substitute_options": options if action else [],
                "selected_key": ((demo_offer_choices or {}).get(store_key, {}).get(str(position), "") if purchase is None else selected_key) if action else "",
                "demo_substitute_open": action and purchase is None and str(position) == str(substitute_line) and substitute_store == store_key,
                "substitute_open": action and bool(line_id and line_id == substitute_line and substitute_store == store_key),
                "line_id": line_id,
                "substitute_signature": fee_reviews[side]["signature"],
            }
            if not offer_details.get("name") or offer_details.get("primary_quantity_issue"):
                missing.append({
                    "label": row["label"],
                    "reason": ("Убрано из этой корзины" if offer_details.get("removed")
                               else offer_details.get("problem") or "Предложение не найдено"),
                    "recover": offer_details.get("recover", False),
                    **picker,
                })
            else:
                problem = offer_details.get("problem", "")
                selected_option = _test_substitute(demo_base_needs[position] if demo_baskets else needs[position], selected_key, position, store) if selected_key and live_stores is None else None
                products.append({
                    "label": row["label"],
                    "offer_name": offer_details.get("name") if live_stores is not None or demo_baskets else selected_option["name"] if selected_option else "",
                    "price": offer_details.get("price"),
                    "problem": "" if problem == "Цена не подтверждена" else problem,
                    **picker,
                })
            for extra in offer_details.get("extras", []):
                if not extra.get("name"):
                    continue
                if extra["quantity_issue"]:
                    missing.append({"label": extra["name"], "reason": extra["problem"]})
                else:
                    products.append({"label": row["label"], "offer_name": extra["name"], "price": extra["price"]})
        return {
            "store": store,
            "key": store_spec(store).id,
            "side": side,
            "selected": summary_data["selected"],
            "total": len(needs),
            "remaining": max(0, len(needs) - summary_data["selected"]),
            "has_issues": any(row[side].get("unresolved") for row in rows),
            "known_count": summary_data["known"],
            "known_sum": summary_data["sum"],
            "products": products,
            "missing": missing,
            "fees": fee_reviews[side],
            "fees_open": fee_open_side == side,
        }

    lenta_summary, vv_summary = summary(lenta), summary(vv)
    fee_open_side = request.GET.get("fees_saved", request.GET.get("fees_error", ""))
    fee_error_side = request.GET.get("fees_error", "")
    fee_reviews = {}
    demo_offer_choices = demo_offer_choices or (_demo_offer_choices(request, needs) if purchase is None else {})
    for store_key, basket in baskets.items():
        side = _demo_side(store_key)
        if purchase is None:
            signature_text = ";".join(need.label() for need in (demo_base_needs or needs))
            signature_address = "Демонстрационный адрес"
            signature_choices = _demo_fee_choices(demo_offer_choices, store_key, demo_base_needs or needs, _demo_quantities(request))
        else:
            signature_text, signature_address = purchase.text, purchase.address
            if live_stores is not None:
                signature_choices = _live_fee_choices(live_stores[store_key]["snapshot"])
            else:
                signature_choices = _saved_test_fee_choices(purchase, store_key)
        signature = _fee_signature(signature_address, signature_text, signature_choices)
        key = _fee_key(purchase, store_key, live_stores is not None)
        record = request.session.get(key)
        if record and record.get("signature") != signature and not record.get("needs_review"):
            record["needs_review"] = True
            request.session[key] = record
        feedback = request.session.pop(key + ":feedback", {}) if fee_error_side == side else {}
        fees = record.get("fees", [None, None, None]) if record else [None, None, None]
        included = included_basket(basket, check_quantity=live_stores is not None)
        priced = replace(included, fees=tuple(fees))
        products_complete = bool(included.selected) and len(included.selected) == len(included.needs) and all(offer.cost is not None for offer in included.selected)
        products_issue = included.issue
        products_clear = products_complete and not products_issue
        short = max(0, fees[2] - basket.subtotal) if fees[2] is not None and products_clear else 0
        active = bool(record and record.get("signature") == signature and not record.get("needs_review"))
        total = priced.total if active else None
        cashback_review = _cashback_review(record.get("cashback", {}) if record else {}, total)
        if feedback.get("cashback_values") is not None:
            cashback_review.update(dict(zip(("card", "rate"), feedback["cashback_values"])))
            cashback_review.update({"return": None, "net": None})
        fee_reviews[side] = {
            "signature": signature,
            "values": feedback.get("values", [rub(v).removesuffix(" ₽") if v is not None else "" for v in fees]),
            "error": feedback.get("error", ""), "saved": active, "stale": bool(record and not active),
            "total": rub(total) if total is not None else None,
            "cashback": cashback_review,
            "issue": priced.issue if active and priced.issue else "",
            "shortage": rub(short) if active and short else None,
            "product_sum": f"За товары {summary(basket)['sum']}" if summary(basket)["sum"] else "Сумма товаров неизвестна",
        }
    if purchase is None:
        for row in rows:
            row["left_demo_signature"] = fee_reviews["left"]["signature"]
            row["right_demo_signature"] = fee_reviews["right"]["signature"]
    if demo_baskets:
        for row in rows:
            for card in row["cards"]:
                card["signature"] = fee_reviews[card["side"]]["signature"]
    basket_reviews = [composition(basket.store, summary(basket), _demo_side(key)) for key, basket in baskets.items()]
    store_summaries = [{"key": key, "side": _demo_side(key), "name": STORES[key].label, **summary(basket)}
                       for key, basket in baskets.items()]
    if line_feedback is None:
        line_feedback = {}
    if edit_line:
        line = purchase.lines.get(pk=edit_line)
        line_feedback.setdefault("value", line.text)
    generated_at = timezone.localtime(timezone.now()) if purchase is not None else None
    if fee_open_side in fee_reviews:
        focus_target = f"fees-result-{fee_open_side}"
    quantity_feedback = request.session.pop("quantity_feedback", {})
    if purchase is None or quantity_feedback.get("purchase") != purchase.pk:
        quantity_feedback = {}
    return render(request, "storefront/demo.html", {"demo_four": bool(demo_baskets), "store_summaries": store_summaries, "common_values": common_values, "quantity_feedback": quantity_feedback, "live_stores": live_stores, "common_count": len(common), "common_lenta": common_lenta, "common_vv": common_vv, "rows": rows, "lenta": lenta_summary, "vv": vv_summary, "basket_reviews": basket_reviews, "unresolved_count": unresolved_count, "purchase": purchase, "generated_at": generated_at, "edit_line": edit_line, "line_feedback": line_feedback, "snapshot": snapshot, "edit_available": edit_available, "updated_line": updated_line, "offer_revision": offer_revision, "updated_kind": updated_kind, "issues_only": issues_only, "restore_focus": restore_focus, "announce_result": bool(updated_line or restore_focus or demo_banana_selected or fee_open_side or (purchase is None and focus_product)), "demo_banana_options": demo_banana_options or [], "demo_banana_selected": demo_banana_selected, "focus_product": focus_product, "focus_target": focus_target, "substitute_line": substitute_line, "substitute_store": substitute_store})


def _analog_card(candidate):
    packaging = size(candidate.amount, "шт" if candidate.unit == "уп" else candidate.unit)
    if not candidate.weighted and candidate.count > 1 and candidate.unit != "уп":
        packaging = f"{candidate.count:g} шт. · всего {packaging}"
    return {"key": candidate.pid, "name": candidate.name, "packaging": packaging,
            "price": rub(candidate.cost) if candidate.cost is not None else "Цена не подтверждена",
            "unit_price": _offer_unit_price(candidate), "price_unit": "кг" if candidate.weighted else "шт",
            "availability_unknown": candidate.stock is None, "promotion": candidate.promotion,
            "image": candidate.image}


def _live_substitute_options(basket, index):
    if basket.picks.get(index, 0) is None:
        return []
    current = basket.at(index)
    alternatives = []
    selected_ids = {offer.pid for offer in basket.all_at(index)}
    for candidate in basket.choices[index]:
        if candidate.pid in selected_ids:
            continue
        option = _analog_card(candidate)
        if current and current.cost is not None and candidate.cost is not None:
            delta = candidate.cost - current.cost
            option["price_direction"] = "up" if delta > 0 else "down" if delta < 0 else "equal"
            option["price_difference"] = rub(abs(delta))
            option["price_difference_description"] = f"{'Дороже' if delta > 0 else 'Дешевле'} на {rub(abs(delta))}"
        alternatives.append(option)
    return alternatives


@require_POST
def choose_test_offer(request, purchase_id):
    current_owner = owner(request)
    purchase = get_object_or_404(Purchase, pk=purchase_id, owner=current_owner)
    try:
        revision = int(request.POST.get("revision", ""))
        line_id = uuid.UUID(request.POST.get("line_id", ""))
    except (TypeError, ValueError):
        return HttpResponse(status=400)
    if revision != purchase.revision:
        return HttpResponse("Список или адрес изменился; обновите сравнение.", status=409)
    line = get_object_or_404(PurchaseLine, pk=line_id, purchase=purchase)
    lines = list(purchase.lines.all())
    store = request.POST.get("store", "")
    offer_key = request.POST.get("offer_key", "")
    undo = request.POST.get("action") == "undo"
    if store not in ("vv", "lenta") or line not in lines:
        return HttpResponse(status=400)
    try:
        needs = parse(purchase.text)
    except ValueError:
        return HttpResponse(status=400)
    if len(needs) != len(lines) or line.text != split_list(purchase.text)[line.position]:
        return HttpResponse(status=400)
    eligible = {option["key"] for option in _test_substitute_options(
        needs[line.position], line.position, store, line.position == len(lines) - 1
    )}
    if not undo and offer_key not in eligible:
        return HttpResponse(status=400)
    # Claim the revision with a compare-and-swap before writing the choice.
    # This serializes simultaneous choices and races with list/address edits.
    claimed_revision = revision + 1
    with transaction.atomic():
        claimed = Purchase.objects.filter(pk=purchase.pk, owner=current_owner,
                                          revision=revision).update(
            revision=F("revision") + 1, updated=timezone.now())
        if not claimed:
            return HttpResponse("Список или адрес изменился; обновите сравнение.", status=409)
        # Choices are a snapshot of the active comparison. Carry untouched rows
        # forward so a later selection doesn't erase earlier selections.
        PurchaseOfferChoice.objects.filter(line__purchase=purchase, revision=revision).exclude(
            line=line, store=store
        ).update(revision=claimed_revision)
        if undo:
            PurchaseOfferChoice.objects.filter(line=line, store=store).delete()
        else:
            PurchaseOfferChoice.objects.update_or_create(
                line=line, store=store,
                defaults={"offer_key": offer_key, "revision": claimed_revision})
    request.session["comparison_updated"] = {"purchase": purchase.pk, "line": str(line.pk), "kind": "undo" if undo else "offer"}
    return redirect(f"{reverse('purchase_comparison', kwargs={'purchase_id': purchase.pk})}?updated=1#product-{line.pk}")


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


@require_POST
def compare_test(request):
    current_owner = owner(request)
    posted_id = request.POST.get("purchase_id", "")
    if posted_id:
        if not posted_id.isdecimal():
            return HttpResponse(status=404)
        purchase = get_object_or_404(Purchase, pk=int(posted_id), owner=current_owner)
    else:
        purchase = current_purchase(request, current_owner)
    if purchase is None or not purchase.address.strip():
        request.session["demo_error"] = "Сначала сохраните список и адрес."
        return redirect("home")
    try:
        needs = parse(purchase.text)
    except ValueError:
        request.session["demo_error"] = "Проверьте сохранённый список: в нём есть ошибка."
        return redirect("home")
    return redirect("purchase_comparison", purchase_id=purchase.pk)
