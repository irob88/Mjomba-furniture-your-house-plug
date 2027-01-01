import secrets
import uuid
from decimal import ROUND_UP, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify


def video_storage():
    """Cloudinary keeps videos apart from photos."""
    if settings.CLOUDINARY_URL:
        from cloudinary_storage.storage import VideoMediaCloudinaryStorage
        return VideoMediaCloudinaryStorage()
    return default_storage


def unique_slug(model, text, pk=None, fallback='item'):
    """A slug no other row uses, always short enough for the 50-character column."""
    base = slugify(text)[:42].strip('-') or fallback
    candidate, number = base, 2
    while model.objects.filter(slug=candidate).exclude(pk=pk).exists():
        candidate = f'{base}-{number}'
        number += 1
    return candidate


def new_reference():
    # No 0/O or 1/I, so it can be read out over the phone.
    return 'MJ-' + ''.join(secrets.choice('23456789ABCDEFGHJKLMNPQRSTUVWXYZ') for _ in range(8))


def new_referral_code():
    return ''.join(secrets.choice('23456789ABCDEFGHJKLMNPQRSTUVWXYZ') for _ in range(8))


class ShopSettings(models.Model):
    """The one row of business rules an administrator can change."""

    percent = [MinValueValidator(0), MaxValueValidator(100)]

    phone = models.CharField('Phone shown to customers', max_length=20, default='0794605921')
    whatsapp_number = models.CharField(
        max_length=15, default='254794605921',
        help_text='International format, digits only, e.g. 254794605921')
    email = models.EmailField(blank=True)
    payment_instructions = models.CharField(
        max_length=300, blank=True,
        help_text='Shown to sellers and customers, e.g. "M-Pesa Till 123456, or Send Money to 0712 345 678"')

    # What a seller pays depends on the price of the item: see fee_bands.
    # Longer stays cost the same per day: 5 days, 10 days, or a month.
    STAYS = (('short', 1), ('long', 2), ('month', 6))
    fee = [MinValueValidator(1), MaxValueValidator(1000)]
    fee_up_to_1500 = models.DecimalField(
        'Listing fee, items up to KSh 1,500', max_digits=8, decimal_places=2, default=60, validators=fee)
    listing_fee = models.DecimalField(
        'Listing fee, items KSh 1,501 to 5,000', max_digits=8, decimal_places=2, default=100, validators=fee)
    fee_up_to_10000 = models.DecimalField(
        'Listing fee, items KSh 5,001 to 10,000', max_digits=8, decimal_places=2, default=130, validators=fee)
    fee_above_10000 = models.DecimalField(
        'Listing fee, items above KSh 10,000', max_digits=8, decimal_places=2, default=199, validators=fee)
    listing_days = models.PositiveIntegerField(
        'Days a paid listing stays up', default=5, validators=[MinValueValidator(1)],
        help_text='Sellers can also pay for 2 or 6 times as long, at the same rate per day')
    # No longer used. Kept so the previous version of the site still runs while a new one goes live.
    long_listing_fee = models.DecimalField(max_digits=8, decimal_places=2, default=200, editable=False)
    long_listing_days = models.PositiveIntegerField(default=10, editable=False)
    free_listing_hours = models.PositiveIntegerField(
        'Hours a new seller\'s free listing stays up', default=24, validators=[MinValueValidator(1)])

    commission_threshold = models.DecimalField(
        'Commission threshold (KSh)', max_digits=10, decimal_places=2, default=4000)
    commission_below = models.DecimalField(
        'Commission below the threshold (%)', max_digits=5, decimal_places=2, default=10, validators=percent)
    commission_above = models.DecimalField(
        'Commission at or above the threshold (%)', max_digits=5, decimal_places=2, default=15, validators=percent)

    referral_below = models.DecimalField(
        'Referral reward below the threshold (%)', max_digits=5, decimal_places=2, default=10, validators=percent)
    referral_above = models.DecimalField(
        'Referral reward at or above the threshold (%)', max_digits=5, decimal_places=2, default=15, validators=percent)

    deposit_percent = models.PositiveSmallIntegerField(
        'Deposit for customised furniture (% of the price)', default=40, db_default=40,
        validators=[MinValueValidator(1), MaxValueValidator(99)])

    reservation_hours = models.PositiveIntegerField(
        'Hours a confirmed order holds stock', default=48, validators=[MinValueValidator(1)])

    # The shop owner. Nobody else can change this account or its access.
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
                              editable=False, related_name='+')

    class Meta:
        verbose_name_plural = 'shop settings'

    def __str__(self):
        return 'Shop settings'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @property
    def fee_bands(self):
        """(highest item price or None, fee, words)"""
        return [(1500, self.fee_up_to_1500, 'Up to 1,500'),
                (5000, self.listing_fee, '1,501 to 5,000'),
                (10000, self.fee_up_to_10000, '5,001 to 10,000'),
                (None, self.fee_above_10000, 'Above 10,000')]

    def plans_for(self, price):
        """What a seller can choose for an item at this price: (code, fee, days)."""
        fee = next(fee for top, fee, _ in self.fee_bands if top is None or price <= top)
        return [(code, fee * times, self.listing_days * times) for code, times in self.STAYS]

    @property
    def fee_table(self):
        """The same prices as rows and columns, for showing to sellers."""
        return {'days': [self.listing_days * times for _, times in self.STAYS],
                'rows': [(words, [fee * times for _, times in self.STAYS]) for _, fee, words in self.fee_bands]}

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]


