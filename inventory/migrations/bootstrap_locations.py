# inventory/migrations/00XX_bootstrap_locations.py
from django.db import migrations

def run(apps, schema_editor):
    # Don't use the historical models here: bootstrap uses the real
    # classes (custom save(), parent_path logic), so import them directly.
    from inventory.models import bootstrap_default_locations
    bootstrap_default_locations()

class Migration(migrations.Migration):
    dependencies = [("inventory", "uom")]
    operations = [migrations.RunPython(run, migrations.RunPython.noop)]