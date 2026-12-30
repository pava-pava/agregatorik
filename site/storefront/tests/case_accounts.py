from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from storefront.models import AccountOwner, Purchase, PurchaseOfferChoice


class IssuedAccountTests(TestCase):
    password = "test-django-pass-992"
    login_url = "/account/login/"
    import_url = "/account/import/"

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="issued", password=self.password)
        self.account = AccountOwner.objects.create(
            user=self.user, addresses=[{"address": "Арбат, 15", "label": "Работа"}],
            primary_address="Арбат, 15",
        )
        self.previous = Purchase.objects.create(owner=self.account.owner_id, text="Бананы 1 кг",
                                                address="Арбат, 15", revision=1)

    def signin(self, client, **fields):
        return client.post(self.login_url, {"username": self.user.username, "password": self.password, **fields})

    def guest_purchase(self):
        result = self.client.post("/", {
            "text": "Молоко 930 мл", "address": "Тверская, 13", "intent": "compare",
            "catalog_choice": "0:lenta:catalog-milk-930",
        })
        return Purchase.objects.get(owner=self.client.session["site_owner"]), result["Location"].split("?", 1)[0]

    def test_rejected_address_deletion_preserves_account_address_book(self):
        self.client.force_login(self.user)
        foreign_purchase = Purchase.objects.create(owner="11111111-1111-4111-8111-111111111111")
        for purchase_id in ("invalid", foreign_purchase.pk, foreign_purchase.pk + 1):
            with self.subTest(purchase_id=purchase_id):
                response = self.client.post("/", {"delete_address": "Арбат, 15", "purchase_id": purchase_id})
                self.assertEqual(response.status_code, 404)
                self.account.refresh_from_db()
                self.assertEqual(self.account.addresses, [{"address": "Арбат, 15", "label": "Работа"}])
                self.assertEqual(self.account.primary_address, "Арбат, 15")

    def test_import_moves_current_list_once_and_restores_it_in_a_second_session(self):
        purchase, url = self.guest_purchase()
        old_guest_cookie = self.client.session.session_key
        response = self.signin(self.client, purchase_id=purchase.pk, revision=purchase.revision,
                               text="Молоко 930 мл\nЯйца 10 шт", address=purchase.address)
        self.assertEqual(response.json()["next"], self.import_url)
        self.assertNotEqual(self.client.session.session_key, old_guest_cookie)
        preview = self.client.get(self.import_url)
        self.assertContains(preview, "Яйца 10 шт")
        self.assertContains(preview, "Тверская, 13")
        self.assertEqual(self.client.get(url).status_code, 404)
        purchase.refresh_from_db()
        self.assertNotEqual(purchase.owner, self.account.owner_id)

        self.assertRedirects(self.client.post(self.import_url, {"decision": "add"}), "/")
        self.assertRedirects(self.client.post(self.import_url, {"decision": "add"}), "/")
        purchase.refresh_from_db()
        self.assertEqual(purchase.owner, self.account.owner_id)
        self.assertEqual(Purchase.objects.filter(owner=self.account.owner_id).count(), 2)
        self.assertEqual(PurchaseOfferChoice.objects.get().revision, purchase.revision)
        self.previous.refresh_from_db()
        self.assertEqual(self.previous.text, "Бананы 1 кг")
        self.assertContains(self.client.get("/"), "Арбат, 15")
        other = Client()
        self.assertEqual(self.signin(other).json()["next"], "/")
        self.assertContains(other.get(url), "89 ₽")
        self.client.post("/account/logout/")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertContains(other.get(url), "89 ₽")
        self.assertEqual(self.signin(self.client).status_code, 200)
        self.assertContains(self.client.get(url), "89 ₽")

    def test_conflict_restores_catalog_choice_in_another_account_session(self):
        purchase = Purchase.objects.create(owner=self.account.owner_id, address="Арбат, 15",
                                           text="Молоко 930 мл", revision=1)
        first = Client()
        second = Client()
        first.force_login(self.user)
        second.force_login(self.user)
        first.get(f"/?purchase_id={purchase.pk}")
        second.get(f"/?purchase_id={purchase.pk}")

        second.post("/", {
            "purchase_id": purchase.pk, "revision": purchase.revision,
            "address": purchase.address, "text": "Молоко 930 мл\nХлеб 400 г", "intent": "save",
        })
        purchase.refresh_from_db()
        stale = first.post("/", {
            "purchase_id": purchase.pk, "revision": 1,
            "address": purchase.address, "text": "Молоко 930 мл", "intent": "compare",
            "catalog_choice": ["0:lenta:catalog-milk-930"],
        })
        conflict = Purchase.objects.get(pk=purchase.pk).conflicts.get()

        second.post("/", {
            "purchase_id": purchase.pk, "revision": purchase.revision,
            "conflict_id": conflict.pk, "intent": "resolve_conflict",
        })

        purchase.refresh_from_db()
        choice = PurchaseOfferChoice.objects.get(line__purchase=purchase, store="lenta")
        self.assertIn(f"conflict={conflict.pk}", stale["Location"])
        self.assertEqual(choice.offer_key, "catalog-milk-930")

    def test_skip_and_stale_preview_keep_the_guest_purchase_separate(self):
        purchase, _ = self.guest_purchase()
        guest_owner = purchase.owner
        self.signin(self.client, purchase_id=purchase.pk, revision=purchase.revision)
        Purchase.objects.filter(pk=purchase.pk).update(revision=purchase.revision + 1)
        self.assertEqual(self.client.post(self.import_url, {"decision": "add"}).status_code, 409)
        self.assertRedirects(self.client.post(self.import_url, {"decision": "skip"}), "/")
        purchase.refresh_from_db()
        self.assertEqual(purchase.owner, guest_owner)
        self.assertEqual(self.client.get("/").context["form_text"], "Бананы 1 кг")
        self.assertEqual(self.client.get(f"/purchases/{purchase.pk}/comparison/").status_code, 404)

    def test_unsaved_guest_list_requires_consent_and_wrong_password_does_not_change_session(self):
        self.client.get("/")
        initial = self.client.session.session_key
        fields = {"purchase_id": "", "text": "Яблоки 1 кг", "address": "Тверская, 13"}
        response = self.client.post(self.login_url, {"username": self.user.username, "password": "no", **fields})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.session.session_key, initial)
        self.assertEqual(Purchase.objects.count(), 1)
        self.assertEqual(self.signin(self.client, **fields).json()["next"], self.import_url)
        self.assertContains(self.client.get(self.import_url), "Яблоки 1 кг")
        self.client.post(self.import_url, {"decision": "add"})
        self.assertTrue(Purchase.objects.filter(owner=self.account.owner_id, text="Яблоки 1 кг").exists())

    def test_login_and_transfer_are_post_and_csrf_protected(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get(self.login_url).status_code, 405)
        self.assertEqual(self.signin(client).status_code, 403)
        self.assertEqual(client.post(self.import_url, {"decision": "add"}).status_code, 403)


