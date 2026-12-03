from django.db import migrations


def create_lock(apps, schema_editor):
    apps.get_model("inventory", "InventoryLock").objects.using(schema_editor.connection.alias).create(pk=1)


class Migration(migrations.Migration):
    dependencies = [("inventory", "0001_initial")]
    operations = [migrations.RunPython(create_lock, migrations.RunPython.noop)]
