from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

from store.models import Category, ShopSettings

CATEGORIES = ['Beds', 'Mattresses', 'TV stands', 'Kitchen furniture', 'Outdoor furniture', 'Home accessories']

GROUPS = {
    'Shop staff': ['view_product', 'add_product', 'change_product', 'change_category', 'view_order',
                   'change_order', 'view_sellerprofile'],
    'Shop managers': ['view_product', 'add_product', 'change_product', 'change_category', 'view_order',
                      'change_order', 'view_sellerprofile', 'change_sellerprofile', 'view_sale', 'add_sale'],
    'Finance': ['view_product', 'view_order', 'view_sellerprofile', 'view_sale', 'change_sale',
                'view_listingpayment', 'change_listingpayment', 'view_referral', 'change_referral',
                'view_auditlog'],
    # Prepares posts. Only the owner approves them.
    'Marketing': ['view_product', 'view_contentitem', 'add_contentitem', 'change_contentitem'],
}


class Command(BaseCommand):
    help = 'Adds starter categories, staff groups and settings. Safe to run on every deploy.'

    def handle(self, **options):
        first_run = not ShopSettings.objects.exists()
        ShopSettings.load()
        if first_run:        # later on, a category you deleted stays deleted
            for name in CATEGORIES:
                if not Category.objects.filter(name__iexact=name).exists():
                    Category.objects.create(name=name, position=10)
        for name, permissions in GROUPS.items():
            group, created = Group.objects.get_or_create(name=name)
            if created:
                group.permissions.set(Permission.objects.filter(
                    content_type__app_label__in=('store', 'marketing'), codename__in=permissions))
        self.stdout.write('Shop is set up.')
