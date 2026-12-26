import json
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from .. import seo, services, throttle
from ..forms import CheckoutForm, ReportForm
from ..models import Category, Order, Product

SORTS = {
    'new': ('Newest first', '-date_added'),
    'low': ('Price: low to high', 'price'),
    'high': ('Price: high to low', '-price'),
}


HERO_ITEMS = 6


def hero_products(products):
    """The front page advert: one kind of furniture a day, and different items when that kind comes round again."""
    kinds = {}
    for pk, category, parent in products.order_by('pk').values_list('pk', 'category_id', 'category__parent_id'):
        kinds.setdefault(parent or category, []).append(pk)
    if not kinds:
        return []
    round_number, kind = divmod(timezone.localdate().toordinal(), len(kinds))
    items = kinds[sorted(kinds)[kind]]
    start = round_number * HERO_ITEMS % len(items)
    chosen = (items[start:] + items[:start])[:HERO_ITEMS]
    found = products.in_bulk(chosen)
    return [found[pk] for pk in chosen if pk in found]


def home(request):
    public = Product.objects.public().select_related('category')
    popular = list(public.filter(is_popular=True)[:8])
    latest = list(public[:8])
    return render(request, 'store/home.html', {
        'hero': hero_products(public),
        'popular_products': popular,
        'new_arrivals': latest,
        'has_second_hand': public.filter(condition='second-hand').exists(),
        'structured_data': seo.shop_data(),
    })


def _price(text):
    try:
        value = Decimal(text)
        return value if value.is_finite() and 0 <= value < 10 ** 8 else None
    except (InvalidOperation, TypeError):
        return None


def catalogue(request, slug=None):
    category = get_object_or_404(Category, slug=slug) if slug else None
    get = request.GET
    products = Product.objects.public().select_related('category')
    if category:
        products = products.filter(category__in=category.family())
    q = get.get('q', '').replace('\x00', '').strip()[:100]
    for word in q.split():
        products = products.filter(
            Q(name__icontains=word) | Q(description__icontains=word) | Q(category__name__icontains=word))
    low, high = _price(get.get('min')), _price(get.get('max'))
    if low is not None:
        products = products.filter(price__gte=low)
    if high is not None:
        products = products.filter(price__lte=high)
    condition, ownership = get.get('condition', ''), get.get('ownership', '')
    if condition in dict(Product.CONDITION_CHOICES):
        products = products.filter(condition=condition)
    if ownership in dict(Product.OWNERSHIP_CHOICES):
        products = products.filter(ownership=ownership)
    sort = get.get('sort') if get.get('sort') in SORTS else 'new'
    page = Paginator(products.order_by(SORTS[sort][1], '-pk'), 24).get_page(get.get('page'))
    params = get.copy()
    params.pop('page', None)
    return render(request, 'store/catalogue.html', {
        'category': category, 'page': page,
        'subcategories': (category.parent or category).children.with_items() if category else [], 'q': q, 'sort': sort,
        'sorts': [(k, v[0]) for k, v in SORTS.items()],
        'conditions': Product.CONDITION_CHOICES, 'ownerships': Product.OWNERSHIP_CHOICES,
        'filtered': any((low is not None, high is not None, condition, ownership)),
        'query': params.urlencode(),
        'hide_from_search': bool(q) or not page.paginator.count,
    })


def product_detail(request, slug):
    product = get_object_or_404(
        Product.objects.select_related('category', 'seller').prefetch_related('extra_images'), slug=slug)
    live = Product.objects.public().filter(pk=product.pk).exists()
    seller = getattr(request.user, 'seller_profile', None) if request.user.is_authenticated else None
    owner = request.user.is_staff or (seller and product.seller_id == seller.pk)
    # A shared link to something already sold should say so, not break.
    if not live and product.status != 'sold' and not owner:
        return not_found(request)
    share = request.build_absolute_uri(product.get_absolute_url())
    if request.user.is_authenticated and not product.is_external:
        share += f'?ref={services.profile_for(request.user).referral_code}'
    return render(request, 'store/product_detail.html', {
        'product': product, 'live': live, 'share_url': share,
        'structured_data': seo.product_data(product, live),
        'enquiry_url': _enquiry_url(request, product),
        'related': Product.objects.public().filter(category=product.category).exclude(pk=product.pk)[:4],
    })


def _enquiry_url(request, product):
    return services.whatsapp_link(
        f'Hello Mjomba Your House Plug! I am interested in {product.name} (KSh {product.price:,.0f}). '
        f'{request.build_absolute_uri(product.get_absolute_url())}')


@require_GET
def ask(request, slug):
    """Second-hand items: on to WhatsApp only after the buyer accepts the safety rules."""
    product = get_object_or_404(Product.objects.public(), slug=slug)
    if product.condition == 'second-hand' and not request.GET.get('agree'):
        messages.error(request, 'Please tick the box to confirm the safety rules first.')
        return redirect(product)
    return redirect(_enquiry_url(request, product))


