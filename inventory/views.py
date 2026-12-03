import json
import re
from datetime import date as calendar_date
from decimal import Decimal
from functools import wraps

from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .models import InventoryDay, InventoryLock, StockLine
from .services import (
    UNIT_CHOICES, ShiftForm, StockForm, apply_idly_workbook, category_choices, inventory_clock, is_owner, line_data, line_fields,
    locked_today, public_line_data,
)


class OwnerLoginForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        if not is_owner(user):
            raise self.get_invalid_login_error()
        super().confirm_login_allowed(user)


class OwnerLoginView(LoginView):
    authentication_form = OwnerLoginForm
    template_name = "inventory/login.html"


@never_cache
@require_GET
def inventory(request):
    return render(request, "inventory/index.html", {"manager": False})


@never_cache
@ensure_csrf_cookie
@require_GET
def manager_inventory(request):
    if not request.user.is_authenticated:
        return redirect("login")
    if not is_owner(request.user):
        raise PermissionDenied
    return render(request, "inventory/index.html", {"manager": True, "units": UNIT_CHOICES})


def api_owner(view):
    @never_cache
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"error": "Sign in to access inventory."}, status=401)
        if not is_owner(request.user):
            return JsonResponse({"error": "Inventory access is restricted to the owner."}, status=403)
        return view(request, *args, **kwargs)

    return wrapped


def read_date(value):
    try:
        date = calendar_date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return date if date.isoformat() == value else None


