import json
import logging
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseNotFound, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .. import mpesa, services
from ..forms import SellerProductForm
from ..models import ListingPayment

logger = logging.getLogger(__name__)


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


@approved_seller_required
def product_edit(request, seller, pk=None):
    product = get_object_or_404(seller.products.exclude(status='archived'), pk=pk) if pk else None
    form = SellerProductForm(request.POST or None, request.FILES or None, instance=product, seller=seller)
    if request.method == 'POST' and form.is_valid():
        form.instance.status = 'pending'           # every change is reviewed
        form.instance.review_note = ''
        form.save()
        messages.success(request, 'Sent for approval. It goes live once we have checked it.')
        return redirect('seller_home')
    return render(request, 'seller/product_form.html', {'form': form, 'product': product})


@approved_seller_required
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
                messages.info(request, 'Not confirmed yet. If you have paid, this page updates within a few minutes.')
            elif mpesa.enabled():
                payment = services.start_listing_payment(product, request.POST.get('phone'))
                try:
                    mpesa.send_prompt(payment, request.build_absolute_uri(
                        reverse('mpesa_callback', args=[mpesa.CONF['CALLBACK_TOKEN']])))
                except mpesa.MpesaError as error:
                    services.close_listing_payment(payment, 'failed', request.user, str(error))
                    raise services.RuleError(str(error))
                messages.success(request, 'Check your phone and enter your M-Pesa PIN.')
            else:
                code = request.POST.get('code', '').strip().upper()[:30]
                if not (code.isalnum() and 8 <= len(code) <= 15):
                    raise services.RuleError('Enter the M-Pesa confirmation code from your SMS.')
                payment = services.start_listing_payment(product, request.POST.get('phone'))
                payment.claimed_receipt = code
                payment.save(update_fields=['claimed_receipt'])
                messages.success(request, 'Thank you. Your listing goes live once we have checked the payment.')
        except services.RuleError as error:
            messages.error(request, str(error))
        return redirect('seller_pay', pk)
    return render(request, 'seller/pay.html', {
        'product': product, 'pending': pending, 'automatic': mpesa.enabled(), 'seller': seller})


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
            if code != '0':
                services.close_listing_payment(payment, 'failed', None, str(result.get('ResultDesc', '')))
            elif float(items.get('Amount') or 0) >= float(payment.amount) and mpesa.really_paid(payment):
                services.confirm_listing_payment(payment, str(items.get('MpesaReceiptNumber', '')))
        except (services.RuleError, mpesa.MpesaError, ValueError, TypeError) as error:
            # Stays pending, so an administrator can check it by hand.
            logger.warning('M-Pesa payment %s needs a manual check: %s', payment.pk, error)
    return JsonResponse({'ResultCode': 0, 'ResultDesc': 'Received'})
