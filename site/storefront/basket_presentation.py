from agregatorik.stores import STORES, store_spec

from .demo import test_substitute


def comparison_side(store):
    return {"lenta": "left", "vv": "right"}.get(store, store)


def basket_composition(
    store, summary_data, side, *, rows, needs, line_ids, choice_options, is_demo,
    is_live, demo_baskets, demo_base_needs, demo_offer_choices,
    substitute_line, substitute_store, fees, fees_open,
):
    products, missing = [], []
    store_key = store_spec(store).id
    for row in rows:
        offer_details = row[side]
        position = row["id"] - 1
        line_id = line_ids[position] if line_ids and position < len(line_ids) else ""
        selected_key = (choice_options or {}).get(line_id, {}).get(store_key, "") if line_id else ""
        if is_live:
            selected_key = row["left_demo_selected_key" if side == "left" else "right_demo_selected_key"]
        options = row[f"{side}_options"] if demo_baskets else row["left_substitute_options" if side == "left" else "substitute_options"]
        action = not offer_details.get("removed") and offer_details.get("action") != "retry"
        picker = {
            "demo_substitute": is_demo and action,
            "substitute_store": store_key,
            "position": position,
            "substitute_options": options if action else [],
            "selected_key": ((demo_offer_choices or {}).get(store_key, {}).get(str(position), "") if is_demo else selected_key) if action else "",
            "demo_substitute_open": action and is_demo and str(position) == str(substitute_line) and substitute_store == store_key,
            "substitute_open": action and bool(line_id and line_id == substitute_line and substitute_store == store_key),
            "line_id": line_id,
            "substitute_signature": fees["signature"],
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
            selected_option = test_substitute(demo_base_needs[position] if demo_baskets else needs[position], selected_key, position, store) if selected_key and not is_live else None
            products.append({
                "label": row["label"],
                "offer_name": offer_details.get("name") if is_live or demo_baskets else selected_option["name"] if selected_option else "",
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
        "key": store_key,
        "side": side,
        "selected": summary_data["selected"],
        "total": len(needs),
        "remaining": max(0, len(needs) - summary_data["selected"]),
        "has_issues": any(row[side].get("unresolved") for row in rows),
        "known_count": summary_data["known"],
        "known_sum": summary_data["sum"],
        "products": products,
        "missing": missing,
        "fees": fees,
        "fees_open": fees_open,
    }


def comparison_basket_overview(
    baskets, summaries, *, rows, needs, line_ids, choice_options, is_demo, is_live,
    demo_baskets, demo_base_needs, demo_offer_choices, substitute_line, substitute_store,
    fee_reviews, fee_open_side,
):
    basket_reviews = []
    for key, basket in baskets.items():
        side = comparison_side(key)
        basket_reviews.append(basket_composition(
            basket.store, summaries[key], side, rows=rows, needs=needs, line_ids=line_ids,
            choice_options=choice_options, is_demo=is_demo, is_live=is_live,
            demo_baskets=demo_baskets, demo_base_needs=demo_base_needs, demo_offer_choices=demo_offer_choices,
            substitute_line=substitute_line, substitute_store=substitute_store,
            fees=fee_reviews[side], fees_open=fee_open_side == side,
        ))
    store_summaries = [{"key": key, "side": comparison_side(key), "name": STORES[key].label, **totals}
                       for key, totals in summaries.items()]
    return basket_reviews, store_summaries
