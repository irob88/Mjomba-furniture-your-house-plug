from django.core.management.base import BaseCommand

from store.services import release_expired_orders


class Command(BaseCommand):
    help = 'Gives back stock held by confirmed orders that ran out of time.'

    def handle(self, **options):
        self.stdout.write(f'{release_expired_orders()} order(s) released.')
