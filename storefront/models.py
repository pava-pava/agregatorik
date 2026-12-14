import uuid
from django.db import models

class Purchase(models.Model):
    owner = models.UUIDField(db_index=True)
    address = models.CharField(max_length=200, blank=True)
    text = models.TextField(blank=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated", "-id"]
