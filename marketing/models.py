import hashlib
import json

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from store.models import Product, ProductImage

# code: (name, longest text it accepts, where to post it by hand)
CHANNELS = {
    'facebook': ('Facebook', 5000, [
        'Open your Facebook Page and press Create post.', 'Add the photo, then paste the text.', 'Press Post.']),
    'instagram': ('Instagram', 2200, [
        'Open Instagram and press +, then Post.', 'Choose the photo and paste the text as the caption.',
        'Links cannot be tapped in a caption, so keep the website link in your profile.', 'Press Share.']),
    'tiktok': ('TikTok', 2200, [
        'Film the video by following the script.', 'Upload it in TikTok and paste the caption.', 'Press Post.']),
    'whatsapp': ('WhatsApp Status', 700, [
        'Open WhatsApp and go to Updates, then add a status.', 'Choose the photo and paste the text.', 'Press Send.']),
    'google': ('Google Business Profile', 1500, [
        'Open your Business Profile and press Add update.', 'Add the photo and paste the text.',
        'Add the product link as the button, then press Post.']),
    'website': ('Website', 2000, ['Send this text to whoever updates the website.']),
}
CHANNEL_CHOICES = [(code, row[0]) for code, row in CHANNELS.items()]


class MarketingSettings(models.Model):
    """The one row of marketing rules. Promises stay blocked until the owner confirms them."""

    business_name = models.CharField('Name used in posts', max_length=100, default='Mjomba Your House Plug')
    tone = models.TextField(
        'How posts should sound', max_length=500, default='Friendly, clear Kenyan English. Honest and never pushy.')
    delivery_rules = models.TextField(
        'Delivery rules', max_length=500, blank=True, help_text='Exactly what customers may be told.')
    delivery_confirmed = models.BooleanField(
        'These delivery rules are correct', default=False,
        help_text='Until you tick this, no post may promise free delivery.')
    free_delivery_new_only = models.BooleanField(
        'Free delivery is for new items only', default=True,
        help_text='Posts about second-hand items may not promise it.')
    payment_rules = models.TextField(
        'Payment rules', max_length=500, blank=True, help_text='For example when customers pay, and any deposit.')
    payment_confirmed = models.BooleanField(
        'These payment rules are correct', default=False,
        help_text='Until you tick this, no post may mention deposits or paying on delivery.')
    posts_per_week = models.PositiveSmallIntegerField(
        'Posts you plan each week', default=3, validators=[MinValueValidator(1), MaxValueValidator(50)])
    best_times = models.CharField('Best times to post', max_length=100, blank=True, help_text='For example 7pm to 9pm')

    auto_facebook = models.BooleanField(
        'Post to Facebook by itself after I approve', default=False, db_default=False, help_text='Works once Facebook is connected.')
    auto_instagram = models.BooleanField(
        'Post to Instagram by itself after I approve', default=False, db_default=False, help_text='Works once Instagram is connected.')

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]


class ContentItem(models.Model):
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('needs-info', 'Needs information'),
        ('awaiting', 'Awaiting approval'),
        ('approved', 'Approved'),
        ('scheduled', 'Scheduled'),
        ('sending', 'Being posted'),
        ('published', 'Published'),
        ('rejected', 'Rejected'),
        ('failed', 'Failed'),
    ]
    SOURCE_CHOICES = [('typed', 'Typed by hand'), ('starter', 'Starter text')]

    product = models.ForeignKey(Product, on_delete=models.PROTECT, null=True, blank=True, related_name='content')
    photo = models.ForeignKey(
        ProductImage, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', help_text='Empty: main photo')
    channel = models.CharField('Where', max_length=20, choices=CHANNEL_CHOICES)
    campaign = models.CharField('Campaign name', max_length=100, blank=True)
    caption = models.TextField('Text', max_length=5000, blank=True)
    publish_at = models.DateTimeField('When to post', null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft', db_index=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default='typed')
    review_note = models.CharField(max_length=300, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    approved_at = models.DateTimeField(null=True)
    approved_print = models.CharField(max_length=64, blank=True)
    # The owner approved it knowing the website would post it.
    auto = models.BooleanField(default=False, db_default=False)
    sending_since = models.DateTimeField(null=True)
    post_error = models.CharField(max_length=400, blank=True, default='', db_default='')
    remote_id = models.CharField(max_length=100, blank=True, default='', db_default='')
    published_at = models.DateTimeField(null=True)
    published_link = models.URLField(max_length=500, blank=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.get_channel_display()}: {self.product or self.campaign or "post"}'

    @property
    def image(self):
        if self.photo_id:
            return self.photo.image
        return self.product.image if self.product else None

    def fingerprint(self):
        """Changes whenever anything the owner approved changes, including the live price and stock."""
        p = self.product
        facts = [self.channel, self.caption, str(self.publish_at and self.publish_at.timestamp()),
                 self.image.name if self.image else '']
        if p:
            facts += [p.pk, p.name, f'{p.price:.2f}', p.status, p.free_stock > 0]
        return hashlib.sha256(json.dumps(facts).encode()).hexdigest()


class ContentEvent(models.Model):
    """Everything that happened to one post. Never edited."""

    item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name='events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    action = models.CharField(max_length=60)
    detail = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']


class Connection(models.Model):
    """What Meta answered the last time we asked. Keys are never stored here."""

    channel = models.CharField(max_length=20, choices=CHANNEL_CHOICES, unique=True)
    ok = models.BooleanField(default=False)
    name = models.CharField(max_length=200, blank=True)
    account = models.CharField(max_length=60, blank=True)
    error = models.CharField(max_length=300, blank=True)
    checked_at = models.DateTimeField(null=True)


class SheetImport(models.Model):
    """A spreadsheet waiting for someone to choose which changes to keep."""

    file_name = models.CharField(max_length=200)
    changes = models.JSONField(default=list)        # [{product, name, field, old, new}]
    problems = models.JSONField(default=list)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    applied_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ['-created_at']
