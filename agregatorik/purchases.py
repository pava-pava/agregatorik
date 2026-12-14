"""Shared draft composition and quantity changes for chat and Mini App."""

import math
from dataclasses import replace

from .model import parse, size
from .service import Market
from .storage import DraftChanged
from .stores import LENTA, VV

STORES = (LENTA, VV)
STEPS = {"г": 100, "мл": 250, "шт": 1, "уп": 1}


def saved_item(offer):
    return {
        "pid": offer.pid, "name": offer.name[:78], "amount": offer.amount,
        "unit": offer.unit, "count": offer.count, "cost": offer.cost,
    }


def saved_selection(baskets, stale):
    selected = {}
    for basket in baskets:
        rows = {key: dict(item, unverified=True) for key, item in stale.get(basket.store, {}).items()}
        for i in range(len(basket.needs)):
            if offer := basket.at(i):
                rows[str(i)] = saved_item(offer)
        if rows:
            selected[basket.store] = rows
    return selected


def quantity_targets(need):
    step = STEPS[need.unit]
    minimum = need.amount - step
    maximum = need.amount + step
    limit = 100000 if need.unit in ("г", "мл") else 100
    return minimum if minimum > 0 else None, maximum if maximum <= limit else None


def draft_screen(draft):
    if draft is None:
        return None
    needs = parse(draft.body)
    selected = draft.state.get("selected", {})
    items, baskets = [], []
    for i, need in enumerate(needs):
        minus, plus = quantity_targets(need)
        items.append({
            "index": i, "name": need.query, "quantity": size(need.amount, need.unit),
            "minus": minus, "plus": plus,
        })
    for store in STORES:
        rows = []
        for i, need in enumerate(needs):
            item = selected.get(store, {}).get(str(i))
            if item is None:
                rows.append(None)
                continue
            rows.append({
                "name": item["name"], "quantity": size(item["amount"], item["unit"]),
                "cost": None if item.get("unverified") else item["cost"],
                "status": item.get("status", "Требуется проверка") if item.get("unverified") else "",
            })
        priced = [row["cost"] for row in rows if row is not None and row["cost"] is not None]
        baskets.append({
            "name": store, "subtotal": sum(priced) if priced else None, "priced": len(priced), "rows": rows,
        })
    return {
        "id": draft.id, "revision": draft.revision, "address": draft.address,
        "last_store": draft.state.get("store", ""), "items": items, "baskets": baskets,
    }


def update_quantity(lists, owner, draft, index, amount, revision):
    """Reprice just the changed row. An unavailable prior choice stays visible."""
    if revision != draft.revision:
        raise DraftChanged
    needs = parse(draft.body)
    if not 0 <= index < len(needs):
        raise ValueError("Такой позиции нет.")
    need = needs[index]
    if amount is None or amount not in quantity_targets(need):
        raise ValueError("Выберите допустимое количество.")
    needs[index] = replace(need, amount=amount)
    body = "; ".join(f"{n.query} {size(n.amount, n.unit)}" for n in needs)
    selected = {store: dict(rows) for store, rows in draft.state.get("selected", {}).items()}
    key = str(index)
    if draft.address and any(key in rows for rows in selected.values()):
        updated = {b.store: b for b in Market().compare([needs[index]], draft.address)}
    else:
        updated = {}
    for store, rows in selected.items():
        if not (old := rows.get(key)):
            continue
        basket = updated.get(store)
        choices = basket.choices[0] if basket else []
        match = next(
            (p for p in choices if p.pid == old["pid"] and p.unit == old["unit"]
             and math.isclose(p.amount * old["count"], old["amount"] * p.count)),
            None,
        )
        if match:
            rows[key] = saved_item(match)
        else:
            status = "Не удалось обновить" if basket and basket.errors else "Требуется проверка"
            rows[key] = dict(old, unverified=True, status=status)
    return lists.save_draft(owner, body, draft.address, dict(draft.state, selected=selected), draft)
