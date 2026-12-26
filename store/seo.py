"""Facts about the shop and its items, in the form search engines read (schema.org)."""
import json

from django.conf import settings
from django.templatetags.static import static
from django.utils.safestring import mark_safe

from .models import ShopSettings


def absolute(url):
    if url.startswith('http://res.cloudinary'):
        return 'https' + url[4:]
    return url if url.startswith('http') else settings.SITE_URL + url


def _script(data):
    # Sellers type names and descriptions, so nothing in them may close the script tag.
    text = json.dumps({'@context': 'https://schema.org', **data}, ensure_ascii=False)
    for char in '<>&\u2028\u2029':
        text = text.replace(char, f'\\u{ord(char):04x}')
    return mark_safe(f'<script type="application/ld+json">{text}</script>')


def shop_data():
    shop = ShopSettings.load()
    data = {
        '@type': 'FurnitureStore', 'name': 'Mjomba Your House Plug', 'url': settings.SITE_URL + '/',
        'image': absolute(static('store/images/logo.webp')), 'telephone': '+' + shop.whatsapp_number,
        'address': {'@type': 'PostalAddress', 'addressLocality': 'Nairobi', 'addressCountry': 'KE'},
        'areaServed': 'Nairobi', 'currenciesAccepted': 'KES',
    }
    if shop.email:
        data['email'] = shop.email
    return _script(data)


def product_data(product, live):
    if not live:
        stock = 'SoldOut'
    elif product.availability_type == 'made-to-order':
        stock = 'MadeToOrder'
    else:
        stock = 'InStock' if product.free_stock else 'OutOfStock'
    seller = product.seller.business_name if product.is_external and product.seller else 'Mjomba Furniture'
    return _script({
        '@type': 'Product', 'name': product.name, 'description': product.description,
        'image': [absolute(product.image.url)] + [absolute(p.image.url) for p in product.extra_images.all()],
        'category': product.category.name,
        'offers': {
            '@type': 'Offer', 'url': settings.SITE_URL + product.get_absolute_url(),
            'price': f'{product.price:.2f}', 'priceCurrency': 'KES',
            'availability': f'https://schema.org/{stock}',
            'itemCondition': 'https://schema.org/' + (
                'UsedCondition' if product.condition == 'second-hand' else 'NewCondition'),
            'seller': {'@type': 'Organization', 'name': seller},
        },
    })
