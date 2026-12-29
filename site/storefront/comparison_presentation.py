from django.utils import timezone
from django.shortcuts import render
from .basket_presentation import comparison_basket_overview
from .comparison_fee_presentation import attach_demo_fee_signatures, comparison_fee_reviews
from .comparison_feedback import comparison_feedback
from .comparison_rows import comparison_rows
from .comparison_totals import comparison_totals
from .demo_comparison import load_demo_offer_choices


def comparison_context(
    request, needs, lenta, vv, *, purchase=None, line_ids=None,
    edit_line="", line_feedback=None, snapshot="", edit_available=False,
    updated_line="", alternative_rows=None, offer_revision=None, updated_kind="",
    issues_only=False, restore_focus=False, offer_metadata=None,
    focus_product="", substitute_line="", substitute_store="", choice_options=None,
    demo_offer_choices=None, live_stores=None, demo_baskets=None,
    demo_base_needs=None, demo_original_lenta=None,
):
    baskets = demo_baskets or {"lenta": lenta, "vv": vv}
    rows = comparison_rows(
        request, needs, lenta, vv, baskets,
        purchase=purchase, line_ids=line_ids, alternative_rows=alternative_rows,
        offer_metadata=offer_metadata, live_stores=live_stores, choice_options=choice_options,
        demo_baskets=demo_baskets, demo_base_needs=demo_base_needs, demo_original_lenta=demo_original_lenta,
        demo_offer_choices=demo_offer_choices,
        substitute_line=substitute_line, substitute_store=substitute_store, focus_product=focus_product,
    )
    unresolved_count = sum(row["unresolved"] for row in rows)

    common_count, common_values, summaries = comparison_totals(baskets, needs, rows, live_stores)
    common_lenta = common_values[0]["sum"]
    common_vv = common_values[1]["sum"]
    lenta_summary, vv_summary = summaries["lenta"], summaries["vv"]
    demo_offer_choices = demo_offer_choices or (load_demo_offer_choices(request, needs) if purchase is None else {})
    fee_open_side, fee_reviews = comparison_fee_reviews(
        request, baskets, summaries, purchase=purchase, live_stores=live_stores,
        demo_needs=demo_base_needs or needs, demo_offer_choices=demo_offer_choices,
    )
    attach_demo_fee_signatures(rows, fee_reviews, is_demo=purchase is None, demo_four=bool(demo_baskets))
    basket_reviews, store_summaries = comparison_basket_overview(
        baskets, summaries, rows=rows, needs=needs, line_ids=line_ids, choice_options=choice_options,
        is_demo=purchase is None, is_live=live_stores is not None, demo_baskets=demo_baskets,
        demo_base_needs=demo_base_needs, demo_offer_choices=demo_offer_choices,
        substitute_line=substitute_line, substitute_store=substitute_store,
        fee_reviews=fee_reviews, fee_open_side=fee_open_side,
    )
    feedback = comparison_feedback(
        request.session, purchase, edit_line=edit_line, line_feedback=line_feedback,
        focus_product=focus_product, fee_open_side=fee_open_side,
        fee_reviews=fee_reviews, updated_line=updated_line, restore_focus=restore_focus,
    )
    generated_at = timezone.localtime(timezone.now()) if purchase is not None else None
    return {
        **feedback,
        "purchase": purchase,
        "generated_at": generated_at,
        "live_stores": live_stores,
        "demo_four": bool(demo_baskets),
        "rows": rows,
        "unresolved_count": unresolved_count,
        "store_summaries": store_summaries,
        "lenta": lenta_summary,
        "vv": vv_summary,
        "basket_reviews": basket_reviews,
        "common_count": common_count,
        "common_values": common_values,
        "common_lenta": common_lenta,
        "common_vv": common_vv,
        "edit_line": edit_line,
        "edit_available": edit_available,
        "snapshot": snapshot,
        "offer_revision": offer_revision,
        "updated_line": updated_line,
        "updated_kind": updated_kind,
        "issues_only": issues_only,
        "restore_focus": restore_focus,
        "focus_product": focus_product,
        "substitute_line": substitute_line,
        "substitute_store": substitute_store,
        "demo_banana_options": [],
        "demo_banana_selected": None,
    }


def render_demo(request, *args, **kwargs):
    return render(request, "storefront/demo.html", comparison_context(request, *args, **kwargs))
