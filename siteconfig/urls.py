from django.urls import path
from storefront import views

urlpatterns = [
    path("", views.home, name="home"),
    path("healthz", views.health, name="health"),
    path("purchases/new/", views.new_purchase, name="new_purchase"),
    path("purchases/<int:purchase_id>/resume/", views.resume_purchase, name="resume_purchase"),
]
