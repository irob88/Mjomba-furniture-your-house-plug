"""The raw records. Daily work happens in /dashboard/, which applies the business
rules, so money records can be read here but not changed."""
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin

from .models import (
    AuditLog, Category, CustomerProfile, ListingPayment, Order, OrderItem, OrderPayment, Product,
    ProductImage, Referral, Sale, SellerProfile, ShopSettings,
)


class ReadOnly:
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'position')
    search_fields = ('name',)


@admin.register(CustomerProfile)
class CustomerProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'phone_number', 'referral_code')
    search_fields = ('user__username', 'phone_number', 'referral_code')
    readonly_fields = ('referral_code',)


@admin.register(SellerProfile)
class SellerProfileAdmin(admin.ModelAdmin):
    list_display = ('business_name', 'user', 'phone_number', 'location', 'status', 'free_listing_used_at')
    list_filter = ('status',)
    search_fields = ('business_name', 'phone_number', 'user__username')
    readonly_fields = ('status', 'status_note', 'free_listing_used_at')


class ProductImageInline(ReadOnly, admin.TabularInline):
    model = ProductImage
    extra = 0


@admin.register(Product)
class ProductAdmin(ReadOnly, admin.ModelAdmin):
    list_display = ('name', 'category', 'price', 'quantity', 'reserved_quantity', 'ownership', 'seller',
                    'status', 'listing_expires_at', 'is_popular')
    list_filter = ('category', 'ownership', 'condition', 'status', 'availability_type', 'is_popular')
    search_fields = ('name', 'description', 'seller__business_name')
    inlines = [ProductImageInline]


@admin.register(ListingPayment)
class ListingPaymentAdmin(ReadOnly, admin.ModelAdmin):
    list_display = ('account_reference', 'seller', 'product', 'amount', 'status', 'mpesa_receipt_number',
                    'created_at')
    list_filter = ('status', 'created_at')
    search_fields = ('account_reference', 'mpesa_receipt_number', 'phone_number', 'seller__business_name')


class OrderItemInline(ReadOnly, admin.TabularInline):
    model = OrderItem
    extra = 0


@admin.register(Order)
class OrderAdmin(ReadOnly, admin.ModelAdmin):
    list_display = ('reference', 'customer_name', 'customer_phone', 'status', 'created_at')
    list_filter = ('status', 'created_at')
    search_fields = ('reference', 'customer_name', 'customer_phone')
    inlines = [OrderItemInline]


@admin.register(OrderPayment)
class OrderPaymentAdmin(ReadOnly, admin.ModelAdmin):
    list_display = ('order', 'kind', 'amount', 'mpesa_receipt_number', 'in_cash', 'created_at')
    list_filter = ('kind',)
    search_fields = ('order__reference', 'mpesa_receipt_number')


@admin.register(Sale)
class SaleAdmin(ReadOnly, admin.ModelAdmin):
    list_display = ('product', 'quantity_sold', 'unit_price', 'ownership', 'commission_amount',
                    'settlement_status', 'date_sold')
    list_filter = ('ownership', 'settlement_status', 'date_sold')
    search_fields = ('product__name', 'customer_name', 'customer_phone')


@admin.register(Referral)
class ReferralAdmin(ReadOnly, admin.ModelAdmin):
    list_display = ('referrer', 'referred_phone', 'amount', 'status', 'created_at')
    list_filter = ('status',)


@admin.register(AuditLog)
class AuditLogAdmin(ReadOnly, admin.ModelAdmin):
    list_display = ('created_at', 'actor', 'action', 'target', 'detail')
    list_filter = ('action',)


class OwnerProtectedUserAdmin(UserAdmin):
    """Only the shop owner may touch the owner's account or hand out Full admin."""

    def _owner_id(self):
        return ShopSettings.load().owner_id

    def _is_owner(self, request):
        owner_id = self._owner_id()
        return not owner_id or request.user.pk == owner_id

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.pk == self._owner_id() and request.user.pk != obj.pk:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.pk == self._owner_id():
            return False
        return super().has_delete_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None and obj.pk == self._owner_id():
            fields += ['is_superuser', 'is_staff', 'is_active', 'groups', 'user_permissions']
        elif not self._is_owner(request):
            fields += ['is_superuser', 'user_permissions']
        return fields

    def delete_queryset(self, request, queryset):
        super().delete_queryset(request, queryset.exclude(pk=self._owner_id()))


admin.site.unregister(get_user_model())
admin.site.register(get_user_model(), OwnerProtectedUserAdmin)
