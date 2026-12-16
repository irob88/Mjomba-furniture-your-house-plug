"""The business rules. Views and the dashboard call these; they never change
stock, money or statuses on their own."""
import re
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from .models import (
    AuditLog, CustomerProfile, ListingPayment, Order, OrderItem, OrderPayment, Product,
    Referral, Sale, SellerProfile, ShopSettings,
)

CENT = Decimal('0.01')


class RuleError(Exception):
    """A business rule said no. The message is safe to show to the user."""


def log(actor, action, target, detail=''):
    AuditLog.objects.create(
        actor=actor if actor and actor.is_authenticated else None,
        action=action, target=str(target)[:200], detail=str(detail)[:500])


def normalise_phone(raw):
    """0712345678, +254 712 345678 and 254712345678 all become 254712345678."""
    digits = re.sub(r'\D', '', raw or '')
    if digits.startswith('0') and len(digits) == 10:
        digits = '254' + digits[1:]
    elif len(digits) == 9 and digits[0] in '17':
        digits = '254' + digits
    return digits if re.fullmatch(r'254[17]\d{8}', digits) else ''


def profile_for(user):
    return CustomerProfile.objects.get_or_create(user=user)[0]


# ---------------------------------------------------------------- sellers

def set_seller_status(seller, status, actor, note=''):
    if status not in dict(SellerProfile.STATUS_CHOICES):
        raise RuleError('That is not a seller status.')
    seller.status, seller.status_note = status, note[:300]
    seller.save(update_fields=['status', 'status_note'])
    log(actor, f'Seller {status}', seller, note)


# --------------------------------------------------------------- listings

def _start_listing(product, duration):
    """Adds time. Renewing early keeps whatever is left."""
    now = timezone.now()
    start = max(now, product.listing_expires_at or now)
    product.listing_started_at = now
    product.listing_expires_at = start + duration
    product.status = 'available'
    product.review_note = ''
    product.save(update_fields=['listing_started_at', 'listing_expires_at', 'status', 'review_note'])


@transaction.atomic
def approve_listing(product, actor):
    product = Product.objects.select_for_update().get(pk=product.pk)
    if not product.is_external:
        raise RuleError('Only external sellers\' listings need approval.')
    if product.status not in ('pending', 'rejected'):
        raise RuleError('This listing is not waiting for approval.')
    if not product.seller_id:
        raise RuleError('This listing has no seller.')
    seller = SellerProfile.objects.select_for_update().get(pk=product.seller_id)
    if not seller.is_approved:
        raise RuleError('Approve the seller first.')

    shop = ShopSettings.load()
    if product.listing_active:                      # an edit to a live, paid listing
        product.status, product.review_note = 'available', ''
        product.save(update_fields=['status', 'review_note'])
        result = 'live again'
    elif seller.free_listing_used_at is None:       # one free listing per seller, ever
        seller.free_listing_used_at = timezone.now()
        seller.save(update_fields=['free_listing_used_at'])
        _start_listing(product, timedelta(hours=shop.free_listing_hours))
        result = f'live free for {shop.free_listing_hours} hours'
    else:
        product.status, product.review_note = 'awaiting-payment', ''
        product.save(update_fields=['status', 'review_note'])
        result = 'waiting for the listing fee'
    log(actor, 'Listing approved', product, result)
    return result


@transaction.atomic
def reject_listing(product, actor, note=''):
    product = Product.objects.select_for_update().get(pk=product.pk)
    if not product.is_external or product.status != 'pending':
        raise RuleError('This listing is not waiting for approval.')
    product.status, product.review_note = 'rejected', note[:300]
    product.save(update_fields=['status', 'review_note'])
    log(actor, 'Listing rejected', product, note)


@transaction.atomic
def start_listing_payment(product, phone):
    product = Product.objects.select_for_update().get(pk=product.pk)
    if product.status not in ('awaiting-payment', 'available') or not product.is_external:
        raise RuleError('This listing must be approved before you pay for it.')
    if not product.seller.is_approved:
        raise RuleError('Your seller account is not active.')
    phone = normalise_phone(phone)
    if not phone:
        raise RuleError('Enter a valid Kenyan phone number, for example 0712 345 678.')
    if product.listing_payments.filter(status='pending').exists():
        raise RuleError('A payment for this listing is already being checked.')
    shop = ShopSettings.load()
    return ListingPayment.objects.create(
        seller=product.seller, product=product, amount=shop.listing_fee,
        listing_days=shop.listing_days, phone_number=phone)


