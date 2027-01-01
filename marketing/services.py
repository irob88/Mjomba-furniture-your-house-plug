"""The marketing rules. Views call these; nothing else changes a post's status."""
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from store.models import Product, ShopSettings
from store.services import RuleError, log

from . import channels, drafts
from .models import CHANNELS, Connection, ContentEvent, ContentItem, MarketingSettings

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
TOO_LATE = timedelta(hours=6)           # after this a missed post waits for a person
STUCK = timedelta(minutes=10)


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
    if item.channel == 'instagram':
        if not item.image:
            found.append('Instagram needs a photo.')
        if text.count('#') > 30:
            found.append('Instagram allows 30 hashtags at most.')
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
    if before.status in ('published', 'sending'):
        raise RuleError('This was already posted, so it cannot be changed.')
    item.auto, item.post_error = False, ''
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
def approve(item, actor, seen, auto=False):
    """`seen` is the fingerprint of what was on the owner's screen, and `auto` whether
    that screen said the website would post it."""
    if not is_owner(actor):
        raise RuleError('Only the shop owner can approve posts.')
    item = _locked(item)
    if item.status != 'awaiting':
        raise RuleError('This post is not waiting for approval.')
    if seen != item.fingerprint():
        raise RuleError('Something changed since you opened this post. Look at it again, then approve.')
    if problems(item):
        raise RuleError('This post still needs something fixed before you can approve it.')
    if auto != will_post(item.channel):
        raise RuleError('How this gets posted has changed. Look at it again, then approve.')
    if auto and item.publish_at and item.publish_at > timezone.now() and not settings.MARKETING_RUN_KEY:
        raise RuleError('The posting timer is not set up yet, so a post with a date would never go out. '
                        'Remove the date to post now.')
    item.auto, item.post_error = auto, ''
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
    """A new price, photo or stock level cancels approvals given before it.
    Also frees posts that were cut off halfway, for example by a restart."""
    for item in ContentItem.objects.filter(status='sending', sending_since__lt=timezone.now() - STUCK):
        why = f'The website was interrupted. Look at your {item.get_channel_display()} page before you try again.'
        if _finish(item, status='failed', post_error=why):
            note(item, None, 'Posting failed', why)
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
    return item.status in (*LIVE, 'failed') and item.approved_print == item.fingerprint() and not problems(item)


@transaction.atomic
def mark_posted(item, actor, link=''):
    """A person says they posted it by hand. The website never claims this by itself."""
    item = _locked(item)
    if item.status == 'published':
        raise RuleError('This is already marked as posted.')
    if item.status == 'sending':
        raise RuleError('The website is posting this right now. Wait a minute.')
    if not ready(item):
        raise RuleError('This post needs the owner\'s approval first.')
    item.status, item.published_at, item.published_link = 'published', timezone.now(), link
    item.save()
    note(item, actor, 'Posted by hand', link)
    log(actor, 'Post marked as posted', item, link)


@transaction.atomic
def delete_draft(item, actor):
    item = _locked(item)
    if item.status in (*LIVE, 'published', 'sending'):
        raise RuleError('Approved and posted items are kept as a record.')
    log(actor, 'Post deleted', item, item.caption)
    item.delete()


# ------------------------------------------------- posting by the website

def will_post(channel):
    """Connected, and the owner switched it on."""
    return bool(getattr(MarketingSettings.load(), f'auto_{channel}', False)) and channels.connected(channel)


@transaction.atomic
def _claim(item, retry):
    """Only one process can take a post, so it can never go out twice."""
    item = _locked(item)
    if item.status not in (('failed',) if retry else LIVE) or not item.auto or not will_post(item.channel):
        return None
    if not ready(item):                     # the price, photo or rules changed a moment ago
        return None
    item.status, item.sending_since, item.post_error = 'sending', timezone.now(), ''
    item.save()
    return item


def _finish(item, **values):
    """Saves the answer, unless a person already settled this post."""
    return ContentItem.objects.filter(pk=item.pk, status='sending').update(
        sending_since=None, updated_at=timezone.now(), **values)


def send(item, actor=None, retry=False):
    """Posts one approved item. Returns it, or None if it may not go out."""
    item = _claim(item, retry)
    if not item:
        return None
    try:
        remote, link = channels.publish(item)
    except Exception as error:
        known = isinstance(error, channels.ChannelError)
        if not known:
            channels.logger.exception('Posting failed')
        why = str(error) if known else 'Something went wrong on the website.'
        if not known or error.unsure:
            why += f' It may still have gone out, so look at your {item.get_channel_display()} page before you try again.'
        _finish(item, status='failed', post_error=why[:400])
        note(item, actor, 'Posting failed', why)
    else:
        _finish(item, status='published', published_at=timezone.now(), published_link=link[:500], remote_id=remote[:100])
        note(item, actor, f'Posted on {item.get_channel_display()} by the website', link)
        log(actor, 'Post published', item, link)
    item.refresh_from_db()
    return item


def send_due(limit=3):
    """Called by the timer. Returns (how many went out, when the next one is due)."""
    now = timezone.now()
    if channels.has_keys() and not Connection.objects.filter(checked_at__gt=now - timedelta(days=1)).exists():
        channels.test()
    drop_stale_approvals()
    waiting = ContentItem.objects.filter(status='scheduled', auto=True)
    for item in waiting.filter(publish_at__lt=now - TOO_LATE):
        why = 'The website missed the time for this post. Post it now, or choose a new time.'
        if ContentItem.objects.filter(pk=item.pk, status='scheduled').update(status='failed', post_error=why):
            note(item, None, 'Posting failed', why)
    sent = 0
    for item in waiting.filter(publish_at__lte=now).order_by('publish_at')[:limit]:
        done = send(item)
        sent += bool(done and done.status == 'published')
    return sent, waiting.order_by('publish_at').values_list('publish_at', flat=True).first()