class CategoryQuerySet(models.QuerySet):

    def with_items(self):
        """Categories a shopper would find something in, counting the types inside them."""
        filled = Product.objects.public().order_by().values('category')
        return self.filter(Q(pk__in=filled) | Q(pk__in=Category.objects.filter(
            pk__in=filled, parent__isnull=False).order_by().values('parent')))


class Category(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True, blank=True)
    parent = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.PROTECT, related_name='children',
        verbose_name='Inside',
        help_text='Leave empty for a main category. Choose one (e.g. Beds) to make this a type within it.')
    description = models.TextField(blank=True)
    position = models.PositiveIntegerField(default=0, help_text='Lower numbers come first')

    objects = CategoryQuerySet.as_manager()

    class Meta:
        ordering = ['position', 'name']
        verbose_name_plural = 'categories'

    def family(self):
        """This category and the types inside it."""
        return [self, *self.children.all()]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(Category, self.name, self.pk, 'category')
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('category', args=[self.slug])

    def __str__(self):
        return f'{self.parent.name} › {self.name}' if self.parent_id else self.name


class CustomerProfile(models.Model):
    """Phone number and referral code for anyone with an account."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='customer_profile')
    phone_number = models.CharField(max_length=20, blank=True)
    referral_code = models.CharField(max_length=12, unique=True, default=new_referral_code, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.user} ({self.referral_code})'


class SellerProfile(models.Model):

    STATUS_CHOICES = [
        ('pending', 'Waiting for approval'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
        ('suspended', 'Suspended'),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='seller_profile'
    )

    business_name = models.CharField(max_length=150)
    phone_number = models.CharField(max_length=20)
    location = models.CharField(max_length=100, default='Nairobi')

    free_listing_used_at = models.DateTimeField(
        null=True,
        blank=True
    )

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    status_note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def can_list(self):
        """New sellers may prepare listings while we review them. Nothing shows until both are approved."""
        return self.status in ('approved', 'pending')

    @property
    def is_approved(self):
        return self.status == 'approved'

    def __str__(self):
        return self.business_name


class ProductQuerySet(models.QuerySet):

    def public(self):
        """What shoppers may see. Expired listings drop out by themselves."""
        return self.filter(
            Q(ownership='business-owned') |
            Q(listing_expires_at__gt=timezone.now(), seller__status='approved'),
            status='available',
        )

    def in_stock(self):
        return self.filter(quantity__gt=F('reserved_quantity'))


class Product(models.Model):

    OWNERSHIP_CHOICES = [
        ('business-owned', 'Mjomba Furniture Owned'),
        ('external-online', 'External Seller - Online'),
        ('consignment', 'External Seller - Consignment'),
    ]

    CONDITION_CHOICES = [
        ('new', 'New'),
        ('second-hand', 'Second-hand'),
    ]

    STATUS_CHOICES = [
        ('available', 'Available'),
        ('reserved', 'Reserved'),
        ('sold', 'Sold'),
        ('pending', 'Pending Approval'),
        ('awaiting-payment', 'Approved - Listing Fee Due'),
        ('rejected', 'Rejected'),
        ('inactive', 'Unavailable'),
        ('archived', 'Archived'),
    ]

    AVAILABILITY_CHOICES = [
        ('ready-stock', 'Ready Stock'),
        ('made-to-order', 'Made to Order'),
    ]

    name = models.CharField(max_length=200)
    slug = models.SlugField(unique=True, blank=True)

    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name='products'
    )

    seller = models.ForeignKey(
        'SellerProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='products'
    )

    # For adverts and the product sheet. All optional. The database fills these in by itself,
    # so the previous version of the site can still add products.
    sku = models.CharField('Product code', max_length=40, unique=True, null=True, blank=True)
    dimensions = models.CharField('Size', max_length=100, blank=True, default='', db_default='', help_text='For example 5 x 6 ft')
    material = models.CharField(max_length=100, blank=True, default='', db_default='')
    colour = models.CharField(max_length=60, blank=True, default='', db_default='')

    description = models.TextField()
    price = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('1'))])
    quantity = models.PositiveIntegerField(default=1)
    reserved_quantity = models.PositiveIntegerField(default=0, editable=False)

    ownership = models.CharField(
        max_length=30,
        choices=OWNERSHIP_CHOICES
    )

    condition = models.CharField(
        max_length=20,
        choices=CONDITION_CHOICES
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='available'
    )

    availability_type = models.CharField(
        max_length=20,
        choices=AVAILABILITY_CHOICES,
        default='ready-stock'
    )

    image = models.ImageField(upload_to='products/')
    thumbnail = models.ImageField(upload_to='products/thumbs/', blank=True, editable=False)
    video = models.FileField(upload_to='products/videos/', storage=video_storage, blank=True, editable=False)

    location = models.CharField(
        max_length=100,
        default='Nairobi'
    )

    seller_name = models.CharField(max_length=150, blank=True)
    seller_phone = models.CharField(max_length=20, blank=True)

    is_popular = models.BooleanField(
        default=False,
        verbose_name='Popular Product'
    )

    listing_started_at = models.DateTimeField(
        null=True,
        blank=True
    )

    listing_expires_at = models.DateTimeField(
        null=True,
        blank=True
    )

    # What the price was when staff last approved it, so a change stands out in review.
    approved_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, editable=False)
    review_note = models.CharField(
        max_length=300, blank=True, help_text='Shown to the seller, e.g. why a listing was rejected')

    date_added = models.DateTimeField(auto_now_add=True)

    objects = ProductQuerySet.as_manager()

    class Meta:
        ordering = ['-date_added']
        constraints = [
            models.CheckConstraint(
                condition=Q(reserved_quantity__lte=F('quantity')),
                name='reserved_not_more_than_stock'),
        ]

    def clean(self):
        if self.ownership == 'business-owned' and self.seller_id:
            raise ValidationError({'seller': 'Mjomba-owned furniture cannot have an external seller.'})
        if self.ownership in ('external-online', 'consignment') and not self.seller_id:
            raise ValidationError({'seller': 'Choose the external seller who owns this furniture.'})
        if self.is_external and self.condition != 'second-hand':
            raise ValidationError({'condition': 'Outside sellers can only sell second-hand items here.'})

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(Product, self.name, self.pk, 'product')
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('product_detail', args=[self.slug])

    @property
    def video_url(self):
        """On Cloudinary, ask for an MP4 that every phone and browser can play."""
        if not self.video:
            return ''
        return self.video.url.replace(
            'http://res.cloudinary', 'https://res.cloudinary').replace(
            '/video/upload/', '/video/upload/c_limit,w_1280,q_auto,f_mp4/')

    @property
    def card_image(self):
        return self.thumbnail or self.image

    @property
    def is_external(self):
        return self.ownership != 'business-owned'

    @property
    def free_stock(self):
        return max(0, self.quantity - self.reserved_quantity)

    @property
    def listing_active(self):
        return bool(self.listing_expires_at and self.listing_expires_at > timezone.now())

    @property
    def listing_expired(self):
        return self.is_external and self.status == 'available' and not self.listing_active

    @property
    def status_label(self):
        return 'Listing expired' if self.listing_expired else self.get_status_display()

    @property
    def owner_label(self):
        return {'business-owned': 'Sold by Mjomba',
                'external-online': 'Independent seller',
                'consignment': 'On consignment at Mjomba'}[self.ownership]

    def __str__(self):
        return self.name

    @property
    def commission_rate(self):
        if not self.is_external:
            return Decimal(0)
        shop = ShopSettings.load()
        return shop.commission_below if self.price < shop.commission_threshold else shop.commission_above

    @property
    def referral_rate(self):
        if self.is_external:
            return Decimal(0)
        shop = ShopSettings.load()
        return shop.referral_below if self.price < shop.commission_threshold else shop.referral_above


class ProductImage(models.Model):
    """Extra photographs. Product.image stays the main one."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='extra_images')
    image = models.ImageField(upload_to='products/')
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f'Photo of {self.product}'


