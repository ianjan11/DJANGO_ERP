
from django.db import migrations


def add_default_inventory_journal(apps, schema_editor):
    Company = apps.get_model("core", "Company")
    Journal = apps.get_model("accounting", "Journal")
    CompanyJournalSetting = apps.get_model(
        "accounting",
        "CompanyJournalSetting",
    )

    db_alias = schema_editor.connection.alias

    companies = Company.objects.using(db_alias).all()

    for company in companies:
        journal = Journal.objects.using(db_alias).filter(
            company_id=company.pk,
            code="STJ",
            type="INVENTORY",
        ).first()

        if not journal:
            continue

        CompanyJournalSetting.objects.using(db_alias).get_or_create(
            company_id=company.pk,
            key="default_inventory_journal",
            defaults={
                "journal_id": journal.pk,
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ('core', 'eac_members'),
        ("accounting", "load_tax_groups"),
    ]

    operations = [
        migrations.RunPython(
            add_default_inventory_journal,
            migrations.RunPython.noop,
        ),
    ]
