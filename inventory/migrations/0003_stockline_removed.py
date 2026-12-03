from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("inventory", "0002_inventory_lock")]
    operations = [
        migrations.AddField(
            model_name="stockline",
            name="removed",
            field=models.BooleanField(default=False),
        ),
    ]
