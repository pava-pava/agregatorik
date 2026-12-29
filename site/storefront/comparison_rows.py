from dataclasses import replace
from math import ceil

from agregatorik.model import rub, size
from agregatorik.stores import STORES

from .basket_presentation import comparison_side
from .demo_comparison import demo_common_count, demo_quantities, demo_weight_need, test_substitute_options
from .offer_presentation import analog_card, offer_card
from .services.quantities import DEMO_BASE, common_quantity_basis, common_quantity_count, quantity_control


def comparison_rows(
    request, needs, lenta, vv, baskets, *, purchase, line_ids, alternative_rows,
    offer_metadata, live_stores, choice_options, demo_baskets, demo_base_needs,
    demo_original_lenta, demo_offer_choices, substitute_line, substitute_store, focus_product,
):
    def details(basket, index, extra=None):
        return offer_card(
            basket, index, needs[index], purchase=purchase, offer_metadata=offer_metadata,
            live_stores=live_stores, demo_baskets=demo_baskets, extra=extra,
        )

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
            right_substitutes = test_substitute_options(
                substitute_need, i, "vv", i == len(needs) - 1, right.get("cost"), right_quantity_factor,
            )
            left_substitutes = test_substitute_options(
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
                     "demo_banana": False,
                     "position": position,
                     "demo_substitute": purchase is None,
                     "left_demo_substitute_open": purchase is None and str(position) == str(substitute_line) and substitute_store == "lenta",
                     "right_demo_substitute_open": purchase is None and str(position) == str(substitute_line) and substitute_store == "vv",
                     "left_demo_substitute_options": left_substitutes,
                     "right_demo_substitute_options": right_substitutes,
                     "left_demo_selected_key": left_selected_key,
                     "right_demo_selected_key": right_selected_key,
                     "banana_choice_open": False,
                     "banana_selected": False,
                     "focus": str(i + 1) == str(focus_product),
                     "unresolved": left["unresolved"] or right["unresolved"]})
        if demo_baskets:
            row = rows[-1]
            row["quantity_common"] = quantity_control(demo_quantities(request).get("all", {}).get(str(i), demo_common_count(demo_original_lenta, i)),
                                                      "г" if demo_weight_need(need) else "шт")
            cards = []
            for key, basket in baskets.items():
                side = comparison_side(key)
                card = row.get(side) if side in ("left", "right") else details(basket, i)
                row[side] = card
                selected = selected_keys.get(key, "")
                offer = basket.at(i)
                overridden = str(i) in demo_quantities(request).get(key, {})
                amount = offer.amount if offer and overridden else need.amount
                candidate_factor = amount / substitute_need.amount
                if not demo_weight_need(need):
                    candidate_factor = max(1, ceil(candidate_factor))
                options = test_substitute_options(substitute_need, i, key, i == len(needs) - 1,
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
    return rows


def _live_substitute_options(basket, index):
    if basket.picks.get(index, 0) is None:
        return []
    current = basket.at(index)
    alternatives = []
    selected_ids = {offer.pid for offer in basket.all_at(index)}
    for candidate in basket.choices[index]:
        if candidate.pid in selected_ids:
            continue
        option = analog_card(candidate)
        if current and current.cost is not None and candidate.cost is not None:
            delta = candidate.cost - current.cost
            option["price_direction"] = "up" if delta > 0 else "down" if delta < 0 else "equal"
            option["price_difference"] = rub(abs(delta))
            option["price_difference_description"] = f"{'Дороже' if delta > 0 else 'Дешевле'} на {rub(abs(delta))}"
        alternatives.append(option)
    return alternatives