class ListingPayment(models.Model):

    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('paid', 'Paid'),
        ('failed', 'Failed'),
        ('cancelled', 'Cancelled'),
    ]

    account_reference = models.CharField(
        max_length=40,
        unique=True,
        default=uuid.uuid4,
        editable=False
    )

    seller = models.ForeignKey(
        SellerProfile,
        on_delete=models.PROTECT,
        related_name='payments'
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name='listing_payments'
    )

    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    phone_number = models.CharField(max_length=20)

    listing_days = models.PositiveIntegerField(default=5)

    # What the seller typed. Not proof of payment until it is checked.
    claimed_receipt = models.CharField(max_length=30, blank=True)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending'
    )

    merchant_request_id = models.CharField(
        max_length=100,
        blank=True
    )

    checkout_request_id = models.CharField(
        max_length=100,
        unique=True,
        null=True,
        blank=True
    )

    mpesa_receipt_number = models.CharField(
        max_length=30,
        unique=True,
        null=True,
        blank=True
    )

    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='+')

    result_code = models.CharField(max_length=20, blank=True)
    result_description = models.TextField(blank=True)

    callback_payload = models.JSONField(
        default=dict,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.account_reference} - {self.status}'


class Order(models.Model):
    """A WhatsApp enquiry. It only holds stock once staff confirm it."""

    STATUS_CHOICES = [
        ('new', 'New enquiry'),
        ('confirmed', 'Confirmed - stock held'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
        ('expired', 'Reservation expired'),
    ]

    reference = models.CharField(max_length=20, unique=True, default=new_reference, editable=False)
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='orders')
    customer_name = models.CharField(max_length=150)
    customer_phone = models.CharField(max_length=20)
    delivery_location = models.CharField(max_length=200)
    note = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='new')
    referrer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='referred_orders')
    referral_source = models.CharField(max_length=20, blank=True)
    reserved_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def total(self):
        return sum((i.subtotal for i in self.items.all()), Decimal(0))

    @property
    def paid(self):
        return sum((p.amount for p in self.payments.all()), Decimal(0))

    @property
    def balance(self):
        return max(Decimal(0), self.total - self.paid)

    @property
    def has_custom_item(self):
        # Second-hand items never take a deposit, whatever their availability says.
        return bool(self._custom_items())

    def _custom_items(self):
        return [i for i in self.items.all()
                if i.product.availability_type == 'made-to-order' and i.product.condition != 'second-hand']

    @property
    def deposit_needed(self):
        """What the customer pays before a custom design is made, in whole shillings."""
        price = sum(i.unit_price * i.quantity for i in self._custom_items())
        return (price * ShopSettings.load().deposit_percent / 100).quantize(Decimal(1), ROUND_UP) if price else 0

    def __str__(self):
        return self.reference


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='order_items')
    product_name = models.CharField(max_length=200)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])

    class Meta:
        constraints = [models.UniqueConstraint(fields=['order', 'product'], name='one_line_per_product')]

    @property
    def subtotal(self):
        return self.unit_price * self.quantity

    def __str__(self):
        return f'{self.quantity} x {self.product_name}'


