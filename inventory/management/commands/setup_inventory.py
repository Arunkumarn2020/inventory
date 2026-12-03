import json
import os
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from inventory.models import InventoryDay, InventoryLock, StockLine
from inventory.services import ShiftForm, StockForm, line_fields


class Command(BaseCommand):
    help = "Initialize inventory from the workbook data, or import an offline JSON backup into a fresh database."

    def add_arguments(self, parser):
        parser.add_argument("--from-backup", type=Path, help="JSON document containing an array of saved inventory days.")
        parser.add_argument("--keep-existing", action="store_true", help="Skip the import if inventory is already initialized.")
        parser.add_argument("--require-owner", action="store_true", help="Fail unless the owner has an active password.")

    @transaction.atomic
    def handle(self, *args, **options):
        InventoryLock.objects.select_for_update().get(pk=1)
        backup = options["from_backup"]
        if InventoryDay.objects.exists():
            if backup and not options["keep_existing"]:
                raise CommandError("Import requires a fresh inventory database.")
        else:
            source = backup or settings.BASE_DIR / "inventory" / "workbook-stock.json"
            try:
                records = json.loads(source.read_text(encoding="utf-8-sig"), parse_float=Decimal)
                days = records if backup else [records]
                stock_days = self.import_days(days)
            except (OSError, ValueError, TypeError, KeyError) as error:
                raise CommandError(f"Could not import inventory: {error}") from error
            self.stdout.write(self.style.SUCCESS(f"Imported {stock_days} inventory day(s)."))

        owner_password = os.environ.get("INVENTORY_OWNER_PASSWORD")
        user_model = get_user_model()
        owner = user_model.objects.filter(username=settings.OWNER_USERNAME).first()
        if owner_password and owner is None:
            user = user_model(username=settings.OWNER_USERNAME)
            try:
                validate_password(owner_password, user)
            except ValidationError as error:
                raise CommandError("Owner password: " + " ".join(error.messages)) from error
            user.set_password(owner_password)
            user.save()
            owner = user
            self.stdout.write(self.style.SUCCESS("Created the inventory owner account."))
        if options["require_owner"] and (owner is None or not owner.is_active or not owner.has_usable_password()):
            raise CommandError("Set INVENTORY_OWNER_PASSWORD to create the inventory owner account.")

    def import_days(self, records):
        if not isinstance(records, list) or not records:
            raise ValueError("Expected one or more inventory days.")
        dates = set()
        for record in records:
            day_date = date.fromisoformat(record["date"])
            if day_date in dates:
                raise ValueError(f"Duplicate date: {day_date}.")
            dates.add(day_date)
            shift = ShiftForm({"shift": record["shift"]})
            if not shift.is_valid():
                raise ValueError(f"Invalid shift for {day_date}.")
            day = InventoryDay.objects.create(date=day_date, shift=shift.cleaned_data["shift"])
            lines = []
            codes = set()
            for item in record["items"]:
                code = item["id"]
                if not isinstance(code, str) or not 0 < len(code) <= 30 or "/" in code or code in codes:
                    raise ValueError(f"Invalid or duplicate item ID for {day_date}.")
                codes.add(code)
                form = StockForm(item)
                if not form.is_valid():
                    raise ValueError(f"Invalid data for {code} on {day_date}: {form.errors.as_text()}")
                lines.append(StockLine(day=day, code=code, **line_fields(form.cleaned_data)))
            StockLine.objects.bulk_create(lines)
        return len(dates)
