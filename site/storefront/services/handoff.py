import uuid
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from decimal import Decimal

from django.db.models import F, QuerySet
from django.utils import timezone

from agregatorik.model import Basket, Offer, offer, rub, size
from agregatorik.service import Market
from agregatorik.stores import Client, LENTA, VV, STORES, StoreError
from ..models import PurchaseStoreSearch
from .fees import _fee_key, live_fee_signature
from .quantities import extra_need
from .store_searches import StoreSearchSnapshot, fresh_live_snapshot


SELLERS = {spec.id: spec.label for spec in STORES.values() if spec.handoff}
_REVIEW_TTL_SECONDS = 15 * 60
_CHECKING_TIMEOUT_SECONDS = 8 * 60
_SENDING_TIMEOUT_SECONDS = 2 * 60


@dataclass(frozen=True)
class HandoffContext:
    snapshot: StoreSearchSnapshot | None
    slots: QuerySet
    slot: PurchaseStoreSearch | None
    session_key: str
    fees: list[int | None]
    fee_version: str | None
    state: dict | None
    now: float
    current: bool | None
    busy: bool | None


def load_handoff_context(session, purchase, buyer, store):
    snapshot = fresh_live_snapshot(buyer, purchase, store)
    slots = PurchaseStoreSearch.objects.filter(
        purchase_id=purchase.pk, purchase__owner=buyer, purchase__revision=purchase.revision,
        store=store, status="ready", revision=purchase.revision,
        request_id=F("last_success_request_id"), last_success_revision=purchase.revision,
        last_success_at__gte=timezone.now() - timedelta(minutes=15),
    )
    fee_key = _fee_key(purchase, store, True)
    session_key = fee_key + ":handoff"
    fee_info = session.get(fee_key, {})
    signature = live_fee_signature(purchase, snapshot)
    has_fees = fee_info.get("signature") == signature
    fees = fee_info["fees"] if has_fees else [None, None, None]
    fee_version = fee_info.get("version") if has_fees else None
    slot = slots.filter(request_id=snapshot.ticket.request_id).first() if snapshot else None
    if slot:
        # A concurrent offer choice can change the payload without changing the search UUID.
        if slot.last_success_payload.get("picks", {}) != {
            str(index): pick for index, pick in snapshot.basket.picks.items()
        } or slot.last_success_payload.get("extras", {}) != {
            str(index): [asdict(item) for item in items] for index, items in snapshot.basket.extras.items()
        }:
            slot = None
        else:
            slots = slots.filter(pk=slot.pk, last_success_payload=slot.last_success_payload)
    state = slot.handoff if slot else None
    now = timezone.now().timestamp()
    current = (state and state.get("fee_version") == fee_version and state["fees_at_check"] == fees
               and now - state["created"] < _REVIEW_TTL_SECONDS)
    busy = state and (
        state["status"] == "checking" and now - state["started"] < _CHECKING_TIMEOUT_SECONDS
        or state["status"] == "sending" and now - state["started"] < _SENDING_TIMEOUT_SECONDS
    )
    return HandoffContext(
        snapshot=snapshot, slots=slots, slot=slot, session_key=session_key,
        fees=fees, fee_version=fee_version, state=state, now=now, current=current, busy=busy,
    )


def handoff_page_context(session, purchase, store, handoff, *, message=""):
    review = handoff.state if handoff.current else None
    saved = session.get(handoff.session_key, {})
    link = saved.get("link") if review and review["status"] == "sent" and saved.get("id") == review["id"] else ""
    return {
        "purchase": purchase, "store": store, "seller": SELLERS[store], "review": review,
        "link": link, "available": handoff.slot is not None, "busy": handoff.busy, "message": message,
    }


