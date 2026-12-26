from django.conf import settings

from .models import Category, ShopSettings


def shop(request):
    return {'shop': ShopSettings.load(), 'site_url': settings.SITE_URL,
            'nav_categories': Category.objects.with_items().filter(parent=None)}