def receipt_used(receipt):
    """One M-Pesa code can only ever pay for one thing."""
    return (ListingPayment.objects.filter(mpesa_receipt_number=receipt).exists()
            or OrderPayment.objects.filter(mpesa_receipt_number=receipt).exists())


@transaction.atomic
def confirm_listing_payment(payment, receipt, actor=None, by_mpesa=False):
    """The only way a paid listing goes live. Safe to call twice."""
    payment = ListingPayment.objects.select_for_update().get(pk=payment.pk)
    if payment.status == 'paid':
        if by_mpesa and receipt and not payment.mpesa_receipt_number:
            payment.mpesa_receipt_number = receipt.strip().upper()[:30]
            payment.save(update_fields=['mpesa_receipt_number'])
        return payment
    if payment.status != 'pending':
        raise RuleError('This payment was already closed.')
    receipt = (receipt or '').strip().upper()
    # Safaricom sometimes confirms before it sends the receipt number.
    if not (by_mpesa and not receipt) and not re.fullmatch(r'[A-Z0-9]{8,15}', receipt):
        raise RuleError('Enter the M-Pesa confirmation code, for example SFK7X2Y9QP.')
    if receipt and receipt_used(receipt):
        raise RuleError('That M-Pesa code was already used for another payment.')
    payment.status, payment.paid_at = 'paid', timezone.now()
    payment.mpesa_receipt_number, payment.verified_by = receipt or None, actor
    payment.save()

    product = Product.objects.select_for_update().get(pk=payment.product_id)
    under_review = product.status in ('pending', 'rejected', 'inactive', 'archived')
    status, note = product.status, product.review_note
    _start_listing(product, timedelta(days=payment.listing_days))
    if under_review:                # paid time counts, but it still needs approval
        product.status, product.review_note = status, note
        product.save(update_fields=['status', 'review_note'])
    log(actor, 'Listing payment verified', product, f'KSh {payment.amount}, {receipt or "no receipt number yet"}, {"by M-Pesa" if by_mpesa else "by hand"}')
    return payment


@transaction.atomic
def close_listing_payment(payment, status, actor=None, reason=''):
    payment = ListingPayment.objects.select_for_update().get(pk=payment.pk)
    if payment.status != 'pending':
        raise RuleError('This payment was already closed.')
    payment.status, payment.result_description = status, reason[:500]
    payment.save(update_fields=['status', 'result_description'])
    log(actor, f'Listing payment {status}', payment.product, reason)


# ------------------------------------------------------- referrals: who?

def find_referrer(text):
    """A referral code or phone number, as a customer might type it."""
    text = (text or '').strip()
    if not text:
        return None
    by_code = CustomerProfile.objects.filter(referral_code__iexact=text).select_related('user').first()
    if by_code:
        return by_code.user
    phone = normalise_phone(text)
    if not phone:
        return None
    matches = list(CustomerProfile.objects.filter(phone_number=phone).select_related('user')[:2])
    return matches[0].user if len(matches) == 1 else None


# ----------------------------------------------------------------- orders

@transaction.atomic
def create_order(*, lines, name, phone, location, note='', user=None, referrer=None, source=''):
    """lines is {product_id: quantity}. Prices always come from the database."""
    products = {p.pk: p for p in Product.objects.public().filter(pk__in=lines)}
    if not lines or len(products) != len(lines):
        raise RuleError('Something in your cart is no longer for sale. Please review your cart.')
    for pk, quantity in lines.items():
        product = products[pk]
        if product.availability_type == 'ready-stock' and quantity > product.free_stock:
            raise RuleError(f'Only {product.free_stock} of "{product.name}" available.')
    if user and not user.is_authenticated:
        user = None
    if referrer and (referrer == user or profile_for(referrer).phone_number == phone):
        referrer = None                              # nobody refers themselves
    order = Order.objects.create(
        customer=user, customer_name=name, customer_phone=phone, delivery_location=location,
        note=note, referrer=referrer, referral_source=source if referrer else '')
    OrderItem.objects.bulk_create([
        OrderItem(order=order, product=products[pk], product_name=products[pk].name,
                  unit_price=products[pk].price, quantity=quantity)
        for pk, quantity in lines.items()])
    return order