def review_handoff(session, purchase, source, handoff):
    """Return a conflict message if the review cannot be started or saved."""
    busy, now = handoff.busy, handoff.now
    fees, fee_version = handoff.fees, handoff.fee_version
    slots, state, session_key = handoff.slots, handoff.state, handoff.session_key
    if busy:
        return "Проверка или передача уже выполняется. Обновите страницу через несколько секунд."
    pending = {
        "id": uuid.uuid4().hex, "status": "checking", "created": now, "started": now,
        "fees_at_check": fees, "fee_version": fee_version,
    }
    claim = slots.filter(handoff=state) if state else slots.filter(handoff__isnull=True)
    if not claim.update(handoff=pending):
        return "Состав изменился. Вернитесь к сравнению и повторите проверку."
    session.pop(session_key, None)
    try:
        data = recheck(purchase, source, fees)
    except (StoreError, AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
        data = {"issue": "Сеть не подтвердила состав. Повторите проверку.", "rows": []}
    checked = {**pending, **data, "status": "reviewed", "created": timezone.now().timestamp()}
    if not slots.filter(handoff=pending).update(handoff=checked):
        return "Состав изменился во время проверки. Вернитесь к сравнению."
    return ""


def confirm_handoff(session, store, source, handoff, review_id):
    """Claim the review before requesting a seller link and save it for this session."""
    state, current, now = handoff.state, handoff.current, handoff.now
    slots, fees, session_key = handoff.slots, handoff.fees, handoff.session_key
    if not current or review_id != state["id"]:
        return "Подтверждение устарело. Проверьте состав заново."
    if state["status"] in ("sending", "sent", "failed"):
        return ""
    if state["status"] != "reviewed" or state["issue"] or not state["offers"]:
        return "Состав пока нельзя передать."

    sending = {**state, "status": "sending", "started": now}
    if not slots.filter(handoff=state).update(handoff=sending):
        return ""
    selected = [Offer(**item) for item in state["offers"]]
    basket = Basket(SELLERS[store], source.needs, [[item] for item in selected], fees=fees)
    try:
        link = Market().share(basket)
    except (StoreError, AttributeError, KeyError, TypeError, ValueError):
        slots.filter(handoff=sending).update(handoff={**sending, "status": "failed"})
    else:
        if slots.filter(handoff=sending).update(handoff={**sending, "status": "sent"}):
            session[session_key] = {"id": state["id"], "link": link}
    return ""


def _recheck_article(client, seller, store_id, articles, need, chosen):
    current = None
    issue = "Позиция не подобрана."
    if chosen:
        if chosen.pid not in articles:
            try:
                articles[chosen.pid] = (
                    client.details(chosen.pid, store_id) if seller == LENTA
                    else client.call("vkusvill_product_details", id=chosen.pid)
                )
            except (StoreError, KeyError, TypeError, ValueError):
                articles[chosen.pid] = {}
        raw = articles[chosen.pid]
        issue = "Не удалось подтвердить выбранный товар, его цену или количество."
        try:
            if isinstance(raw, dict) and type(raw.get("id")) is int and raw["id"] == chosen.pid:
                if seller == VV and raw["price"].get("currency") != "RUB":
                    raise ValueError("unexpected currency")
                if seller == VV:
                    raw = {**raw, "available_quantity": None}
                target = extra_need(need, chosen) if chosen.unit != need.unit else need
                current = offer(seller, target, raw)
        except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
            current = None
        if current and (current.count, current.amount, current.unit, current.weighted) != (
            chosen.count, chosen.amount, chosen.unit, chosen.weighted
        ):
            current = None
            issue = "Фасовка или единица продажи изменилась. Выберите товар заново."
        if current and chosen.stock is not None and current.count > chosen.stock:
            issue = "Недостаточно товара для выбранного количества."
            current = replace(current, cost=None)
        if current and seller == VV and chosen.promotion and not current.promotion:
            issue = "Условия прежней скидки не подтверждены."
            current = replace(current, cost=None)
    return current, issue


def _recheck_row(seller, need, chosen, current, issue):
    amount = ""
    if current:
        if current.weighted:
            amount = size(current.amount, current.unit)
            if seller == LENTA:
                amount += f" · порций: {current.count:g}"
        else:
            amount = f"Упаковок: {current.count:g}"
            if current.unit != "уп":
                amount += f" · всего {size(current.amount, current.unit)}"
    return {
        "need": need.label(),
        "name": current.name if current else chosen.name if chosen else "",
        "amount": amount,
        "old_price": rub(chosen.cost) if chosen and chosen.cost is not None else "",
        "price": rub(current.cost) if current and current.cost is not None else "",
        "changed": bool(current and chosen.cost != current.cost),
        "issue": issue if issue and (current is None or current.cost is None) else "",
    }


def _apply_rechecked_prices(rows, source, basket):
    for index, row in enumerate(rows):
        current = basket.at(index)
        row["price"] = rub(current.cost) if current and current.cost is not None else ""
        row["changed"] = bool(current and source.at(index).cost != current.cost)
        if current and current.cost is not None:
            row["issue"] = ""
        elif current:
            row["issue"] = "Цена не подтверждена."


def _sale_limit_issue(seller, basket, articles, issue):
    if seller == LENTA:
        for article_id, count in basket.quantities.items():
            limits = articles[article_id].get("saleLimit") or {}
            minimum, maximum, step = limits.get("min"), limits.get("max"), limits.get("step")
            if ((minimum is not None and count < minimum) or (maximum is not None and count > maximum)
                    or (step and Decimal(str(count)) % Decimal(str(step)))):
                issue = "Суммарное количество одного из товаров выходит за лимит продажи."
                break
    if len(basket.quantities) > 100:
        issue = "В ссылке продавца может быть до 100 разных товаров."
    return issue


def _recheck_result(address, rows, basket, fees, issue):
    # Fees were checked for the original composition. A price change can change the tariff.
    fees_current = not any(row["changed"] or row["issue"] for row in rows)
    return {
        "address": address,
        "rows": rows,
        "issue": issue,
        "subtotal": rub(basket.subtotal) if any(row["price"] for row in rows) else "",
        "fees": [rub(value) if fees_current and value is not None else "" for value in fees],
        "total": rub(basket.total) if fees_current and not issue and basket.total is not None else "",
        "stock_unknown": any(item.stock is None for item in basket.selected),
        "offers": [asdict(item) for item in basket.selected] if not issue else [],
    }


def recheck(purchase, source, fees):
    """Reprice the exact chosen articles. A different pack needs a new choice."""
    seller = SELLERS[source.store]
    client = Client(seller)
    address = purchase.address.strip()
    if not address:
        raise StoreError("Сохраните адрес списка.")
    store_id = None
    if seller == LENTA:
        lookup = address if "москва" in address.casefold() else f"Москва, {address}"
        store_id, address = client.resolve(lookup)
        if "москва" not in address.casefold():
            raise StoreError("Не удалось подтвердить московский адрес.")

    articles = {}
    rows = []
    choices = []
    for index, need in enumerate(source.needs):
        chosen = source.at(index)
        current, issue = _recheck_article(client, seller, store_id, articles, need, chosen)

        choices.append([current] if current else [])
        rows.append(_recheck_row(seller, need, chosen, current, issue))

    basket = Basket(seller, source.needs, choices, fees=fees)
    _apply_rechecked_prices(rows, source, basket)
    issue = basket.issue or next((row["issue"] for row in rows if row["issue"]), "")
    issue = _sale_limit_issue(seller, basket, articles, issue)
    return _recheck_result(address, rows, basket, fees, issue)
