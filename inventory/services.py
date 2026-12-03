import json
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from django import forms
from django.conf import settings
from django.utils import timezone

from .models import InventoryDay, InventoryLock, StockLine


TEXT_FIELDS = {"name": 120, "category": 60, "unit": 24, "zone": 100}
NUMBER_FIELDS = {"open": "opening", "bought": "purchased", "used": "used", "reorder": "reorder", "cost": "cost"}
MAX_STOCK = Decimal("999999999.999999")
CATEGORIES = (
    "Bakery", "Beverages", "Dairy & Eggs", "Grains & Staples", "Meat & Poultry",
    "Oils & Sauces", "Packaging", "Seafood", "Spices", "Vegetables",
)
UNIT_CHOICES = (
    ("kg", "Kilogram (KG)"),
    ("g", "Gram (G)"),
    ("pkt", "Packets (P)"),
    ("no", "Number (No)"),
    ("tin", "Tin"),
    ("case", "Case (CS)"),
    ("ltr", "Litre (L)"),
    ("tray", "Tray"),
    ("mala", "Mala"),
)


class StockForm(forms.Form):
    name = forms.CharField(max_length=TEXT_FIELDS["name"])
    category = forms.CharField(max_length=TEXT_FIELDS["category"])
    unit = forms.CharField(max_length=TEXT_FIELDS["unit"])
    zone = forms.CharField(max_length=TEXT_FIELDS["zone"], required=False)
    open = forms.DecimalField(max_digits=15, decimal_places=6)
    bought = forms.DecimalField(max_digits=15, decimal_places=6, min_value=0)
    used = forms.DecimalField(max_digits=15, decimal_places=6, min_value=0)
    reorder = forms.DecimalField(max_digits=15, decimal_places=6, min_value=0)
    cost = forms.DecimalField(max_digits=15, decimal_places=6, min_value=0)

    def clean(self):
        data = super().clean()
        if {"open", "bought", "used"} <= data.keys():
            current = data["open"] + data["bought"] - data["used"]
            if abs(current) > MAX_STOCK:
                raise forms.ValidationError("Current stock exceeds the supported quantity range.")
        return data


class ShiftForm(forms.Form):
    shift = forms.CharField(max_length=100, required=False)


def line_data(line):
    fields = {key: getattr(line, key) for key in TEXT_FIELDS}
    fields.update({key: getattr(line, name) for key, name in NUMBER_FIELDS.items()})
    return {"id": line.code, "current": line.current, "status": line.status, "value": line.value, **fields}


def public_line_data(line):
    return {
        "id": line.code,
        "name": line.name,
        "category": line.category,
        "unit": line.unit,
        "open": line.opening,
        "bought": line.purchased,
        "used": line.used,
        "current": line.current,
        "status": line.status,
    }


def category_choices(day):
    existing = day.items.values_list("category", flat=True).order_by().distinct()
    return sorted(set(CATEGORIES).union(existing), key=str.casefold)


def line_fields(cleaned_data):
    return {
        **{key: cleaned_data[key] for key in TEXT_FIELDS},
        **{name: cleaned_data[key] for key, name in NUMBER_FIELDS.items()},
    }


def inventory_clock():
    now = timezone.localtime()
    today = now.date()
    cutoff = datetime.combine(today + timedelta(days=1), time.min, now.tzinfo)
    return today, int((cutoff.timestamp() - now.timestamp()) * 1000)


def locked_today():
    """Call inside an atomic transaction that also includes any subsequent edits."""
    InventoryLock.objects.select_for_update().get(pk=1)
    today, rollover_ms = inventory_clock()
    latest = InventoryDay.objects.filter(date__lte=today).order_by("-date").first()
    if latest is None:
        latest = InventoryDay.objects.create(date=today)
    if latest.date != today:
        lines = list(latest.items.filter(removed=False))
        while latest.date < today:
            latest = InventoryDay.objects.create(date=latest.date + timedelta(days=1), shift=latest.shift)
            lines = [
                StockLine(
                    day=latest, code=line.code, name=line.name, category=line.category,
                    unit=line.unit, zone=line.zone, opening=line.current, reorder=line.reorder,
                    cost=line.cost, purchased=Decimal(0), used=Decimal(0),
                )
                for line in lines
            ]
            StockLine.objects.bulk_create(lines)
    return latest, rollover_ms


def apply_idly_workbook(day):
    """Replace today's active catalog once, in the same transaction as locked_today."""
    lock = InventoryLock.objects.get(pk=1)
    if lock.idly_workbook_loaded:
        return False

    workbook = json.loads(Path(__file__).with_name("idly-stock.json").read_text(encoding="utf-8"))
    lines = []
    for item in workbook["items"]:
        form = StockForm(item)
        if not form.is_valid():
            raise ValueError(f"Invalid workbook stock for {item['id']}: {form.errors.as_text()}")
        lines.append(StockLine(day=day, code=item["id"], **line_fields(form.cleaned_data)))
    day.items.filter(removed=False).update(removed=True)
    StockLine.objects.bulk_create(lines)
    lock.idly_workbook_loaded = True
    lock.save(update_fields=["idly_workbook_loaded"])
    return True


def is_owner(user):
    return user.is_authenticated and user.is_active and user.get_username() == settings.OWNER_USERNAME
