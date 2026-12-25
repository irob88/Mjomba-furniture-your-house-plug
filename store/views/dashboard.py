from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, DecimalField, ExpressionWrapper, F, ProtectedError, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .. import mpesa, services
from ..forms import CategoryForm, OrderPaymentForm, SaleForm, ShopSettingsForm, StaffProductForm
from ..models import (
    AuditLog, Category, ListingPayment, Order, Product, Referral, Sale, SellerProfile, SellerReport,
    ShopSettings,
)

TOTAL = ExpressionWrapper(F('quantity_sold') * F('unit_price'), output_field=DecimalField())


def staff(perm):
    """Staff only, and only with the named permission. Administrators have them all."""
    def wrap(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not request.user.is_staff or not request.user.has_perm('store.' + perm):
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return inner
    return wrap


def _page(request, rows):
    return Paginator(rows, 40).get_page(request.GET.get('page'))


def _try(request, done, action, *args, **kwargs):
    try:
        result = action(*args, **kwargs)
        messages.success(request, done if isinstance(done, str) else done(result))
        return True
    except services.RuleError as error:
        messages.error(request, str(error))
        return False


def _sum(rows, what):
    return rows.aggregate(x=Sum(what))['x'] or 0


@staff('view_product')
def home(request):
    services.release_expired_orders()
    now = timezone.now()
    context = {
        'counts': {
            'products': Product.objects.exclude(status='archived').count(),
            'available': Product.objects.public().count(),
            'sold': Product.objects.filter(status='sold').count(),
            'sellers': SellerProfile.objects.filter(status='approved').count(),
        },
        'todo': {
            'sellers': SellerProfile.objects.filter(status='pending').count(),
            'listings': Product.objects.filter(status='pending').count(),
            'reports': SellerReport.objects.filter(status='new').count(),
            'payments': ListingPayment.objects.filter(status='pending').count(),
            'orders': Order.objects.filter(status='new').count(),
            'referrals': Referral.objects.filter(status='pending').count(),
        },
        'popular': Product.objects.annotate(
            sold=Sum('sales__quantity_sold', default=0)).filter(sold__gt=0).order_by('-sold')[:5],
        'asked': Product.objects.annotate(asked=Count('order_items')).filter(asked__gt=0).order_by('-asked')[:5],
    }
    if request.user.has_perm('store.view_sale'):
        sales = Sale.objects.all()
        own = sales.filter(ownership='business-owned')
        fees = ListingPayment.objects.filter(status='paid')
        months = {}
        for rows, when, what, key in (
                (own, 'date_sold', TOTAL, 'own'), (sales, 'date_sold', 'commission_amount', 'commission'),
                (fees, 'paid_at', 'amount', 'fees')):
            for row in rows.annotate(m=TruncMonth(when)).values('m').annotate(x=Sum(what)).order_by('m'):
                months.setdefault(row['m'], {'own': 0, 'commission': 0, 'fees': 0})[key] = row['x']
        table = [{'month': m, **v, 'total': sum(v.values())} for m, v in sorted(months.items())][-12:]
        top = max([r['total'] for r in table] or [0]) or 1
        for row in table:
            row['bar'] = round(row['total'] * 100 / top)
        this = next((r for r in table if (r['month'].year, r['month'].month) ==
                     (timezone.localtime(now).year, timezone.localtime(now).month)), None)
        waiting = Sale.objects.filter(settlement_status='pending')
        context['money'] = {
            'sales': _sum(sales, TOTAL), 'own': _sum(own, TOTAL),
            'commission': _sum(sales, 'commission_amount'), 'fees': _sum(fees, 'amount'),
            'this_month': this['total'] if this else 0,
            'rewards': _sum(Referral.objects.filter(status='paid'), 'amount'),
            'owe_sellers': sum(s.amount_to_settle for s in waiting.filter(money_received_by='mjomba')),
            'sellers_owe': sum(s.amount_to_settle for s in waiting.filter(money_received_by='seller')),
            'owe_rewards': _sum(Referral.objects.filter(status='approved'), 'amount'),
        }
        context['months'] = table
    return render(request, 'dashboard/home.html', context)


# --------------------------------------------------------------- products

@staff('view_product')
def products(request):
    rows = Product.objects.select_related('category', 'seller')
    status, q = request.GET.get('status', ''), request.GET.get('q', '').strip()[:100]
    if status == 'expired':
        rows = rows.exclude(ownership='business-owned').filter(status='available').exclude(
            listing_expires_at__gt=timezone.now())
    elif status:
        rows = rows.filter(status=status)
    else:
        rows = rows.exclude(status='archived')
    if q:
        rows = rows.filter(Q(name__icontains=q) | Q(seller__business_name__icontains=q))
    return render(request, 'dashboard/products.html', {
        'page': _page(request, rows), 'status': status, 'q': q,
        'statuses': Product.STATUS_CHOICES + [('expired', 'Listing expired')]})


@staff('change_product')
def product_edit(request, pk=None):
    product = get_object_or_404(Product, pk=pk) if pk else None
    before = (product.price, product.quantity, product.status) if product else None
    form = StaffProductForm(request.POST or None, request.FILES or None, instance=product,
                            initial=None if pk else {'ownership': 'business-owned', 'condition': 'new'})
    if request.method == 'POST' and form.is_valid():
        saved = form.save()
        after = (saved.price, saved.quantity, saved.status)
        if before != after:
            services.log(request.user, 'Product changed' if before else 'Product added', saved,
                         f'price, stock, status: {before} to {after}' if before else f'{after}')
        messages.success(request, f'{saved.name} saved.')
        return redirect('dash_products')
    return render(request, 'dashboard/product_form.html', {'form': form, 'product': product})


@staff('change_product')
@require_POST
def product_action(request, pk, action):
    product = get_object_or_404(Product, pk=pk)
    if action == 'approve':
        _try(request, lambda r: f'Approved: {r}.', services.approve_listing, product, request.user)
    elif action == 'reject':
        _try(request, 'Listing rejected.', services.reject_listing, product, request.user,
             request.POST.get('note', ''))
    elif action in ('sold', 'inactive', 'archived'):
        if product.reserved_quantity:
            messages.error(request, 'A confirmed order is holding this item. Cancel or complete that first.')
        else:
            product.status = action
            product.save(update_fields=['status'])
            services.log(request.user, f'Product marked {action}', product)
            messages.success(request, f'{product.name}: {product.get_status_display().lower()}.')
    else:
        raise Http404
    return redirect(request.POST.get('next') if request.POST.get('next') in
                    ('/dashboard/products/?status=pending',) else 'dash_products')


@staff('change_category')
def categories(request, pk=None):
    category = get_object_or_404(Category, pk=pk) if pk else None
    if request.method == 'POST' and 'delete' in request.POST and category:
        try:
            category.delete()
            messages.success(request, 'Category deleted.')
        except ProtectedError:
            messages.error(request, 'This category still has products or types inside it. Move them first.')
        return redirect('dash_categories')
    form = CategoryForm(request.POST or None, instance=category)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Category saved.')
        return redirect('dash_categories')
    return render(request, 'dashboard/categories.html', {
        'form': form, 'category': category,
        'categories': _grouped(Category.objects.select_related('parent').annotate(n=Count('products')))})


def _grouped(categories):
    """Main categories, each followed by the types inside it."""
    rows = list(categories)
    mains = [c for c in rows if not c.parent_id]
    ordered = []
    for main in mains:
        ordered.append(main)
        ordered.extend(c for c in rows if c.parent_id == main.pk)
    return ordered


# ---------------------------------------------------------------- sellers

@staff('view_sellerprofile')
def sellers(request):
    rows = SellerProfile.objects.select_related('user').annotate(n=Count('products')).order_by('-created_at')
    status = request.GET.get('status', '')
    if status:
        rows = rows.filter(status=status)
    return render(request, 'dashboard/sellers.html', {
        'page': _page(request, rows), 'status': status, 'statuses': SellerProfile.STATUS_CHOICES})


@staff('change_sellerprofile')
@require_POST
def seller_action(request, pk):
    seller = get_object_or_404(SellerProfile, pk=pk)
    _try(request, f'{seller.business_name} updated.', services.set_seller_status, seller,
         request.POST.get('status', ''), request.user, request.POST.get('note', ''))
    return redirect('dash_sellers')


# ----------------------------------------------------------------- orders

@staff('view_order')
def orders(request):
    services.release_expired_orders()
    rows = Order.objects.prefetch_related('items')
    status = request.GET.get('status', '')
    if status:
        rows = rows.filter(status=status)
    return render(request, 'dashboard/orders.html', {
        'page': _page(request, rows), 'status': status, 'statuses': Order.STATUS_CHOICES})


@staff('view_order')
def order_detail(request, pk):
    services.release_expired_orders()
    order = get_object_or_404(
        Order.objects.prefetch_related('items__product__seller', 'sales', 'payments').select_related('referrer'), pk=pk)
    if request.method == 'POST':
        if not request.user.has_perm('store.change_order'):
            raise PermissionDenied
        action = request.POST.get('action')
        if action == 'confirm':
            _try(request, 'Confirmed. The stock is now held.', services.confirm_order, order, request.user)
        elif action == 'cancel':
            _try(request, lambda paid: f'Order cancelled. The customer had paid KSh {paid:,.0f}. Agree the refund with them.'
                 if paid else 'Order cancelled.', services.cancel_order, order, request.user,
                 request.POST.get('note', ''))
        elif action == 'complete':
            if not request.user.has_perm('store.add_sale'):
                raise PermissionDenied
            _try(request, 'Sale recorded and stock updated.', services.complete_order, order, request.user,
                 request.POST.get('money') or None)
        elif action == 'record':
            if not request.user.has_perm('store.add_sale'):
                raise PermissionDenied
            _record_payment(request, order)
        return redirect('dash_order', pk)
    return render(request, 'dashboard/order_detail.html', {
        'pay_form': OrderPaymentForm(order=order),
        'order': order, 'external': any(i.product.is_external for i in order.items.all()),
        'whatsapp_url': f'https://wa.me/{order.customer_phone}'})


def _record_payment(request, order):
    form = OrderPaymentForm(request.POST, order=order)
    if not form.is_valid():
        messages.error(request, ' '.join(e for errors in form.errors.values() for e in errors))
        return
    d = form.cleaned_data
    _try(request, 'Payment recorded.', services.record_order_payment, order, d['kind'], d['amount'],
         request.user, d['receipt'], d['cash'], d['agreed'])


# ------------------------------------------------------------------ money

@staff('view_sale')
def sales(request):
    rows = Sale.objects.select_related('product', 'seller', 'order')
    show = request.GET.get('show', '')
    if show == 'owe':
        rows = rows.filter(settlement_status='pending', money_received_by='mjomba')
    elif show == 'owed':
        rows = rows.filter(settlement_status='pending', money_received_by='seller')
    return render(request, 'dashboard/sales.html', {'page': _page(request, rows), 'show': show})


@staff('add_sale')
def sale_new(request):
    form = SaleForm(request.POST or None, initial={'product': request.GET.get('product')})
    if request.method == 'POST' and form.is_valid():
        d = form.cleaned_data
        if _try(request, 'Sale recorded.', services.record_sale, d['product'], d['quantity'], d['unit_price'],
                request.user, d['customer_name'], d['customer_phone'], d['money'] or None):
            return redirect('dash_sales')
    return render(request, 'dashboard/sale_form.html', {'form': form})


@staff('change_sale')
@require_POST
def sale_settle(request, pk):
    _try(request, 'Marked as settled.', services.settle_sale, get_object_or_404(Sale, pk=pk), request.user,
         request.POST.get('reference', ''))
    return redirect('dash_sales')


@staff('view_listingpayment')
def payments(request):
    return render(request, 'dashboard/payments.html', {
        'automatic': mpesa.enabled(),
        'page': _page(request, ListingPayment.objects.select_related('seller', 'product', 'verified_by'))})


@staff('change_listingpayment')
@require_POST
def payment_action(request, pk):
    payment = get_object_or_404(ListingPayment, pk=pk)
    if request.POST.get('action') == 'verify':
        _try(request, 'Payment verified.', services.confirm_listing_payment, payment,
             request.POST.get('receipt', ''), request.user)
    elif request.POST.get('action') == 'check':
        result = mpesa.check(payment)
        messages.info(request, {'paid': 'M-Pesa says it was paid. The payment is verified.',
                                'failed': 'M-Pesa says it was not paid.'}.get(result, 'M-Pesa has no answer yet.'))
    else:
        _try(request, 'Payment rejected.', services.close_listing_payment, payment, 'failed', request.user,
             'We could not find this payment.')
    return redirect('dash_payments')


@staff('view_sellerprofile')
def reports(request):
    return render(request, 'dashboard/reports.html', {
        'page': _page(request, SellerReport.objects.select_related('product').order_by('status', '-created_at'))})


@staff('change_sellerprofile')
@require_POST
def report_action(request, pk):
    report = get_object_or_404(SellerReport, pk=pk)
    if report.status == 'new':
        report.status = 'reviewed'
        report.save(update_fields=['status'])
        services.log(request.user, 'Report reviewed', report, report.get_reason_display())
        messages.success(request, 'Report marked as reviewed.')
    return redirect('dash_reports')


@staff('view_referral')
def referrals(request):
    return render(request, 'dashboard/referrals.html', {
        'page': _page(request, Referral.objects.select_related(
            'referrer__customer_profile', 'sale__product', 'sale__order'))})


@staff('change_referral')
@require_POST
def referral_action(request, pk):
    _try(request, 'Reward updated.', services.move_referral, get_object_or_404(Referral, pk=pk),
         request.POST.get('status', ''), request.user, request.POST.get('reference', ''))
    return redirect('dash_referrals')


@staff('change_shopsettings')
def shop_settings(request):
    form = ShopSettingsForm(request.POST or None, instance=ShopSettings.load())
    if request.method == 'POST' and form.is_valid():
        changed = ', '.join(f'{f}={form.cleaned_data[f]}' for f in form.changed_data)
        form.save()
        if changed:
            services.log(request.user, 'Settings changed', 'Shop settings', changed)
        messages.success(request, 'Settings saved.')
        return redirect('dash_settings')
    return render(request, 'dashboard/settings.html', {'form': form})


@staff('view_auditlog')
def history(request):
    return render(request, 'dashboard/history.html', {
        'page': _page(request, AuditLog.objects.select_related('actor'))})


# ------------------------------------------------------------------- team

def owner_only(view):
    """The Team page: full admins only."""
    @wraps(view)
    def inner(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_superuser:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return inner


@owner_only
def team(request):
    User = get_user_model()
    if request.method == 'POST':
        person = get_object_or_404(User, pk=request.POST.get('user'))
        _try(request, lambda label: f'{person.username} is now: {label}.', services.set_team_role,
             person, request.POST.get('role', ''), request.user)
        return redirect(request.get_full_path())
    q = request.GET.get('q', '').strip()[:100]
    rows = User.objects.filter(is_active=True).prefetch_related('groups').order_by('-is_superuser', 'username')
    if q:
        rows = rows.filter(Q(username__icontains=q) | Q(email__icontains=q) | Q(first_name__icontains=q)
                           | Q(last_name__icontains=q) | Q(customer_profile__phone_number__icontains=q))
    else:
        rows = rows.filter(Q(is_staff=True) | Q(is_superuser=True))
    page = _page(request, rows)
    for person in page:
        person.role = services.team_role(person)
    owner_id = ShopSettings.load().owner_id
    is_owner = request.user.pk == owner_id or not owner_id
    roles = services.TEAM_ROLES if is_owner else [r for r in services.TEAM_ROLES if r[0] != 'full']
    return render(request, 'dashboard/team.html', {
        'page': page, 'q': q, 'roles': roles, 'owner_id': owner_id, 'is_owner': is_owner})
