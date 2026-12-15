import uuid
from django.db import models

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

    class Meta:
        ordering = ["position", "id"]


class PurchaseConflict(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    purchase = models.ForeignKey(Purchase, related_name="conflicts", on_delete=models.CASCADE)
    address = models.CharField(max_length=200, blank=True)
    text = models.TextField(blank=True)
    base_revision = models.PositiveBigIntegerField(null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created", "id"]


class PurchaseOfferChoice(models.Model):
    STORE_CHOICES = [("lenta", "Лента"), ("vv", "ВкусВилл")]
    line = models.ForeignKey(PurchaseLine, related_name="offer_choices", on_delete=models.CASCADE)
    store = models.CharField(max_length=8, choices=STORE_CHOICES)
    offer_key = models.CharField(max_length=40)
    revision = models.PositiveBigIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["line", "store"], name="unique_line_store_offer_choice")]
