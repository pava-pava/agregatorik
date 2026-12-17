from django.urls import path
from storefront import account_views, handoff_views, views

urlpatterns = [
    path("", views.home, name="home"),
    path("account/login/", account_views.account_login, name="account_login"),
    path("account/register/", account_views.account_register, name="account_register"),
    path("account/import/", account_views.import_guest_purchase, name="import_guest_purchase"),
    path("account/logout/", account_views.account_logout, name="account_logout"),
    path("catalog/lenta/", views.public_catalog_search, {"store": "lenta"}, name="lenta_catalog_search"),
    path("catalog/vkusvill/", views.public_catalog_search, {"store": "vv"}, name="vkusvill_catalog_search"),
    path("compare-test/", views.compare_test, name="compare_test"),
    path("demo/", views.demo, name="demo"),
    path("demo/bananas/choose/", views.choose_demo_banana, name="choose_demo_banana"),
    path("demo/offers/choose/", views.choose_demo_test_offer, name="choose_demo_test_offer"),
    path("demo/fees/", views.delivery_fees, name="demo_delivery_fees"),
    path("purchases/<int:purchase_id>/comparison/", views.purchase_comparison, name="purchase_comparison"),
    path("purchases/<int:purchase_id>/comparison/fees/", views.delivery_fees, name="purchase_delivery_fees"),
    path("purchases/<int:purchase_id>/comparison/refresh/", views.refresh_comparison, name="refresh_comparison"),
    path("purchases/<int:purchase_id>/comparison/live/refresh/", views.refresh_live_comparison, name="refresh_live_comparison"),
    path("purchases/<int:purchase_id>/comparison/live/choose/", views.choose_live_offer, name="choose_live_offer"),
    path("purchases/<int:purchase_id>/comparison/live/<str:store>/handoff/", handoff_views.seller_handoff, name="seller_handoff"),
    path("purchases/<int:purchase_id>/lines/<uuid:line_id>/", views.change_line, name="change_line"),
    path("purchases/<int:purchase_id>/offers/choose/", views.choose_test_offer, name="choose_test_offer"),
    path("healthz", views.health, name="health"),
    path("purchases/new/", views.new_purchase, name="new_purchase"),
    path("purchases/<int:purchase_id>/resume/", views.resume_purchase, name="resume_purchase"),
]
