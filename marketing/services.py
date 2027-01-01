"""The marketing rules. Views call these; nothing else changes a post's status."""
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from store.models import Product, ShopSettings
from store.services import RuleError, log

from . import drafts
from .models import CHANNELS, ContentEvent, ContentItem, MarketingSettings

NUMBER = r'(\d[\d,]*(?:\.\d+)?)\s?(k\b)?'
# Every way people write a price: KSh 14,500, 14500/=, 14.5k, 14,500, "only 14500".
MONEY = [re.compile(p, re.I) for p in (
    r'\b(?:kshs?|kes|sh)\b[.:]?\s*' + NUMBER,
    NUMBER + r'\s*(?:/[=-]|(?:bob|shillings|kshs?|kes)\b)',
    r'(?<![\d.,])(\d+(?:\.\d+)?)\s?(k)\b(?!\s*(?:tv|screen|ultra))',
    r'(?<![\d.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?)()(?!\s?k\b)',
    r'\b(?:price|priced|only|now|at|for)\b(?:\s+(?:is|at|only))?\s*:?\s*(\d{3,6})()(?![\d.,]*\d|\s?k\b)',
)]
FREE_DELIVERY = re.compile(r'free\s+(?:\w+\s+){0,2}(?:delivery|transport|shipping)|(?:deliver\w*|transport|shipping)\s+(?:\w+\s+){0,2}free', re.I)
PAYMENT = re.compile(r'\bdeposit|\bpay(?:ment)?\s+(?:\w+\s+){0,2}(?:on|after|upon)\s+delivery|\bcash on delivery', re.I)
CLAIMS = re.compile(r'\bwarrant\w*|\bguarantee\w*|\bdiscount\w*|\boffer\b|\bsale\b|\d\s*%', re.I)
LIVE = ('approved', 'scheduled')


def is_owner(user):
    """The shop owner. Until one is set, a full administrator."""
    if not (user.is_authenticated and user.is_active and user.is_staff):
        return False
    owner_id = ShopSettings.load().owner_id
    return user.pk == owner_id if owner_id else user.is_superuser


def note(item, actor, action, detail=''):
    ContentEvent.objects.create(item=item, actor=actor, action=action, detail=detail)


# --------------------------------------------------------------- products

def missing_facts(product):
    """(must have before advertising, nice to have)"""
    must, nice = [], []
    if product.price <= 1:
        must.append('real price')
    if not product.image:
        must.append('photo')
    if len(product.description.strip()) < 15:
        must.append('description')
    for field, label in (('sku', 'code'), ('dimensions', 'size'), ('material', 'material'), ('colour', 'colour')):
        if not getattr(product, field):
            nice.append(label)
    return must, nice


def advertised():
    """Only Mjomba's own furniture is advertised, never an outside seller's."""
    return Product.objects.filter(ownership='business-owned').exclude(status__in=('archived', 'sold'))


# ----------------------------------------------------------------- checks

def amounts(text):
    found = set()
    for pattern in MONEY:
        for number, thousand in pattern.findall(text):
            try:
                found.add(Decimal(number.replace(',', '').rstrip('.')) * (1000 if thousand else 1))
            except InvalidOperation:
                continue
    return found


def problems(item):
    """What stops this post from being approved."""
    found, text, rules, p = [], item.caption.strip(), MarketingSettings.load(), item.product
    if not text:
        found.append('The text is empty.')
    if re.search(r'\[[^\]]*\]', text):
        found.append('Fill in the part in [brackets].')
    limit = CHANNELS[item.channel][1]
    if len(text) > limit:
        found.append(f'The text is too long for {item.get_channel_display()}: {len(text)} of {limit} letters.')
    if p:
        if p.is_external:
            found.append("This is an outside seller's item. Only Mjomba's own items are advertised.")
        elif p.status != 'available':
            found.append('This product is not on sale in the shop.')
        elif not p.free_stock:
            found.append('This product is out of stock.')
        found += [f'The product has no {fact}.' for fact in missing_facts(p)[0]]
        wrong = sorted(a for a in amounts(text) if a != p.price)
        if wrong:
            found.append(f'The text says {", ".join(drafts.money(a) for a in wrong)}, '
                         f'but the shop price is {drafts.money(p.price)}.')
    if FREE_DELIVERY.search(text) and not rules.delivery_confirmed:
        found.append('The text promises free delivery, and your delivery rules are not confirmed in Settings.')
    elif FREE_DELIVERY.search(text) and p and p.condition == 'second-hand' and rules.free_delivery_new_only:
        found.append('The text promises free delivery, but that is for new items only. This one is second-hand.')
    if PAYMENT.search(text) and not rules.payment_confirmed:
        found.append('The text mentions deposits or paying on delivery, and your payment rules are not confirmed in Settings.')
    if text and ContentItem.objects.filter(
            channel=item.channel, caption=item.caption, product=p, status__in=(*LIVE, 'published'),
            updated_at__gt=timezone.now() - timedelta(days=30)).exclude(pk=item.pk).exists():
        found.append(f'The same text is already planned or posted on {item.get_channel_display()} this month.')
    return found