def json_object(request):
    if request.content_type != "application/json":
        return None
    try:
        data = json.loads(request.body, parse_float=Decimal)
    except (ValueError, UnicodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def payload(request):
    data = json_object(request)
    if data is None:
        return None
    if not all(type(value) in (str, int, Decimal) for value in data.values()):
        return None
    return data


def form_error(form):
    messages = [message for errors in form.errors.values() for message in errors]
    return JsonResponse({"error": messages[0], "fields": form.errors.get_json_data()}, status=400)


def archived():
    return JsonResponse(
        {"error": "This day has closed. Your edit was not saved. Open today's inventory to continue."},
        status=409,
    )


@require_GET
@never_cache
def public_day_data(request):
    date, rollover_ms = inventory_clock()
    today = InventoryDay.objects.filter(date=date).first()
    if today is None:
        with transaction.atomic():
            today, rollover_ms = locked_today()
    return JsonResponse(
        {
            "today": today.date,
            "rollover_ms": rollover_ms,
            "day": {"date": today.date, "items": [public_line_data(line) for line in today.items.filter(removed=False)]},
        }
    )


@require_GET
@api_owner
@transaction.atomic
def day_data(request):
    today, rollover_ms = locked_today()
    requested = request.GET.get("date")
    selected = today
    if requested is not None:
        date = read_date(requested)
        if date is None:
            return JsonResponse({"error": "Use a valid inventory date."}, status=400)
        selected = InventoryDay.objects.filter(date=date, date__lte=today.date).first()
        if selected is None:
            return JsonResponse({"error": "There is no stock record for this date."}, status=404)
    return JsonResponse(
        {
            "today": today.date,
            "rollover_ms": rollover_ms,
            "dates": list(InventoryDay.objects.filter(date__lte=today.date).order_by("-date").values_list("date", flat=True)),
            "categories": category_choices(today),
            "idly_workbook_available": not InventoryLock.objects.get(pk=1).idly_workbook_loaded,
            "day": {
                "date": selected.date, "shift": selected.shift,
                "items": [line_data(line) for line in selected.items.filter(removed=False)],
            },
        }
    )


@require_POST
@api_owner
@transaction.atomic
def load_idly_workbook(request, date):
    today, rollover_ms = locked_today()
    if read_date(date) != today.date:
        return archived()
    applied = apply_idly_workbook(today)
    return JsonResponse({"applied": applied, "rollover_ms": rollover_ms})


@require_POST
@api_owner
@transaction.atomic
def save_item(request, date, code=None):
    data = payload(request)
    if data is None or not data or not data.keys() <= StockForm.base_fields.keys():
        return JsonResponse({"error": "Invalid item fields."}, status=400)
    if code is not None and "open" in data:
        return JsonResponse({"error": "Opening stock is read-only for existing items."}, status=400)
    if code is not None and data.keys() & {"bought", "used"}:
        return JsonResponse({"error": "Use Edit and Update in the stock table to save purchases or usage."}, status=400)
    today, rollover_ms = locked_today()
    if read_date(date) != today.date:
        return archived()
    if code is not None:
        line = today.items.filter(code=code, removed=False).first()
        if line is None:
            return JsonResponse({"error": "Item not found."}, status=404)
        existing = {key: value for key, value in line_data(line).items() if key in StockForm.base_fields}
        form = StockForm({**existing, **data})
    else:
        form = StockForm(data)
        line = StockLine(day=today)
    if not form.is_valid():
        return form_error(form)
    cleaned = form.cleaned_data
    if cleaned["category"] != line.category and cleaned["category"] not in category_choices(today):
        return JsonResponse({"error": "Select a category from the menu."}, status=400)
    if cleaned["unit"] != line.unit and cleaned["unit"] not in dict(UNIT_CHOICES):
        return JsonResponse({"error": "Select a unit from the menu."}, status=400)
    if code is None:
        prefix = "IDLY-" if InventoryLock.objects.get(pk=1).idly_workbook_loaded else "ITM-"
        codes = StockLine.objects.filter(code__startswith=prefix).values_list("code", flat=True).order_by().distinct()
        pattern = re.compile(re.escape(prefix) + r"(\d+)")
        numbers = [int(match[1]) for item_code in codes if (match := pattern.fullmatch(item_code))]
        line.code = f"{prefix}{max(numbers, default=0) + 1:03}"
    fields = line_fields(form.cleaned_data)
    for field, value in fields.items():
        setattr(line, field, value)
    line.save()
    return JsonResponse({"item": line_data(line), "rollover_ms": rollover_ms}, status=201 if code is None else 200)


@require_POST
@api_owner
@transaction.atomic
def save_quantities(request, date):
    data = json_object(request)
    items = data.get("items") if data and data.keys() == {"items"} else None
    if not isinstance(items, dict) or not items:
        return JsonResponse({"error": "Enter a purchase or usage quantity to update."}, status=400)
    today, rollover_ms = locked_today()
    if read_date(date) != today.date:
        return archived()
    lines = {line.code: line for line in today.items.filter(removed=False, code__in=items)}
    if lines.keys() != items.keys():
        return JsonResponse({"error": "An item is no longer in today's inventory. Reload the list and try again."}, status=404)
    for code, changes in items.items():
        if not isinstance(changes, dict) or not changes or not changes.keys() <= {"bought", "used"}:
            return JsonResponse({"error": "Only purchased and used quantities can be updated."}, status=400)
        if not all(type(value) in (str, int, Decimal) for value in changes.values()):
            return JsonResponse({"error": "Enter valid purchase and usage quantities."}, status=400)
        line = lines[code]
        form = StockForm({**line_data(line), **changes})
        if not form.is_valid():
            message = next(message for errors in form.errors.values() for message in errors)
            return JsonResponse({"error": f"{line.name}: {message}"}, status=400)
        for key in changes:
            value = form.cleaned_data[key]
            if value != value.quantize(Decimal("0.001")):
                return JsonResponse({"error": f"{line.name}: Enter up to three decimal places."}, status=400)
        line.purchased = form.cleaned_data["bought"]
        line.used = form.cleaned_data["used"]
    StockLine.objects.bulk_update(lines.values(), ["purchased", "used"])
    return JsonResponse({"items": [line_data(line) for line in lines.values()], "rollover_ms": rollover_ms})


@require_POST
@api_owner
@transaction.atomic
def remove_item(request, date, code):
    today, rollover_ms = locked_today()
    if read_date(date) != today.date:
        return archived()
    line = today.items.filter(code=code).first()
    if line is None:
        return JsonResponse({"error": "Item not found."}, status=404)
    if not line.removed:
        line.removed = True
        line.save(update_fields=["removed"])
    return JsonResponse({"id": line.code, "rollover_ms": rollover_ms})


@require_POST
@api_owner
@transaction.atomic
def save_shift(request, date):
    data = payload(request)
    if data is None or set(data) != {"shift"}:
        return JsonResponse({"error": "Invalid shift field."}, status=400)
    form = ShiftForm(data)
    if not form.is_valid():
        return form_error(form)
    today, rollover_ms = locked_today()
    if read_date(date) != today.date:
        return archived()
    today.shift = form.cleaned_data["shift"]
    today.save(update_fields=["shift"])
    return JsonResponse({"shift": today.shift, "rollover_ms": rollover_ms})
