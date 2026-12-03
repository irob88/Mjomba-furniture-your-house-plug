
from django.contrib import admin
from .models import (
    Category,
    Product,
    Sale,
    SellerProfile,
    ListingPayment,
)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name',)
    search_fields = ('name',)


@admin.register(SellerProfile)
class SellerProfileAdmin(admin.ModelAdmin):
    list_display = (
        'business_name',
        'user',
        'phone_number',
        'location',
        'is_approved',
        'free_listing_used_at',
    )

    list_filter = ('is_approved',)
    search_fields = (
        'business_name',
        'phone_number',
        'user__username',
    )


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'category',
        'price',
        'quantity',
        'ownership',
        'seller',
        'status',
        'listing_expires_at',
        'is_popular',
    )

    list_filter = (
        'category',
        'ownership',
        'condition',
        'status',
        'availability_type',
        'is_popular',
    )

    search_fields = (
        'name',
        'description',
        'seller_name',
        'seller_phone',
    )

    prepopulated_fields = {'slug': ('name',)}


@admin.register(ListingPayment)
class ListingPaymentAdmin(admin.ModelAdmin):
    list_display = (
        'account_reference',
        'seller',
        'product',
        'amount',
        'status',
        'mpesa_receipt_number',
        'created_at',
    )

    list_filter = ('status', 'created_at')

    search_fields = (
        'account_reference',
        'mpesa_receipt_number',
        'phone_number',
        'seller__business_name',
    )

    readonly_fields = (
        'account_reference',
        'created_at',
        'paid_at',
        'callback_payload',
    )


@admin.register(Sale)
class SaleAdmin(admin.ModelAdmin):
    list_display = (
        'product',
        'quantity_sold',
        'unit_price',
        'date_sold',
    )

    list_filter = ('date_sold',)

    search_fields = (
        'product__name',
        'customer_name',
        'customer_phone',
    )

    readonly_fields = ('date_sold',)

