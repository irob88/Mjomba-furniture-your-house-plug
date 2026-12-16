import gzip
import os
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = 'Saves every record to a compressed file. Photos are not included.'

    def add_arguments(self, parser):
        parser.add_argument('folder')

    def handle(self, folder, **options):
        Path(folder).mkdir(parents=True, exist_ok=True)
        path = Path(folder) / f'mjomba-{timezone.localtime():%Y-%m-%d-%H%M%S}.json.gz'
        # Holds customers' details, so only the owner may read it.
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as raw, \
                gzip.open(raw, 'wt', encoding='utf-8') as out:
            call_command('dumpdata', natural_foreign=True, natural_primary=True, stdout=out,
                         exclude=['contenttypes', 'auth.permission', 'sessions', 'admin.logentry'])
        self.stdout.write(f'Saved {path}')
