
import uuid

from django.conf import settings
from django.db import models
from django.utils.text import slugify


class Category(models.Model):
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)

    def __str__(self):
        return self.name


class SellerProfile(models.Model):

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

    is_approved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.business_name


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
        ('inactive', 'Inactive'),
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

    description = models.TextField()
    price = models.DecimalField(max_digits=10, decimal_places=2)
    quantity = models.PositiveIntegerField(default=1)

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

    date_added = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.name) or 'product'
            candidate = base_slug
            number = 2

            while Product.objects.filter(
                slug=candidate
            ).exclude(pk=self.pk).exists():

                candidate = f'{base_slug}-{number}'
                number += 1

            self.slug = candidate

        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    @property
    def commission_rate(self):
        if self.ownership == 'business-owned':
            return 0

        if self.price < 4000:
            return 10

        return 15

    @property
    def referral_rate(self):
        if self.ownership != 'business-owned':
            return 0

        if self.price < 4000:
            return 10

        return 15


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

    @property
    def total_amount(self):
        return self.quantity_sold * self.unit_price

    def __str__(self):
        return f'{self.product.name} - {self.quantity_sold} sold'