def warnings(item):
    """Worth a second look, but the owner decides."""
    found, rules = [], MarketingSettings.load()
    text = item.caption
    for rule in filter(None, (rules.delivery_rules, rules.payment_rules)):
        text = text.replace(rule, '')               # the owner already confirmed these words
    claims = sorted({m.group(0).lower() for m in CLAIMS.finditer(text)})
    if claims:
        found.append(f'Check this is true: {", ".join(claims)}.')
    if FREE_DELIVERY.search(text):
        found.append(f'This promises free delivery. Your rule is: {rules.delivery_rules or "not written yet"}')
    if not item.product and amounts(item.caption):
        found.append('This post has a price but no product, so the shop cannot check it.')
    if item.publish_at and item.publish_at < timezone.now() and item.status != 'published':
        found.append('The time to post has passed.')
    return found


# ------------------------------------------------------------------ posts

def _locked(item):
    return ContentItem.objects.select_for_update(of=('self',)).select_related('product', 'photo').get(pk=item.pk)


@transaction.atomic
def create_drafts(products, channels, angle, actor, campaign=''):
    rules, shop, made = MarketingSettings.load(), ShopSettings.load(), []
    for product in products or [None]:
        for channel in channels:
            text = drafts.compose(product, channel, angle, rules, shop) if product and angle else ''
            item = ContentItem.objects.create(
                product=product, channel=channel, caption=text, campaign=campaign, created_by=actor,
                source='starter' if text else 'typed')
            note(item, actor, 'Created', text)
            made.append(item)
    return made


def save_edit(item, before, actor):
    """Any edit cancels an approval. `before` is the post as it was."""
    if before.status == 'published':
        raise RuleError('This was already posted, so it cannot be changed.')
    item.status, item.approved_print, item.approved_by, item.approved_at = 'draft', '', None, None
    item.save()
    changed = before.caption != item.caption
    note(item, actor, 'Edited', f'Before:\n{before.caption}\n\nAfter:\n{item.caption}' if changed else 'Details changed')


@transaction.atomic
def submit(item, actor):
    item = _locked(item)
    if item.status not in ('draft', 'needs-info', 'rejected', 'failed'):
        raise RuleError('This post has already been sent for approval.')
    item.status, item.review_note = ('needs-info' if problems(item) else 'awaiting'), ''
    item.save(update_fields=['status', 'review_note', 'updated_at'])
    note(item, actor, item.get_status_display())
    return item


@transaction.atomic
def approve(item, actor, seen):
    """`seen` is the fingerprint of what was on the owner's screen."""
    if not is_owner(actor):
        raise RuleError('Only the shop owner can approve posts.')
    item = _locked(item)
    if item.status != 'awaiting':
        raise RuleError('This post is not waiting for approval.')
    if seen != item.fingerprint():
        raise RuleError('Something changed since you opened this post. Look at it again, then approve.')
    if problems(item):
        raise RuleError('This post still needs something fixed before you can approve it.')
    item.status = 'scheduled' if item.publish_at else 'approved'
    item.approved_by, item.approved_at, item.approved_print = actor, timezone.now(), seen
    item.save()
    note(item, actor, 'Approved', item.caption)
    log(actor, 'Post approved', item)
    return item


@transaction.atomic
def reject(item, actor, reason):
    if not is_owner(actor):
        raise RuleError('Only the shop owner can reject posts.')
    item = _locked(item)
    if item.status not in ('awaiting', *LIVE):
        raise RuleError('This post is not waiting for approval.')
    item.status, item.review_note, item.approved_print = 'rejected', reason.strip()[:300], ''
    item.approved_by = item.approved_at = None
    item.save()
    note(item, actor, 'Rejected', item.review_note)
    log(actor, 'Post rejected', item, item.review_note)


def drop_stale_approvals():
    """A new price, photo or stock level cancels approvals given before it."""
    for item in ContentItem.objects.filter(status__in=LIVE).select_related('product', 'photo'):
        if item.approved_print != item.fingerprint() or problems(item):
            with transaction.atomic():
                item = _locked(item)
                if item.status not in LIVE:
                    continue
                item.status = 'needs-info' if problems(item) else 'awaiting'
                item.approved_print, item.approved_by, item.approved_at = '', None, None
                item.save()
                note(item, None, 'Approval cancelled', 'The product, photo or rules changed after approval.')


def ready(item):
    return item.status in LIVE and item.approved_print == item.fingerprint() and not problems(item)


@transaction.atomic
def mark_posted(item, actor, link=''):
    """A person says they posted it by hand. The website never claims this by itself."""
    item = _locked(item)
    if item.status == 'published':
        raise RuleError('This is already marked as posted.')
    if not ready(item):
        raise RuleError('This post needs the owner\'s approval first.')
    item.status, item.published_at, item.published_link = 'published', timezone.now(), link
    item.save()
    note(item, actor, 'Posted by hand', link)
    log(actor, 'Post marked as posted', item, link)


@transaction.atomic
def delete_draft(item, actor):
    item = _locked(item)
    if item.status in (*LIVE, 'published'):
        raise RuleError('Approved and posted items are kept as a record.')
    log(actor, 'Post deleted', item, item.caption)
    item.delete()
