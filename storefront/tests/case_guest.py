from django.test import TestCase, Client
from storefront.models import Purchase

class GuestPurchaseTests(TestCase):
    def test_saves_and_restores_guest_purchase(self):
        c = Client()
        result = c.post("/", {"address": "Тверская 13", "text": "молоко 2 л\nяйца 10 шт"})
        self.assertContains(result, "Распознали продукты")
        page = c.get("/")
        self.assertContains(page, "Тверская 13")
        self.assertContains(page, "молоко 2 л")
        self.assertNotContains(Client().get("/"), "Тверская 13")

    def test_invalid_input_is_preserved(self):
        c = Client()
        result = c.post("/", {"address": "Тверская 13", "text": "123"})
        self.assertContains(result, "Проверьте название")
        self.assertContains(c.get("/"), "123")

    def test_new_purchase_keeps_previous(self):
        c = Client()
        c.post("/", {"address": "Тверская 13", "text": "молоко"})
        c.post("/purchases/new/")
        self.assertEqual(Purchase.objects.count(), 2)
        self.assertNotContains(c.get("/"), "Тверская 13")

    def test_health(self):
        self.assertEqual(Client().get("/healthz").content, b"ok")
