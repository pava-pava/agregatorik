from .basket_presentation import comparison_side
from .demo_comparison import demo_quantities
from .services.fees import (
    _fee_key, _fee_signature, _saved_test_fee_choices, basket_fee_review, demo_fee_signature, live_fee_signature,
)


def comparison_fee_reviews(request, baskets, summaries, *, purchase, live_stores, demo_needs, demo_offer_choices):
    fee_open_side = request.GET.get("fees_saved", request.GET.get("fees_error", ""))
    fee_error_side = request.GET.get("fees_error", "")
    fee_reviews = {}
    for store_key, basket in baskets.items():
        side = comparison_side(store_key)
        if purchase is None:
            signature = demo_fee_signature(
                demo_needs, store_key, demo_offer_choices, demo_quantities(request),
            )
        elif live_stores is not None:
            signature = live_fee_signature(purchase, live_stores[store_key]["snapshot"])
        else:
            signature = _fee_signature(purchase.address, purchase.text, _saved_test_fee_choices(purchase, store_key))
        key = _fee_key(purchase, store_key, live_stores is not None)
        fee_reviews[side] = basket_fee_review(
            request.session, key, basket, signature, product_sum=summaries[store_key]["sum"],
            check_quantity=live_stores is not None, show_feedback=fee_error_side == side,
        )
    return fee_open_side, fee_reviews


def attach_demo_fee_signatures(rows, fee_reviews, *, is_demo, demo_four):
    if is_demo:
        for row in rows:
            row["left_demo_signature"] = fee_reviews["left"]["signature"]
            row["right_demo_signature"] = fee_reviews["right"]["signature"]
    if demo_four:
        for row in rows:
            for card in row["cards"]:
                card["signature"] = fee_reviews[card["side"]]["signature"]
