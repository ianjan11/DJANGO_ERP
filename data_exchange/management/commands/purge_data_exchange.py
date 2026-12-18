from django.core.management.base import BaseCommand

from data_exchange.services.export_service import ExportService
from data_exchange.services.import_service import ImportService


class Command(BaseCommand):
    help = "Remove expired export files and import sessions. Run hourly (cron / Celery beat)."

    def handle(self, *args, **options):
        exports = ExportService.purge_expired()
        imports = ImportService.purge_expired()

        self.stdout.write(
            self.style.SUCCESS(
                f"Cleanup completed: {exports} exports, {imports} imports."
            )
        )
