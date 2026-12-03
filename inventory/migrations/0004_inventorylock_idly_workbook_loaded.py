from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("inventory", "0003_stockline_removed")]
    operations = [
        migrations.AddField(
            model_name="inventorylock",
            name="idly_workbook_loaded",
            field=models.BooleanField(default=False),
        ),
    ]
