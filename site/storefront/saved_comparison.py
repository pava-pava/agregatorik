from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP

from agregatorik.model import Basket, Offer, rub, split_list
from agregatorik.stores import LENTA, VV

from .catalog import catalog_offer
from .demo import for_list, test_substitute
from .services.quantities import DEMO_BASE, common_quantity_basis, common_quantity_count, effective_needs, removal_key
from .services.store_searches import fresh_live_snapshot, read_store_search_status


def saved_comparison_lines(purchase, needs):
    lines = list(purchase.lines.all())
    expected_text = split_list(purchase.text)
    if [line.text for line in lines] != expected_text or len(lines) != len(needs):
        return lines, []
    return lines, [str(line.pk) for line in lines]


def saved_live_comparison(purchase, needs, current_owner):
    live_stores = {}
    baskets = []
    for store, label in (("lenta", LENTA), ("vv", VV)):
        snapshot = fresh_live_snapshot(current_owner, purchase, store)
        status = read_store_search_status(owner_id=current_owner, purchase_id=purchase.pk, store=store)
        state = "ready" if snapshot else status.status if status else "idle"
        if not snapshot and state == "ready":
            state = "expired"
        live_stores[store] = {"snapshot": snapshot, "status": state}
        if snapshot:
            baskets.append(replace(snapshot.basket, store=label))
        else:
            baskets.append(Basket(label, needs, [[] for _ in needs]))
    return baskets, live_stores


def saved_test_comparison(purchase, needs, lines):
    _, lenta, vv = for_list(needs)
    lines_by_position = {line.position: line for line in lines}
    choices_by_position = {}
    for pos, line in lines_by_position.items():
        for choice in line.offer_choices.filter(revision=purchase.revision, store__in=("lenta", "vv")):
            choices_by_position[(pos, choice.store)] = choice.offer_key
    alternative_rows = {}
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
                option = test_substitute(base_need, key, pos, store)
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
                option = test_substitute(needs[pos], key, pos, store)
                alternative_rows[(pos, store)] = {"key": key, "selected": True, **option}
    choice_options = {
        str(line.pk): {store: choices_by_position.get((pos, store), "") for store in ("lenta", "vv")}
        for pos, line in lines_by_position.items()
    }
    return lenta, vv, alternative_rows, choice_options
