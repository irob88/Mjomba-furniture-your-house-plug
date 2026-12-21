from .models import Category, ShopSettings


def shop(request):
    return {'shop': ShopSettings.load(), 'nav_categories': Category.objects.filter(parent=None)}
