"""Products out to a spreadsheet and back. Nothing changes in the shop until someone ticks it."""
import csv
import io
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from store.models import Product
from store.services import RuleError, log

from .models import SheetImport
from .services import advertised, is_owner

COLUMNS = [('id', 'ID'), ('name', 'Name'), ('sku', 'Code'), ('price', 'Price'), ('dimensions', 'Size'),
           ('material', 'Material'), ('colour', 'Colour'), ('description', 'Description')]
EDITABLE = [c for c, _ in COLUMNS if c not in ('id', 'name')]
LABELS = dict(COLUMNS)
MAX_BYTES, MAX_ROWS = 1024 * 1024, 2000


def shown(product, field):
    value = getattr(product, field)
    if field == 'price':
        return f'{value:.2f}'.removesuffix('.00')
    return str(value or '')


def safe(value):
    """A cell starting with = + - or @ would run as a formula."""
    return "'" + value if value[:1] in ('=', '+', '-', '@', '\t', '\r') else value


def export():
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([label for _, label in COLUMNS])
    for p in advertised().order_by('pk'):
        writer.writerow([p.pk] + [safe(shown(p, c)) for c, _ in COLUMNS[1:]])
    return '\ufeff' + out.getvalue()


def _clean(field, raw):
    if field == 'price':
        try:
            price = Decimal(raw.lower().replace('ksh', '').replace('kes', '').replace(',', '').strip())
        except InvalidOperation:
            raise ValueError(f'"{raw[:30]}" is not a price')
        if not price.is_finite() or not 1 < price < 10_000_000:
            raise ValueError(f'"{raw[:30]}" is not a believable price')
        return f'{price:.2f}'.removesuffix('.00')
    limit = Product._meta.get_field(field).max_length or 5000
    if len(raw) > limit:
        raise ValueError(f'{LABELS[field]} is longer than {limit} letters')
    return raw


def read(upload, actor):
    if upload.size > MAX_BYTES:
        raise RuleError('That file is too big. The limit is 1 MB.')
    try:
        text = upload.read().decode('utf-8-sig')
        rows = list(csv.reader(io.StringIO(text, newline='')))
    except (UnicodeDecodeError, csv.Error):
        raise RuleError('That is not a CSV file. In Google Sheets choose File, Download, Comma-separated values.')
    if len(rows) < 2:
        raise RuleError('That sheet has no products in it.')
    if len(rows) > MAX_ROWS + 1:
        raise RuleError(f'That sheet has more than {MAX_ROWS} rows.')
    names = {label.lower(): code for code, label in COLUMNS}
    head = [names.get(h.strip().lower()) for h in rows[0]]
    if 'id' not in head and 'sku' not in head:
        raise RuleError('The first row must have an ID or Code column. Start from the sheet you download here.')

    products = {str(p.pk): p for p in advertised()}
    by_code = {p.sku.lower(): p for p in products.values() if p.sku}
    codes = {p.sku.lower(): p.pk for p in Product.objects.exclude(sku=None)}
    changes, problems, seen = [], [], set()
    for number, cells in enumerate(rows[1:], 2):
        row = {code: cell.strip() for code, cell in zip(head, cells) if code}
        row = {k: v[1:] if v[:1] == "'" and v[1:2] in ('=', '+', '-', '@') else v for k, v in row.items()}
        if not any(row.values()):
            continue
        product = products.get(row['id']) if row.get('id') else by_code.get(row.get('sku', '').lower())
        if not product:
            problems.append(f'Row {number}: no Mjomba product matches "{(row.get("name") or row.get("id") or "")[:60]}".')
            continue
        if product.pk in seen:
            problems.append(f'Row {number}: {product.name} is in the sheet twice. The first row was used.')
            continue
        seen.add(product.pk)
        for field in EDITABLE:
            if not row.get(field):              # an empty cell never wipes what the shop has
                continue
            try:
                new = _clean(field, row[field])
            except ValueError as error:
                problems.append(f'Row {number}, {product.name}: {error}.')
                continue
            old = shown(product, field)
            if new.replace('\r\n', '\n') == old.replace('\r\n', '\n').strip():
                continue
            if field == 'sku':
                if codes.get(new.lower(), product.pk) != product.pk:
                    problems.append(f'Row {number}, {product.name}: code {new} belongs to another product.')
                    continue
                codes[new.lower()] = product.pk
            changes.append({'product': product.pk, 'name': product.name, 'field': field, 'old': old, 'new': new})
    return SheetImport.objects.create(
        file_name=upload.name[:200], changes=changes, problems=problems[:200], created_by=actor)


@transaction.atomic
def apply(sheet, ticked, actor):
    sheet = SheetImport.objects.select_for_update().get(pk=sheet.pk)
    if sheet.applied_at:
        raise RuleError('This sheet was already used.')
    done, skipped = 0, 0
    for number, change in enumerate(sheet.changes):
        if number not in ticked:
            continue
        field = change['field']
        if field not in EDITABLE:
            continue
        if field == 'price' and not is_owner(actor):
            raise RuleError('Only the shop owner can change prices from a sheet.')
        product = advertised().select_for_update().filter(pk=change['product']).first()
        taken = field == 'sku' and Product.objects.filter(
            sku__iexact=change['new']).exclude(pk=change['product']).exists()
        # Someone may have edited the product since the sheet was read. Their change wins.
        if not product or taken or shown(product, field) != change['old']:
            skipped += 1
            continue
        setattr(product, field, Decimal(change['new']) if field == 'price' else change['new'])
        product.save(update_fields=[field])
        log(actor, 'Product changed from a sheet', product, f'{LABELS[field]}: {change["old"]} to {change["new"]}')
        done += 1
    sheet.applied_at = timezone.now()
    sheet.save(update_fields=['applied_at'])
    return done, skipped