class RegistrationTests(TestCase):
    register_url = "/account/register/"
    password = "Tidal-arrow-Orchard-407"

    def register(self, username, client=None, **fields):
        return (client or self.client).post(self.register_url, {
            "username": username, "password1": self.password, "password2": self.password, **fields,
        })

    def test_registration_validates_password_and_rejects_duplicate_login(self):
        self.assertEqual(self.register("new-owner", password2="different").status_code, 400)
        self.assertEqual(self.register("new-owner", password1="12345678", password2="12345678").status_code, 400)
        self.assertEqual(get_user_model().objects.count(), 0)
        self.assertEqual(self.register("New-Owner").json()["next"], "/")
        account = get_user_model().objects.get(username="new-owner")
        self.assertTrue(account.check_password(self.password))
        self.assertFalse(account.is_staff)
        self.assertEqual(self.register("another-user").json()["next"], "/")
        self.assertEqual(self.register("NEW-OWNER", client=Client()).status_code, 400)
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_registration_preserves_unsaved_guest_list_only_after_confirmation(self):
        self.client.get("/")
        guest_owner = self.client.session["site_owner"]
        response = self.register("New-Shopper", purchase_id="", text="Яблоки 1 кг", address="Тверская, 13",
                                 catalog_choice="0:lenta:live-123")
        self.assertEqual(response.json()["next"], "/account/import/")
        purchase = Purchase.objects.get(owner=guest_owner)
        comparison = f"/purchases/{purchase.pk}/comparison/"
        self.assertContains(self.client.get("/account/import/"), "Яблоки 1 кг")
        self.assertEqual(self.client.get(comparison).status_code, 404)
        self.assertRedirects(self.client.post("/account/import/", {"decision": "add"}), "/")
        self.assertEqual(PurchaseOfferChoice.objects.get().offer_key, "live-123")
        self.assertEqual(self.client.get(comparison).status_code, 200)

        other = Client()
        self.assertEqual(other.get(comparison).status_code, 404)
        credentials = {"username": "New-Shopper", "password": self.password}
        self.assertEqual(other.post("/account/login/", credentials).status_code, 200)
        self.client.post("/account/logout/")
        self.assertEqual(self.client.get(comparison).status_code, 404)
        self.assertEqual(other.get(comparison).status_code, 200)

    def test_skip_keeps_guest_owner_and_stale_signup_does_not_create_account(self):
        self.client.post("/", {"text": "Яблоки 1 кг", "address": "Тверская, 13"})
        purchase = Purchase.objects.get()
        self.assertEqual(self.register("stale-shopper", purchase_id=purchase.pk, revision=0).status_code, 409)
        self.assertEqual(get_user_model().objects.count(), 0)
        self.assertEqual(self.register("skip-shopper", purchase_id=purchase.pk, revision=purchase.revision).status_code, 200)
        self.assertRedirects(self.client.post("/account/import/", {"decision": "skip"}), "/")
        self.assertTrue(Purchase.objects.filter(pk=purchase.pk, owner=purchase.owner).exists())
        self.assertFalse(self.client.get("/").context["form_text"])

    def test_registration_is_post_and_csrf_protected(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get(self.register_url).status_code, 405)
        self.assertEqual(self.register("forged", client=client).status_code, 403)