def report(request, slug):
    product = get_object_or_404(
        Product.objects.filter(Q(pk__in=Product.objects.public().values('pk')) | Q(status='sold')), slug=slug)
    form = ReportForm(request.POST or None)
    ip = throttle.client_ip(request)
    if request.method == 'POST' and form.is_valid():
        if throttle.blocked('report', ip, 10):
            form.add_error(None, 'Too many reports from here. Please call or WhatsApp us instead.')
        else:
            throttle.count('report', ip, 3600)
            form.instance.product = product
            form.instance.item_name = product.name[:200]
            form.instance.seller_name = (
                product.seller.business_name if product.seller else product.owner_label)[:200]
            form.save()
            return render(request, 'store/report.html', {'product': product, 'sent': True})
    return render(request, 'store/report.html', {'product': product, 'form': form})


def _ids(text, limit):
    ids = []
    for part in (text or '').split(','):
        if part.isascii() and part.isdigit() and len(part) < 12 and int(part) not in ids:
            ids.append(int(part))
    return ids[:limit]


def compare(request):
    ids = _ids(request.GET.get('ids'), 4)
    found = {p.pk: p for p in Product.objects.public().filter(pk__in=ids).select_related('category')}
    return render(request, 'store/compare.html', {'products': [found[i] for i in ids if i in found]})


@require_GET
def cart_data(request):
    """Current prices and stock, so an old cart never shows an old price."""
    services.release_expired_orders()
    products = Product.objects.public().filter(pk__in=_ids(request.GET.get('ids'), 50))
    response = JsonResponse({'products': [{
        'id': p.pk, 'name': p.name, 'price': str(p.price), 'url': p.get_absolute_url(),
        'image': p.card_image.url if p.card_image else '', 'owner': p.owner_label, 'used': p.condition == 'second-hand',
        'max': p.free_stock if p.availability_type == 'ready-stock' else 99,
    } for p in products]})
    response['Cache-Control'] = 'no-store'
    return response


def _read_lines(text):
    try:
        lines = {}
        for row in json.loads(text)[:50]:
            pk, quantity = int(row['id']), int(row['quantity'])
            if not 1 <= quantity <= 99 or pk in lines:
                raise ValueError
            lines[pk] = quantity
        return lines
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return {}


def cart(request):
    """The cart, and the form that turns it into a WhatsApp enquiry."""
    if request.method != 'POST':
        initial = {'referral': request.session.get('ref', '')}
        if request.user.is_authenticated:
            initial.update(name=request.user.first_name,
                           phone=services.profile_for(request.user).phone_number)
        return render(request, 'store/cart.html', {'form': CheckoutForm(initial=initial)})

    form = CheckoutForm(request.POST)
    ip = throttle.client_ip(request)
    if throttle.blocked('order', ip, 20):
        form.is_valid()
        form.add_error(None, 'Too many enquiries from here. Please try again in an hour, or call us.')
    elif form.is_valid():
        data = form.cleaned_data
        referrer = services.find_referrer(data['referral'])
        lines = _read_lines(request.POST.get('lines'))
        if not request.POST.get('agree') and Product.objects.filter(pk__in=lines, condition='second-hand').exists():
            form.add_error(None, 'Your cart has a second-hand item. Please tick the box to confirm the safety rules.')
        elif data['referral'] and not referrer:
            form.add_error('referral', 'We could not find that person. Check it, or leave this empty.')
        else:
            services.release_expired_orders()
            try:
                order = services.create_order(
                    lines=lines, name=data['name'], phone=data['phone'],
                    location=data['location'], note=data['note'], user=request.user, referrer=referrer,
                    source='link' if data['referral'].upper() == request.session.get('ref') else 'typed')
            except services.RuleError as error:
                form.add_error(None, str(error))
            else:
                throttle.count('order', ip, 3600)
                request.session['orders'] = (request.session.get('orders', []) + [order.reference])[-20:]
                return redirect('order_done', order.reference)
    return render(request, 'store/cart.html', {'form': form})


def order_done(request, reference):
    order = get_object_or_404(Order.objects.prefetch_related('items'), reference=reference)
    mine = reference in request.session.get('orders', []) or (
        request.user.is_authenticated and order.customer_id == request.user.pk)
    if not mine:
        return not_found(request)
    return render(request, 'store/order_done.html', {
        'order': order, 'whatsapp_url': services.whatsapp_link(services.order_message(order))})


def page(request, name):
    return render(request, f'store/pages/{name}.html')


def health(request):
    Category.objects.exists()
    return HttpResponse('ok', content_type='text/plain')


def robots(request):
    return HttpResponse(
        'User-agent: *\nDisallow: /dashboard/\nDisallow: /admin/\nDisallow: /accounts/\n'
        f'Disallow: /seller/\nDisallow: /cart/\nSitemap: {settings.SITE_URL}{reverse("sitemap")}\n',
        content_type='text/plain')


def sitemap(request):
    urls = [reverse('home'), reverse('catalogue'), reverse('services'), reverse('about'), reverse('contact'),
            reverse('policies'), reverse('second_hand'), reverse('returns'), reverse('delivery'), reverse('custom')]
    urls += [c.get_absolute_url() for c in Category.objects.with_items()]
    urls += [p.get_absolute_url() for p in Product.objects.public()[:5000]]
    return render(request, 'store/sitemap.xml',
                  {'urls': [settings.SITE_URL + u for u in urls]}, content_type='application/xml')


def not_found(request, exception=None):
    return render(request, '404.html', status=404)
