import uuid
from django.conf import settings
from django.db import models
from agregatorik.stores import STORES, LIVE_CHOICE_KEYS

class Purchase(models.Model):
    owner = models.UUIDField(db_index=True)
    address = models.CharField(max_length=200, blank=True)
    text = models.TextField(blank=True)
    revision = models.PositiveBigIntegerField(default=0)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated", "-id"]


class PurchaseLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    purchase = models.ForeignKey(Purchase, related_name="lines", on_delete=models.CASCADE)
    position = models.PositiveIntegerField()
    text = models.CharField(max_length=4000)
    quantities = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["position", "id"]


class PurchaseConflict(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    purchase = models.ForeignKey(Purchase, related_name="conflicts", on_delete=models.CASCADE)
    address = models.CharField(max_length=200, blank=True)
    text = models.TextField(blank=True)
    base_revision = models.PositiveBigIntegerField(null=True, blank=True)
    catalog_choices = models.JSONField(default=list, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created", "id"]


class PurchaseOfferChoice(models.Model):
    LIVE_STORES = LIVE_CHOICE_KEYS
    STORE_CHOICES = [(spec.id, spec.label) for spec in STORES.values()] + [
        (LIVE_CHOICE_KEYS[spec.id], spec.label + " · живой каталог") for spec in STORES.values()
    ]
    line = models.ForeignKey(PurchaseLine, related_name="offer_choices", on_delete=models.CASCADE)
    store = models.CharField(max_length=8, choices=STORE_CHOICES)
    offer_key = models.CharField(max_length=40)
    revision = models.PositiveBigIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["line", "store"], name="unique_line_store_offer_choice")]


class PurchaseStoreSearch(models.Model):
    STORE_CHOICES = [(spec.id, spec.label) for spec in STORES.values()]
    STATUS_CHOICES = [
        ("pending", "Выполняется"),
        ("ready", "Результат принят"),
        ("failed", "Сбой"),
    ]

    purchase = models.ForeignKey(Purchase, related_name="store_searches", on_delete=models.CASCADE)
    store = models.CharField(max_length=8, choices=STORE_CHOICES)
    request_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    revision = models.PositiveBigIntegerField()
    status = models.CharField(max_length=8, choices=STATUS_CHOICES, default="pending")
    failure_code = models.CharField(max_length=20, blank=True)
    last_success_request_id = models.UUIDField(null=True, blank=True)
    last_success_revision = models.PositiveBigIntegerField(null=True, blank=True)
    last_success_payload = models.JSONField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    handoff = models.JSONField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["purchase", "store"], name="unique_purchase_store_search")]


class AccountOwner(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    owner_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    addresses = models.JSONField(default=list)
    primary_address = models.CharField(max_length=200, blank=True)
