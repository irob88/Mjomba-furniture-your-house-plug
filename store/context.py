from django.conf import settings

from .models import Category, ShopSettings


# Visits are counted on these pages only: nothing about logins, carts, orders, sellers or staff.
COUNTED = {'home', 'catalogue', 'category', 'product_detail', 'services', 'about', 'contact', 'policies', 'returns',
           'delivery', 'custom', 'second_hand', 'terms', 'privacy'}


def ga_id(request):
    at = getattr(request.resolver_match, 'url_name', None)
    user = getattr(request, 'user', None)
    return settings.GA_ID if at in COUNTED and not (user and user.is_staff) else ''


def shop(request):
    return {'shop': ShopSettings.load(), 'site_url': settings.SITE_URL, 'ga_id': ga_id(request),
            'nav_categories': Category.objects.with_items().filter(parent=None)}