def whatsapp_link(text):
    return f'https://wa.me/{ShopSettings.load().whatsapp_number}?text={quote(text)}'


def order_message(order):
    lines = [f'Hello Mjomba Furniture! I would like to order ({order.reference}):', '']
    for item in order.items.all():
        lines += [item.product_name, f'Quantity: {item.quantity}', f'Price: KSh {item.unit_price:,.0f}',
                  f'Subtotal: KSh {item.subtotal:,.0f}', '']
    lines += [f'Total: KSh {order.total:,.0f}', f'Name: {order.customer_name}',
              f'Delivery location: {order.delivery_location}']
    if order.note:
        lines.append(f'Note: {order.note}')
    return '\n'.join(lines)


def _lock_products(order):
    """Locked in a fixed order so two orders cannot deadlock each other."""
    ids = [i.product_id for i in order.items.all()]
    return {p.pk: p for p in Product.objects.select_for_update().filter(pk__in=ids).order_by('pk')}


def _holds_stock(product):
    return product.availability_type == 'ready-stock'


def _release(order):
    products = _lock_products(order)
    for item in order.items.all():
        product = products[item.product_id]
        product.reserved_quantity = max(0, product.reserved_quantity - item.quantity)
        product.save(update_fields=['reserved_quantity'])


@transaction.atomic
def confirm_order(order, actor):
    """Holds the stock for a limited time."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status not in ('new', 'expired'):
        raise RuleError('Only a new or expired order can be confirmed.')
    products = _lock_products(order)
    for item in order.items.all():
        product = products[item.product_id]
        if product.status != 'available':
            raise RuleError(f'"{product.name}" is no longer for sale.')
        if not _holds_stock(product):
            continue
        if item.quantity > product.free_stock:
            raise RuleError(f'Only {product.free_stock} of "{product.name}" free. Other orders hold the rest.')
        product.reserved_quantity += item.quantity
        product.save(update_fields=['reserved_quantity'])
    order.status = 'confirmed'
    # Custom designs hold no stock and take time to make, so they never run out of time.
    holds = any(_holds_stock(p) for p in products.values())
    order.reserved_until = timezone.now() + timedelta(
        hours=ShopSettings.load().reservation_hours) if holds and not order.paid else None
    order.save(update_fields=['status', 'reserved_until'])
    log(actor, 'Order confirmed', order)
    return order


@transaction.atomic
def cancel_order(order, actor, reason=''):
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status in ('completed', 'cancelled'):
        raise RuleError('This order is already closed.')
    if order.status == 'confirmed':
        _release(order)
    order.status, order.reserved_until = 'cancelled', None
    order.save(update_fields=['status', 'reserved_until'])
    paid = order.paid
    log(actor, 'Order cancelled', order, f'{reason} Customer had paid KSh {paid}.' if paid else reason)
    return paid


def release_expired_orders():
    """Gives back stock from confirmed orders that ran out of time."""
    done = 0
    for pk in Order.objects.filter(
            status='confirmed', reserved_until__lte=timezone.now()).values_list('pk', flat=True):
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=pk)
            if order.status != 'confirmed' or order.reserved_until > timezone.now():
                continue
            _release(order)
            order.status, order.reserved_until = 'expired', None
            order.save(update_fields=['status', 'reserved_until'])
            log(None, 'Reservation expired', order)
            done += 1
    return done


# ------------------------------------------------------ customers' payments

PROMPT_LIMIT = 250000       # the most M-Pesa moves in one payment


@transaction.atomic
def start_order_payment(order, kind, amount, actor, phone='', agreed=False, prompt=False):
    """Customers pay after delivery. A deposit is only for custom designs, and only
    when the customer is happy to pay one."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status != 'confirmed':
        raise RuleError('Confirm the order before taking any money.')
    if order.payments.filter(status='pending').exists():
        raise RuleError('A payment for this order is already being checked.')
    balance = order.balance
    if balance <= 0:
        raise RuleError('This order is already fully paid.')
    if kind == 'deposit':
        if not order.has_custom_item:
            raise RuleError('Deposits are only for made-to-order furniture.')
        if not agreed:
            raise RuleError('Tick the box to say the customer agreed to a deposit.')
        if not amount or amount < 1 or amount >= balance:
            raise RuleError('The deposit must be less than what is left to pay.')
    elif kind == 'delivery':
        amount = amount or balance
        if amount < 1 or amount > balance:
            raise RuleError(f'The most left to pay is KSh {balance:,.0f}.')
    else:
        raise RuleError('Choose a deposit or a payment after delivery.')
    if prompt and (amount != int(amount) or amount > PROMPT_LIMIT):
        raise RuleError('An M-Pesa prompt needs whole shillings, up to KSh 250,000.')
    phone = normalise_phone(phone or order.customer_phone)
    if not phone:
        raise RuleError('Enter a valid Kenyan phone number.')
    return OrderPayment.objects.create(
        order=order, kind=kind, amount=amount, phone_number=phone, recorded_by=actor)


