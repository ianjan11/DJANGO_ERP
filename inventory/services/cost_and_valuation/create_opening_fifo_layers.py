"""inventory/management/commands/create_opening_fifo_layers.py

One-off: a FIFO product that predates layers holds stock but has no layer, so FIFO deliveries would be
refused. This opens one layer per such product for the quantity on hand, at product_cost.

    python manage.py create_opening_fifo_layers --dry-run
    python manage.py create_opening_fifo_layers

Safe to re-run: products that already have open layers are skipped.
"""
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from inventory.models import Product, StockValuationLayer


class Command(BaseCommand):
    help = 'Create an opening FIFO layer for every FIFO product that holds stock but has no open layers.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Report what would be created.')

    def handle(self, *args, **options):
        dry = options['dry_run']
        created = skipped = 0

        for pk in Product.objects.filter(costing_method='fifo').values_list('pk', flat=True):
            with transaction.atomic():
                product = Product.objects.select_for_update().get(pk=pk)       # product -> layers -> quants
                if StockValuationLayer.objects.filter(
                        product=product, company_id=product.company_id, remaining_quantity__gt=0).exists():
                    continue
                qty = Decimal(str(product.available_stock()))
                if qty <= 0:
                    continue
                if product.product_cost is None:
                    skipped += 1
                    self.stderr.write(f'SKIP {product.sku}: {qty} on hand but no product_cost.')
                    continue
                self.stdout.write(f'{"WOULD CREATE" if dry else "CREATE"} {product.sku}: '
                                  f'{qty} @ {product.product_cost}')
                if not dry:
                    StockValuationLayer.objects.create(
                        product=product, company_id=product.company_id, quantity=qty,
                        unit_cost=product.product_cost, source_type='ADJUSTMENT',
                        reference='Opening layer', description='Opening layer for a FIFO product that predates layers')
                created += 1

        self.stdout.write(self.style.SUCCESS(f'{created} layer(s) {"to create" if dry else "created"}, {skipped} skipped.'))