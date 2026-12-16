"""Carries existing rows over. Kept apart from 0007 so PostgreSQL is happy."""
from decimal import ROUND_HALF_UP, Decimal

from django.db import migrations
from django.utils.text import slugify


def forwards(apps, schema_editor):
    Category = apps.get_model('store', 'Category')
    taken = set()
    for category in Category.objects.order_by('pk'):
        base = slugify(category.name)[:42].strip('-') or 'category'
        slug, n = base, 2
        while slug in taken:
            slug, n = f'{base}-{n}', n + 1
        taken.add(slug)
        category.slug = slug
        category.save(update_fields=['slug'])

    apps.get_model('store', 'SellerProfile').objects.filter(is_approved=True).update(status='approved')

    for sale in apps.get_model('store', 'Sale').objects.select_related('product'):
        product = sale.product
        sale.ownership, sale.seller_id = product.ownership, product.seller_id
        if product.ownership != 'business-owned':
            sale.commission_rate = Decimal(10) if sale.unit_price < 4000 else Decimal(15)
            sale.commission_amount = (
                sale.unit_price * sale.quantity_sold * sale.commission_rate / 100
            ).quantize(Decimal('0.01'), ROUND_HALF_UP)
            sale.settlement_status = 'pending'
            sale.money_received_by = 'mjomba' if product.ownership == 'consignment' else 'seller'
        sale.save()


def backwards(apps, schema_editor):
    apps.get_model('store', 'SellerProfile').objects.filter(status='approved').update(is_approved=True)


class Migration(migrations.Migration):
    dependencies = [('store', '0007_marketplace')]
    operations = [migrations.RunPython(forwards, backwards)]
