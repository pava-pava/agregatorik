import uuid
from django.db import models

class Purchase(models.Model):
    owner = models.UUIDField(db_index=True)
    address = models.CharField(max_length=200, blank=True)
    text = models.TextField(blank=True)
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
