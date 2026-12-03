import json
import tempfile
from datetime import datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase

from .models import InventoryDay


class InventoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_inventory", stdout=StringIO())
        cls.owner = get_user_model().objects.create_user(settings.OWNER_USERNAME, password="temporary-testing-password")
        cls.other_user = get_user_model().objects.create_user("another-user", password="other-testing-password")

    def setUp(self):
        self.client.force_login(self.owner)
        self.clock = patch("inventory.services.timezone.localtime")
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.set_clock(3, 23, 59, 59)

    def set_clock(self, day, hour=0, minute=0, second=0):
        self.now.return_value = datetime(2026, 12, day, hour, minute, second, tzinfo=ZoneInfo("Asia/Kolkata"))

    def update(self, data, day="2026-12-03", code="ITM-001"):
        return self.client.post(f"/api/day/{day}/items/{code}/", data, content_type="application/json")

    def save_quantities(self, items, day="2026-12-03"):
        return self.client.post(f"/api/day/{day}/quantities/", {"items": items}, content_type="application/json")

    def test_rollover_preserves_signed_closing_stock_and_archived_catalog(self):
        original = self.client.get("/api/day/").json()
        self.assertEqual(original["rollover_ms"], 1000)
        self.assertEqual(len(original["day"]["items"]), 50)
        self.assertEqual(sum(Decimal(item["value"]) for item in original["day"]["items"]), Decimal("111477.50"))

        self.assertEqual(self.update({"name": "Chicken Breast"}).status_code, 200)
        deficit = self.save_quantities({"ITM-001": {"bought": "110", "used": "220"}}).json()["items"][0]
        self.assertEqual(Decimal(deficit["current"]), Decimal("-85"))
        self.set_clock(4)
        today = self.client.get("/api/day/").json()
        carried = today["day"]["items"][0]
        self.assertEqual(today["today"], "2026-12-04")
        self.assertEqual([Decimal(carried[field]) for field in ("open", "bought", "used")], [-85, 0, 0])
        self.assertEqual(Decimal(today["day"]["items"][1]["open"]), Decimal("18"))
        self.assertEqual(carried["name"], "Chicken Breast")
        self.assertEqual(self.save_quantities({"ITM-001": {"used": "3"}}).status_code, 409)
        self.assertEqual(self.update({"name": "Breast fillet"}, day="2026-12-04").status_code, 200)
        archive = self.client.get("/api/day/?date=2026-12-03").json()["day"]["items"][0]
        self.assertEqual(archive["name"], "Chicken Breast")
        self.assertEqual(Decimal(archive["current"]), Decimal("-85"))

    def test_reopening_after_several_days_materializes_each_day_once(self):
        self.set_clock(7)
        response = self.client.get("/api/day/").json()
        self.assertEqual(response["dates"], [f"2026-12-0{day}" for day in range(7, 2, -1)])
        self.assertEqual(response["day"]["items"][0]["current"], "17.500000")
        self.client.get("/api/day/")
        self.assertEqual(InventoryDay.objects.count(), 5)
        self.assertEqual(self.client.get("/api/day/?date=2026-12-08").status_code, 404)

    def test_validates_quantities_and_preserves_exact_decimal_balance(self):
        for invalid in ({"bought": "1"}, {"used": "1"}, {"name": "   "}, {"open": "5"}, {"unknown": 1}):
            self.assertEqual(self.update(invalid).status_code, 400)
        for invalid in ({"bought": "-1"}, {"used": "0.0001"}, {"open": "5"}, {"used": ""}):
            self.assertEqual(self.save_quantities({"ITM-001": invalid}).status_code, 400)
        result = self.save_quantities({"ITM-001": {"bought": "0.2", "used": "25.2"}}).json()["items"][0]
        self.assertEqual(Decimal(result["current"]), 0)
        self.assertEqual(result["status"], "out")
        self.assertEqual(self.update({"name": "Renamed"}).json()["item"]["open"], "25.000000")

    def test_batch_is_atomic_and_updates_only_submitted_quantities(self):
        edits = {"ITM-001": {"bought": "14.999"}, "ITM-002": {"used": "-1"}}
        self.assertEqual(self.save_quantities(edits).status_code, 400)
        first = InventoryDay.objects.get(date="2026-12-03").items.get(code="ITM-001")
        self.assertEqual(first.purchased, 15)
        edits["ITM-002"]["used"] = "31"
        response = self.save_quantities(edits)
        self.assertEqual(response.status_code, 200)
        lines = {row["id"]: row for row in response.json()["items"]}
        self.assertEqual(Decimal(lines["ITM-001"]["current"]), Decimal("17.499"))
        self.assertEqual(Decimal(lines["ITM-002"]["current"]), Decimal("19"))

    def test_requires_owner_and_csrf(self):
        guest = Client()
        self.assertContains(guest.get("/"), "Admin")
        self.assertRedirects(guest.get("/manage/"), "/login/")
        self.assertEqual(guest.get("/api/day/").status_code, 401)
        guest.force_login(self.other_user)
        self.assertEqual(guest.get("/api/day/").status_code, 403)
        self.assertEqual(guest.get("/manage/").status_code, 403)
        login = Client().post("/login/", {"username": "another-user", "password": "other-testing-password"})
        self.assertContains(login, "Please enter a correct username and password.")

        session = Client(enforce_csrf_checks=True)
        session.force_login(self.owner)
        endpoint = "/api/day/2026-12-03/quantities/"
        data = {"items": {"ITM-001": {"used": "3"}}}
        self.assertEqual(Client().post(endpoint, data, content_type="application/json").status_code, 401)
        self.assertEqual(session.post(endpoint, data, content_type="application/json").status_code, 403)
        session.get("/manage/")
        token = session.cookies["csrftoken"].value
        self.assertEqual(session.post(endpoint, data, content_type="application/json", HTTP_X_CSRFTOKEN=token).status_code, 200)

    def test_public_view_and_api_exclude_costs_values_and_history(self):
        guest = Client()
        public = guest.get("/")
        self.assertNotContains(public, "Closing stock value")
        self.assertNotContains(public, "Unit cost")
        self.assertNotContains(public, "Export CSV")
        self.set_clock(4)
        snapshot = guest.get("/api/public/day/?date=2026-12-03").json()
        self.assertEqual(snapshot["day"]["date"], "2026-12-04")
        self.assertEqual(set(snapshot["day"]), {"date", "items"})
        self.assertEqual(
            set(snapshot["day"]["items"][0]),
            {"id", "name", "category", "unit", "open", "bought", "used", "current", "status"},
        )
        self.assertNotIn("dates", snapshot)
        self.assertEqual(guest.post("/api/day/2026-12-04/items/ITM-001/remove/", {}, content_type="application/json").status_code, 401)
        self.assertContains(self.client.get("/manage/"), "Closing stock value")
        self.assertContains(self.client.get("/manage/"), "All statuses")

    def test_catalog_choices_validate_and_removal_preserves_prior_days(self):
        self.set_clock(4)
        endpoint = "/api/day/2026-12-04/items/"
        data = {"name": "Tomato paste", "category": "Oils & Sauces", "unit": "tin",
                "open": "10", "bought": "0", "used": "0", "reorder": "1", "cost": "3"}
        add = lambda changes: self.client.post(endpoint, {**data, **changes}, content_type="application/json")
        self.assertEqual(add({"unit": "invalid"}).status_code, 400)
        self.assertEqual(add({"category": "invalid"}).status_code, 400)
        self.assertEqual(add({}).json()["item"]["id"], "ITM-051")
        for code in ("ITM-001", "ITM-051"):
            remove = endpoint + code + "/remove/"
            self.assertEqual(self.client.post(remove, {}, content_type="application/json").status_code, 200)
            self.assertEqual(self.client.post(remove, {}, content_type="application/json").status_code, 200)
        self.assertEqual(self.update({"name": "Hidden"}, day="2026-12-04").status_code, 404)
        self.assertEqual(add({}).json()["item"]["id"], "ITM-052")
        self.set_clock(5)
        self.assertFalse(InventoryDay.objects.get(date="2026-12-04").items.filter(code="ITM-001", removed=False).exists())
        guest = Client()
        public_codes = [line["id"] for line in guest.get("/api/public/day/").json()["day"]["items"]]
        self.assertNotIn("ITM-001", public_codes)
        self.assertNotIn("ITM-051", public_codes)
        self.assertIn("ITM-052", public_codes)
        archive = self.client.get("/api/day/?date=2026-12-03").json()["day"]
        self.assertEqual(archive["items"][0]["id"], "ITM-001")

    def test_idly_workbook_switch_keeps_history_and_applies_only_once(self):
        self.set_clock(4, 14)
        load = "/api/day/2026-12-04/workbook/"
        before = self.client.get("/api/day/").json()
        self.assertTrue(before["idly_workbook_available"])
        self.assertEqual(Client().post(load, {}, content_type="application/json").status_code, 401)
        self.assertTrue(self.client.post(load, {}, content_type="application/json").json()["applied"])
        snapshot = self.client.get("/api/day/").json()
        self.assertFalse(snapshot["idly_workbook_available"])
        items = snapshot["day"]["items"]
        self.assertEqual(len(items), 74)
        self.assertEqual((items[0]["id"], items[0]["name"], items[0]["unit"]), ("IDLY-001", "KK Puttu Podi  500g", "pkt"))
        self.assertEqual(sum(item["status"] == "low" for item in items), 43)
        archive = self.client.get("/api/day/?date=2026-12-03").json()["day"]["items"]
        self.assertEqual(len(archive), 50)
        self.assertEqual(archive[0]["id"], "ITM-001")
        self.assertEqual(self.save_quantities({"IDLY-001": {"bought": "1.25"}}, day="2026-12-04").status_code, 200)
        self.assertFalse(self.client.post(load, {}, content_type="application/json").json()["applied"])
        self.set_clock(5)
        public = Client().get("/api/public/day/").json()["day"]["items"]
        self.assertEqual(len(public), 74)
        self.assertEqual(Decimal(public[0]["open"]), Decimal("14.25"))

    def test_import_refuses_to_replace_existing_inventory_and_rolls_back_bad_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            backup = Path(directory) / "backup.json"
            backup.write_text(json.dumps([{"date": "2026-12-02", "shift": "", "items": [{"id": "broken"}]}]))
            with self.assertRaisesMessage(CommandError, "fresh inventory database"):
                call_command("setup_inventory", from_backup=backup, stdout=StringIO())
            InventoryDay.objects.all().delete()
            with self.assertRaisesMessage(CommandError, "Invalid data for broken"):
                call_command("setup_inventory", from_backup=backup, stdout=StringIO())
            self.assertEqual(InventoryDay.objects.count(), 0)
