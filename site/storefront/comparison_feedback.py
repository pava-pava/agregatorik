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
