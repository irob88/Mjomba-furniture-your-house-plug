import json
import logging
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import HttpResponseNotFound, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .. import mpesa, services
from ..forms import SellerProductForm
from ..models import ListingPayment, ShopSettings

logger = logging.getLogger(__name__)


def callback_url(request):
    base = mpesa.CONF['CALLBACK_BASE'] or request.build_absolute_uri('/')[:-1]
    return base + reverse('mpesa_callback', args=[mpesa.CONF['CALLBACK_TOKEN']])


def seller_required(view):
    @login_required
    @wraps(view)
    def inner(request, *args, **kwargs):
        seller = getattr(request.user, 'seller_profile', None)
        if not seller:
            return redirect('seller_signup')
        return view(request, seller, *args, **kwargs)
    return inner


def approved_seller_required(view):
    @seller_required
    @wraps(view)
    def inner(request, seller, *args, **kwargs):
        if not seller.is_approved:
            messages.error(request, 'You can do this once your seller account is approved.')
            return redirect('seller_home')
        return view(request, seller, *args, **kwargs)
    return inner


def listing_seller_required(view):
    """Approved sellers, and new ones we are still reviewing."""
    @seller_required
    @wraps(view)
    def inner(request, seller, *args, **kwargs):
        if not seller.can_list:
            messages.error(request, 'Your seller account is not active, so you cannot list furniture.')
            return redirect('seller_home')
        return view(request, seller, *args, **kwargs)
    return inner


@seller_required
def home(request, seller):
    sales = list(seller.sales.select_related('product'))
    waiting = [s for s in sales if s.settlement_status == 'pending']
    return render(request, 'seller/home.html', {
        'seller': seller,
        'products': seller.products.exclude(status='archived').select_related('category'),
        'sales': sales[:50],
        'payments': seller.payments.select_related('product')[:30],
        'owed_to_you': sum(s.amount_to_settle for s in waiting if s.money_received_by == 'mjomba'),
        'you_owe': sum(s.amount_to_settle for s in waiting if s.money_received_by == 'seller'),
    })


@listing_seller_required
def product_edit(request, seller, pk=None):
    product = get_object_or_404(seller.products.exclude(status='archived'), pk=pk) if pk else None
    form = SellerProductForm(request.POST or None, request.FILES or None, instance=product, seller=seller)
    if request.method == 'POST' and form.is_valid():
        form.instance.status = 'pending'           # every change is reviewed
        form.instance.review_note = ''
        form.save()
        messages.success(request, 'Sent for approval. It goes live once we have checked it.')
        return redirect('seller_home')
    return render(request, 'seller/product_form.html', {'form': form, 'product': product, 'seller': seller})


@listing_seller_required
@require_POST
def product_action(request, seller, pk, action):
    product = get_object_or_404(seller.products, pk=pk)
    moves = {                                       # action: (allowed from, becomes, message)
        'hide': (('available',), 'inactive', 'Taken off sale.'),
        'show': (('inactive',), 'pending', 'Sent for a quick check before it goes back on sale.'),
        'archive': (('available', 'inactive', 'pending', 'rejected', 'awaiting-payment', 'sold'),
                    'archived', 'Removed from your list.'),
    }
    if action not in moves:
        return HttpResponseNotFound()
    allowed, status, message = moves[action]
    if product.status not in allowed:
        messages.error(request, 'That is not possible for this listing right now.')
    elif product.reserved_quantity:
        messages.error(request, 'A customer\'s confirmed order is holding this item.')
    else:
        product.status = status
        product.save(update_fields=['status'])
        messages.success(request, message)
    return redirect('seller_home')


@approved_seller_required
def pay(request, seller, pk):
    product = get_object_or_404(seller.products, pk=pk)
    pending = product.listing_payments.filter(status='pending').first()
    if request.method == 'POST':
        try:
            if 'cancel' in request.POST:
                if pending and not pending.checkout_request_id:
                    services.close_listing_payment(pending, 'cancelled', request.user, 'Cancelled by the seller')
            elif 'check' in request.POST and pending and pending.checkout_request_id:
                mpesa.check(pending)
            elif mpesa.enabled() and 'code' not in request.POST:
                payment = services.start_listing_payment(
                    product, request.POST.get('phone'), request.POST.get('plan'))
                try:
                    mpesa.send_prompt(payment, callback_url(request))
                except mpesa.MpesaError as error:
                    services.close_listing_payment(payment, 'failed', request.user, str(error))
                    raise services.RuleError(str(error))
            else:
                code = request.POST.get('code', '').strip().upper()[:30]
                if not (code.isalnum() and 8 <= len(code) <= 15):
                    raise services.RuleError('Enter the M-Pesa confirmation code from your SMS.')
                payment = services.start_listing_payment(
                    product, request.POST.get('phone'), request.POST.get('plan'))
                payment.claimed_receipt = code
                payment.save(update_fields=['claimed_receipt'])
                messages.success(request, 'Thank you. Your listing goes live once we have checked the payment.')
        except services.RuleError as error:
            messages.error(request, str(error))
        return redirect('seller_pay', pk)
    return render(request, 'seller/pay.html', {
        'plans': ShopSettings.load().plans_for(product.price),
        'product': product, 'pending': pending, 'last': product.listing_payments.first(), 'automatic': mpesa.enabled(), 'seller': seller})


@approved_seller_required
def pay_status(request, seller, pk):
    """The payment page asks this every few seconds until there is an answer."""
    payment = get_object_or_404(seller.products, pk=pk).listing_payments.first()
    if not payment:
        return JsonResponse({'status': 'none'})
    # At most one question to Safaricom every 3 seconds for each payment.
    if payment.status == 'pending' and cache.add(f'mpesa-check:{payment.pk}', 1, 3):
        mpesa.check(payment)
    response = JsonResponse({'status': payment.status})
    response['Cache-Control'] = 'no-store'
    return response


@csrf_exempt
@require_POST
def mpesa_callback(request, token):
    """Safaricom reports here. The message itself is never trusted."""
    if not mpesa.token_ok(token):
        return HttpResponseNotFound()
    try:
        result = json.loads(request.body)['Body']['stkCallback']
        payment = ListingPayment.objects.get(checkout_request_id=str(result['CheckoutRequestID']))
        items = {i['Name']: i.get('Value') for i in (result.get('CallbackMetadata') or {}).get('Item', [])}
        code = str(result['ResultCode'])
    except (ValueError, KeyError, TypeError, AttributeError, ListingPayment.DoesNotExist):
        logger.warning('M-Pesa callback did not match a payment')
        return JsonResponse({'ResultCode': 0, 'ResultDesc': 'Received'})
    if payment.status == 'pending':
        payment.callback_payload, payment.result_code = result, code[:20]
        payment.save(update_fields=['callback_payload', 'result_code'])
        try:
            full = float(items.get('Amount') or payment.amount) >= float(payment.amount)
        except (TypeError, ValueError):
            full = False
        if full:
            mpesa.check(payment, str(items.get('MpesaReceiptNumber') or ''))
        else:
            logger.warning('M-Pesa payment %s needs a manual check: wrong amount', payment.pk)
    elif payment.status == 'paid' and code == '0':
        # We already had the answer. Keep the receipt number that came with this.
        services.confirm_listing_payment(payment, str(items.get('MpesaReceiptNumber') or ''), by_mpesa=True)
    return JsonResponse({'ResultCode': 0, 'ResultDesc': 'Received'})
