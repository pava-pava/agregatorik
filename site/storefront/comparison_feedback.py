import uuid

from django.http import Http404
from django.shortcuts import get_object_or_404

from .models import PurchaseLine


def comparison_edit_state(request, purchase, line_ids):
    edit_line = request.GET.get("edit_line", "")
    feedback = request.session.pop("line_feedback", {})
    if edit_line:
        try:
            edit_line = str(uuid.UUID(edit_line))
        except (ValueError, AttributeError) as exc:
            raise Http404 from exc
        get_object_or_404(PurchaseLine, pk=edit_line, purchase=purchase)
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
    return {
        "edit_line": edit_line,
        "line_feedback": feedback,
        "updated_line": updated_line,
        "updated_kind": updated_kind,
    }


def active_test_substitute(query, line_ids):
    store = query.get("store", "")
    line_id = query.get("substitute", "")
    if store not in ("vv", "lenta") or line_id not in line_ids:
        return "", ""
    return store, line_id


def comparison_feedback(
    session, purchase, *, edit_line, line_feedback, focus_product,
    fee_open_side, fee_reviews, updated_line, restore_focus,
):
    if line_feedback is None:
        line_feedback = {}
    if edit_line:
        line = purchase.lines.get(pk=edit_line)
        line_feedback.setdefault("value", line.text)
    focus_target = f"fees-result-{fee_open_side}" if fee_open_side in fee_reviews else ""
    quantity_feedback = session.pop("quantity_feedback", {})
    if purchase is None or quantity_feedback.get("purchase") != purchase.pk:
        quantity_feedback = {}
    return {
        "line_feedback": line_feedback,
        "quantity_feedback": quantity_feedback,
        "focus_target": focus_target,
        "announce_result": bool(
            updated_line or restore_focus or fee_open_side or (purchase is None and focus_product)
        ),
    }
