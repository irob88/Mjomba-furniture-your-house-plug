from django.core.management.base import BaseCommand

from store.models import Product
from store.photos import clean_photo


class Command(BaseCommand):
    help = 'Makes fast web copies of older photos. The original files are left where they are.'

    def handle(self, **options):
        for product in Product.objects.filter(thumbnail='').exclude(image=''):
            try:
                with product.image.open('rb') as original:
                    large, small = clean_photo(original)
            except Exception as error:
                self.stderr.write(f'{product}: skipped ({error})')
                continue
            product.image.save(large.name, large, save=False)
            product.thumbnail.save(small.name, small, save=False)
            product.save(update_fields=['image', 'thumbnail'])
            self.stdout.write(f'{product}: done')
