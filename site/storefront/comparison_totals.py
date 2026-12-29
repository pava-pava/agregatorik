from agregatorik.model import rub
from agregatorik.stores import STORES

from .basket_presentation import comparison_side
from .offer_presentation import LIVE_STATUS_LABELS, basket_store_key


def _basket_summary(basket, needs, rows, live_stores):
    if live_stores and (state := live_stores[basket_store_key(basket)]["status"]) != "ready":
        return {"selected": 0, "known": 0, "sum": None, "failed": state == "failed",
                "coverage_label": LIVE_STATUS_LABELS[state], "sum_label": "—", "known_label": "Известно цен: 0"}
    side = comparison_side(basket_store_key(basket))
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


def _common_prices(baskets, needs, rows):
    rows_by_position = {row["position"]: row for row in rows}
    common = [i for i in range(len(needs)) if all(
        i not in basket.errors and basket.all_at(i)
        and not rows_by_position[i][comparison_side(key)].get("quantity_issue")
        and all(item.cost is not None for item in basket.all_at(i))
        for key, basket in baskets.items())]
    common_values = [{"key": key, "name": STORES[key].label,
                      "sum": rub(sum(item.cost for i in common for item in basket.all_at(i))) if common else None}
                     for key, basket in baskets.items()]
    return len(common), common_values


def comparison_totals(baskets, needs, rows, live_stores):
    common_count, common_values = _common_prices(baskets, needs, rows)
    summaries = {
        key: _basket_summary(basket, needs, rows, live_stores)
        for key, basket in baskets.items()
    }
    return common_count, common_values, summaries
