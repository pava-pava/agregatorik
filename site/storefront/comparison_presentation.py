from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP
from math import ceil
from django.utils import timezone
from django.shortcuts import render
from django.urls import reverse
from agregatorik.model import Basket, Offer, rub, size
from agregatorik.stores import STORES, store_spec
from .catalog import demo_catalog_photo
from .demo import DEMO_BANANA_CHOICES, x5_examples
from .services.live_search import PIN_UNVERIFIED
from .services.quantities import DEMO_BASE, common_quantity_basis, common_quantity_count, extra_need, included_basket, quantity_control, quantity_increment
from .services.fees import _cashback_review, _fee_key, _fee_signature, _live_fee_choices, _saved_test_fee_choices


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


def _offer_unit_price(offer):
    if offer.cost is None or not offer.count or (offer.weighted and not offer.amount):
        return ""
    price = (Decimal(offer.cost) * 1000 / Decimal(str(offer.amount)) if offer.weighted
             else Decimal(offer.cost) / Decimal(str(offer.count)))
    return rub(int(price.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def comparison_context(request, needs, lenta, vv, *, purchase=None, line_ids=None,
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
    return {"demo_four": bool(demo_baskets), "store_summaries": store_summaries, "common_values": common_values, "quantity_feedback": quantity_feedback, "live_stores": live_stores, "common_count": len(common), "common_lenta": common_lenta, "common_vv": common_vv, "rows": rows, "lenta": lenta_summary, "vv": vv_summary, "basket_reviews": basket_reviews, "unresolved_count": unresolved_count, "purchase": purchase, "generated_at": generated_at, "edit_line": edit_line, "line_feedback": line_feedback, "snapshot": snapshot, "edit_available": edit_available, "updated_line": updated_line, "offer_revision": offer_revision, "updated_kind": updated_kind, "issues_only": issues_only, "restore_focus": restore_focus, "announce_result": bool(updated_line or restore_focus or demo_banana_selected or fee_open_side or (purchase is None and focus_product)), "demo_banana_options": demo_banana_options or [], "demo_banana_selected": demo_banana_selected, "focus_product": focus_product, "focus_target": focus_target, "substitute_line": substitute_line, "substitute_store": substitute_store}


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


def render_demo(request, *args, **kwargs):
    return render(request, "storefront/demo.html", comparison_context(request, *args, **kwargs))
