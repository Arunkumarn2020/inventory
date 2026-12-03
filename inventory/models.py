from decimal import Decimal

from django.db import models


class InventoryLock(models.Model):
    """The singleton row serializes stock writes and day rollover in PostgreSQL."""

    idly_workbook_loaded = models.BooleanField(default=False)


class InventoryDay(models.Model):
    date = models.DateField(primary_key=True)
    shift = models.CharField(max_length=100, blank=True)


class StockLine(models.Model):
    day = models.ForeignKey(InventoryDay, on_delete=models.CASCADE, related_name="items")
    code = models.CharField(max_length=30)
    name = models.CharField(max_length=120)
    category = models.CharField(max_length=60)
    unit = models.CharField(max_length=24)
    zone = models.CharField(max_length=100, blank=True)
    opening = models.DecimalField(max_digits=15, decimal_places=6, default=0)
    purchased = models.DecimalField(max_digits=15, decimal_places=6, default=0)
    used = models.DecimalField(max_digits=15, decimal_places=6, default=0)
    reorder = models.DecimalField(max_digits=15, decimal_places=6, default=0)
    cost = models.DecimalField(max_digits=15, decimal_places=6, default=0)
    removed = models.BooleanField(default=False)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["day", "code"], name="unique_item_per_day"),
            models.CheckConstraint(
                condition=models.Q(purchased__gte=0, used__gte=0, reorder__gte=0, cost__gte=0),
                name="nonnegative_stock_inputs",
            ),
        ]

    @property
    def current(self):
        return self.opening + self.purchased - self.used

    @property
    def status(self):
        if self.current <= 0:
            return "out"
        return "low" if self.current <= self.reorder else "in"

    @property
    def value(self):
        return max(Decimal(0), self.current) * self.cost