class OrderPayment(models.Model):
    """Money from a customer: a deposit on a custom design, or the payment after delivery.
    Staff record it. Customers are never sent an M-Pesa prompt."""

    KIND_CHOICES = [('deposit', 'Deposit'), ('delivery', 'Payment after delivery')]

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name='payments')
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('1'))])
    mpesa_receipt_number = models.CharField(max_length=30, unique=True, null=True, blank=True)
    in_cash = models.BooleanField(default=False)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.order} - {self.get_kind_display()} KSh {self.amount}'


class Sale(models.Model):

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name='sales'
    )

    quantity_sold = models.PositiveIntegerField()

    unit_price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    customer_name = models.CharField(
        max_length=150,
        blank=True
    )

    customer_phone = models.CharField(
        max_length=20,
        blank=True
    )

    date_sold = models.DateTimeField(auto_now_add=True)

    # Copied at the moment of sale, so later changes to the product or the
    # commission rates never rewrite history.
    MONEY_CHOICES = [
        ('mjomba', 'Mjomba received the money'),
        ('seller', 'The seller received the money'),
    ]
    SETTLEMENT_CHOICES = [
        ('none', 'Nothing to settle'),
        ('pending', 'Not settled yet'),
        ('settled', 'Settled'),
    ]
    order = models.ForeignKey(Order, on_delete=models.PROTECT, null=True, blank=True, related_name='sales')
    seller = models.ForeignKey(SellerProfile, on_delete=models.PROTECT, null=True, blank=True, related_name='sales')
    ownership = models.CharField(max_length=30, choices=Product.OWNERSHIP_CHOICES, default='business-owned')
    commission_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    commission_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    money_received_by = models.CharField(max_length=10, choices=MONEY_CHOICES, default='mjomba')
    settlement_status = models.CharField(max_length=10, choices=SETTLEMENT_CHOICES, default='none')
    settlement_reference = models.CharField(max_length=60, blank=True)
    settled_at = models.DateTimeField(null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        ordering = ['-date_sold']

    @property
    def total_amount(self):
        return self.quantity_sold * self.unit_price

    @property
    def seller_share(self):
        return self.total_amount - self.commission_amount if self.seller_id else Decimal(0)

    @property
    def amount_to_settle(self):
        """What changes hands: the seller's share, or the commission owed to Mjomba."""
        if self.settlement_status == 'none':
            return Decimal(0)
        return self.seller_share if self.money_received_by == 'mjomba' else self.commission_amount

    def __str__(self):
        return f'{self.product.name} - {self.quantity_sold} sold'


class Referral(models.Model):

    STATUS_CHOICES = [
        ('pending', 'Waiting for approval'),
        ('approved', 'Approved - not paid yet'),
        ('paid', 'Paid'),
        ('rejected', 'Rejected'),
    ]

    # One sale can only ever earn one reward.
    sale = models.OneToOneField(Sale, on_delete=models.PROTECT, related_name='referral')
    referrer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='referrals')
    referred_customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    referred_phone = models.CharField(max_length=20)
    source = models.CharField(max_length=20, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    payout_reference = models.CharField(max_length=60, blank=True)
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.referrer} - KSh {self.amount}'


class SellerReport(models.Model):
    """A buyer telling us about a seller who asked for money early, or worse."""

    REASON_CHOICES = [
        ('advance', 'Asked me to pay before I saw the item'),
        ('deposit', 'Asked for a deposit, booking fee or transport fee'),
        ('misleading', 'The item is not as described'),
        ('fake-payment', 'Suspicious payment message'),
        ('other', 'Something else suspicious'),
    ]
    STATUS_CHOICES = [('new', 'New'), ('reviewed', 'Reviewed')]

    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, related_name='reports')
    # Kept as text too, so the report still makes sense if the listing goes.
    item_name = models.CharField(max_length=200)
    seller_name = models.CharField(max_length=200)
    reason = models.CharField('What happened?', max_length=20, choices=REASON_CHOICES)
    details = models.TextField('Tell us more', max_length=1000)
    phone = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='new')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.seller_name}: {self.item_name}'[:200]


class AuditLog(models.Model):
    """Who did what. Never edited or deleted through the site."""

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    action = models.CharField(max_length=60)
    target = models.CharField(max_length=200)
    detail = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.action}: {self.target}'