@transaction.atomic
def confirm_order_payment(payment, receipt='', actor=None, by_mpesa=False, cash=False):
    payment = OrderPayment.objects.select_for_update().get(pk=payment.pk)
    receipt = (receipt or '').strip().upper()
    if payment.status == 'paid':
        if by_mpesa and receipt and not payment.mpesa_receipt_number:
            payment.mpesa_receipt_number = receipt[:30]
            payment.save(update_fields=['mpesa_receipt_number'])
        return payment
    if payment.status != 'pending':
        raise RuleError('This payment was already closed.')
    if not cash and not (by_mpesa and not receipt) and not re.fullmatch(r'[A-Z0-9]{8,15}', receipt):
        raise RuleError('Enter the M-Pesa confirmation code, or choose cash.')
    if receipt and receipt_used(receipt):
        raise RuleError('That M-Pesa code was already used for another payment.')
    payment.status, payment.paid_at, payment.in_cash = 'paid', timezone.now(), cash
    payment.mpesa_receipt_number = None if cash else receipt or None
    payment.save()
    # A customer who has paid something keeps their order, however long it takes.
    Order.objects.filter(pk=payment.order_id).update(reserved_until=None)
    how = 'cash' if cash else 'by M-Pesa' if by_mpesa else f'by hand, {receipt}'
    log(actor, f'{payment.get_kind_display()} received', payment.order, f'KSh {payment.amount}, {how}')
    return payment


@transaction.atomic
def record_order_payment(order, kind, amount, actor, receipt='', cash=False, agreed=False):
    """Money that came by Till or in cash, typed in by staff."""
    payment = start_order_payment(order, kind, amount, actor, agreed=agreed)
    return confirm_order_payment(payment, receipt, actor, cash=cash)


def confirm_payment(payment, receipt=''):
    """What M-Pesa confirms: a seller's listing fee or a customer's payment."""
    act = confirm_order_payment if isinstance(payment, OrderPayment) else confirm_listing_payment
    return act(payment, receipt, by_mpesa=True)


@transaction.atomic
def fail_payment(payment, reason):
    if not isinstance(payment, OrderPayment):
        return close_listing_payment(payment, 'failed', None, reason)
    payment = OrderPayment.objects.select_for_update().get(pk=payment.pk)
    if payment.status != 'pending':
        raise RuleError('This payment was already closed.')
    payment.status, payment.result_description = 'failed', reason[:500]
    payment.save(update_fields=['status', 'result_description'])


# ------------------------------------------------------------------ sales

def rate_for(price, low, high):
    return low if price < ShopSettings.load().commission_threshold else high


def commission_for(ownership, unit_price, quantity):
    """(rate, amount). Based on the price of one item, as in the agreed table."""
    if ownership == 'business-owned':
        return Decimal(0), Decimal(0)
    shop = ShopSettings.load()
    rate = rate_for(unit_price, shop.commission_below, shop.commission_above)
    return rate, (unit_price * quantity * rate / 100).quantize(CENT, ROUND_HALF_UP)


def _record_line(product, quantity, unit_price, *, actor, name, phone, order=None, money=None):
    """The caller already holds the lock on product."""
    if _holds_stock(product):
        if quantity > product.free_stock:
            raise RuleError(f'Only {product.free_stock} of "{product.name}" free to sell.')
        product.quantity -= quantity
        if product.quantity == 0:
            product.status = 'sold'
        product.save(update_fields=['quantity', 'status'])
    rate, commission = commission_for(product.ownership, unit_price, quantity)
    if not product.is_external:
        money = 'mjomba'
    elif money not in ('mjomba', 'seller'):
        money = 'mjomba' if product.ownership == 'consignment' else 'seller'
    sale = Sale.objects.create(
        product=product, quantity_sold=quantity, unit_price=unit_price,
        customer_name=name, customer_phone=phone, order=order,
        seller=product.seller if product.is_external else None,
        ownership=product.ownership, commission_rate=rate, commission_amount=commission,
        money_received_by=money, settlement_status='pending' if product.is_external else 'none',
        recorded_by=actor)
    log(actor, 'Sale recorded', product, f'{quantity} x KSh {unit_price}, commission KSh {commission}')
    return sale


@transaction.atomic
def record_sale(product, quantity, unit_price, actor, name='', phone='', money=None):
    """A sale that did not come through a website order."""
    if quantity < 1 or unit_price <= 0:
        raise RuleError('Enter a quantity and a price above zero.')
    product = Product.objects.select_for_update().get(pk=product.pk)
    return _record_line(product, quantity, unit_price, actor=actor, name=name, phone=phone, money=money)


@transaction.atomic
def complete_order(order, actor, money=None):
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status != 'confirmed':
        raise RuleError('Confirm the order before completing it.')
    if order.payments.filter(status='pending').exists():
        raise RuleError('A payment is still being checked. Wait for the answer first.')
    if not money and order.paid:
        money = 'mjomba'                 # the customer has been paying us, not the seller
    _release(order)                      # swap the hold for a real sale
    products = _lock_products(order)
    sales = [
        _record_line(products[item.product_id], item.quantity, item.unit_price, actor=actor,
                     name=order.customer_name, phone=order.customer_phone, order=order, money=money)
        for item in order.items.all()]
    order.status, order.reserved_until = 'completed', None
    order.save(update_fields=['status', 'reserved_until'])
    _create_referrals(order, sales)
    log(actor, 'Order completed', order, f'KSh {order.total}')
    return sales


@transaction.atomic
def settle_sale(sale, actor, reference):
    sale = Sale.objects.select_for_update().get(pk=sale.pk)
    if sale.settlement_status != 'pending':
        raise RuleError('This sale has nothing left to settle.')
    reference = (reference or '').strip()
    if not reference:
        raise RuleError('Enter the payment reference, for example the M-Pesa code.')
    amount = sale.amount_to_settle
    sale.settlement_status, sale.settled_at = 'settled', timezone.now()
    sale.settlement_reference = reference[:60]
    sale.save(update_fields=['settlement_status', 'settled_at', 'settlement_reference'])
    log(actor, 'Sale settled', sale, f'KSh {amount}, {reference}')


# -------------------------------------------------------------- referrals

def _create_referrals(order, sales):
    """Only Mjomba-owned items, and only on a buyer's first completed order."""
    if not order.referrer_id:
        return
    referrer_phone = profile_for(order.referrer).phone_number
    if order.referrer_id == order.customer_id or referrer_phone == order.customer_phone:
        return
    bought_before = Order.objects.filter(
        status='completed', customer_phone=order.customer_phone).exclude(pk=order.pk).exists()
    if bought_before:
        return
    shop = ShopSettings.load()
    for sale in sales:
        if sale.ownership != 'business-owned':
            continue
        rate = rate_for(sale.unit_price, shop.referral_below, shop.referral_above)
        amount = (sale.total_amount * rate / 100).quantize(CENT, ROUND_HALF_UP)
        if amount > 0:
            Referral.objects.create(
                sale=sale, referrer=order.referrer, referred_customer=order.customer,
                referred_phone=order.customer_phone, source=order.referral_source, amount=amount)


@transaction.atomic
def move_referral(referral, status, actor, reference='', note=''):
    referral = Referral.objects.select_for_update().get(pk=referral.pk)
    allowed = {'pending': ('approved', 'rejected'), 'approved': ('paid', 'rejected')}
    if status not in allowed.get(referral.status, ()):
        raise RuleError(f'A reward that is "{referral.get_status_display()}" cannot become "{status}".')
    if status == 'paid':
        if not reference.strip():
            raise RuleError('Enter the payment reference before marking it paid.')
        referral.payout_reference, referral.paid_at = reference.strip()[:60], timezone.now()
    referral.status, referral.note = status, (note or referral.note)[:300]
    referral.save()
    log(actor, f'Referral {status}', referral, reference or note)
