import atexit
import io
import json
import os
import shutil
import tempfile
import threading
from datetime import datetime, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from . import mpesa, services
from .models import (
    AuditLog, Category, CustomerProfile, ListingPayment, Order, Product, Referral, Sale, SellerProfile, SellerReport,
    ShopSettings,
)

MEDIA = tempfile.mkdtemp()
FAST = override_settings(MEDIA_ROOT=MEDIA, PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])


def remove_photos(maker=os.getpid()):
    # Parallel test workers share the folder, so only the process that made it may delete it.
    if os.getpid() == maker:
        shutil.rmtree(MEDIA, ignore_errors=True)


atexit.register(remove_photos)


def photo(name='p.jpg', size=(800, 600), gps=False):
    out, image = io.BytesIO(), Image.new('RGB', size, 'purple')
    exif = Image.Exif()
    if gps:
        exif[0x010F] = 'SecretPhone'
    image.save(out, 'JPEG', exif=exif)
    return SimpleUploadedFile(name, out.getvalue(), 'image/jpeg')


class Base:
    def setUp(self):
        self.category = Category.objects.create(name='Sofas')
        self.admin = User.objects.create_superuser('boss', 'b@x.co', 'pw')

    def user(self, name, phone=''):
        user = User.objects.create_user(name, password='pw')
        CustomerProfile.objects.create(user=user, phone_number=phone)
        return user

    def seller(self, name='shop', status='approved'):
        return SellerProfile.objects.create(
            user=self.user(name), business_name=name, phone_number='254711000111', status=status)

    def product(self, name='Sofa', price=5000, ownership='business-owned', **kw):
        if ownership != 'business-owned' and 'seller' not in kw:
            kw['seller'] = self.seller(f'seller-{name}'.replace(' ', ''))
        if ownership != 'business-owned':
            kw.setdefault('listing_expires_at', timezone.now() + timedelta(days=1))
        kw.setdefault('category', self.category)
        return Product.objects.create(
            name=name, description='Nice', price=price, ownership=ownership,
            condition='new', image='products/x.jpg', **kw)

    def order(self, lines, phone='254722000222', **kw):
        return services.create_order(lines=lines, name='Buyer', phone=phone, location='Ruiru', **kw)

    def sell(self, product, quantity=1, **kw):
        order = services.confirm_order(self.order({product.pk: quantity}, **kw), self.admin)
        return services.complete_order(order, self.admin)[0]


@FAST
class Money(Base, TestCase):

    def test_commission_table(self):
        for price, expected in ((3000, 300), (3999, 399.9), (4000, 600), (10000, 1500)):
            _, amount = services.commission_for('external-online', Decimal(price), 1)
            self.assertEqual(amount, Decimal(str(expected)))
        self.assertEqual(services.commission_for('business-owned', Decimal(9000), 1)[1], 0)

    def test_rate_follows_the_price_of_one_item(self):
        self.assertEqual(services.commission_for('consignment', Decimal(3000), 2), (10, 600))

    def test_sale_keeps_its_commission_when_rates_change(self):
        sale = self.sell(self.product(price=10000, ownership='consignment'))
        shop = ShopSettings.load()
        shop.commission_above = 50
        shop.save()
        sale.refresh_from_db()
        self.assertEqual(sale.commission_amount, 1500)

    def test_settlement_direction(self):
        consigned = self.sell(self.product('A', 10000, 'consignment'))
        online = self.sell(self.product('B', 10000, 'external-online'))
        own = self.sell(self.product('C', 10000))
        self.assertEqual([s.amount_to_settle for s in (consigned, online, own)], [8500, 1500, 0])
        with self.assertRaises(services.RuleError):
            services.settle_sale(consigned, self.admin, ' ')
        services.settle_sale(consigned, self.admin, 'ABC123')
        with self.assertRaises(services.RuleError):
            services.settle_sale(consigned, self.admin, 'AGAIN')
        self.assertTrue(AuditLog.objects.filter(action='Sale settled').exists())


@FAST
class Stock(Base, TestCase):

    def test_enquiry_holds_nothing_and_confirming_does(self):
        p = self.product(quantity=2)
        a, b = self.order({p.pk: 2}), self.order({p.pk: 1})
        p.refresh_from_db()
        self.assertEqual(p.free_stock, 2)
        services.confirm_order(a, self.admin)
        with self.assertRaises(services.RuleError):
            services.confirm_order(b, self.admin)
        services.cancel_order(a, self.admin)
        services.confirm_order(b, self.admin)
        p.refresh_from_db()
        self.assertEqual(p.free_stock, 1)

    def test_selling_the_last_one_marks_it_sold(self):
        p = self.product(quantity=1)
        self.sell(p)
        p.refresh_from_db()
        self.assertEqual((p.quantity, p.reserved_quantity, p.status), (0, 0, 'sold'))

    def test_reservation_runs_out(self):
        p = self.product()
        order = services.confirm_order(self.order({p.pk: 1}), self.admin)
        self.assertEqual(services.release_expired_orders(), 0)
        Order.objects.filter(pk=order.pk).update(reserved_until=timezone.now() - timedelta(minutes=1))
        self.assertEqual(services.release_expired_orders(), 1)
        p.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual((p.reserved_quantity, order.status), (0, 'expired'))

    def test_direct_sale_respects_held_stock(self):
        p = self.product(quantity=1)
        services.confirm_order(self.order({p.pk: 1}), self.admin)
        with self.assertRaises(services.RuleError):
            services.record_sale(p, 1, Decimal(5000), self.admin)

    def test_made_to_order_needs_no_stock(self):
        p = self.product(availability_type='made-to-order', quantity=1)
        self.sell(p, 3)
        p.refresh_from_db()
        self.assertEqual((p.quantity, p.status), (1, 'available'))

    def test_order_completes_only_once(self):
        p = self.product(quantity=5)
        order = services.confirm_order(self.order({p.pk: 1}), self.admin)
        services.complete_order(order, self.admin)
        with self.assertRaises(services.RuleError):
            services.complete_order(order, self.admin)
        self.assertEqual(Sale.objects.count(), 1)


@FAST
class UnpricedItems(Base, TestCase):

    def test_cannot_go_live_until_priced(self):
        p = self.product('Bulk', price=1, status='inactive')
        self.client.force_login(self.admin)
        data = {'name': 'Bulk', 'category': p.category_id, 'description': 'x', 'price': 1, 'quantity': 1,
                'condition': 'new', 'availability_type': 'made-to-order', 'location': 'Nairobi',
                'ownership': 'business-owned', 'status': 'available'}
        url = f'/dashboard/products/{p.pk}/'
        self.assertContains(self.client.post(url, data), 'Type the real price')
        self.assertFalse(Product.objects.public().filter(pk=p.pk).exists())
        self.client.post(url, {**data, 'price': 9000})
        self.assertTrue(Product.objects.public().filter(pk=p.pk).exists())


@FAST
class CustomerPayments(Base, TestCase):

    def confirmed(self, **kw):
        p = self.product(price=20000, **kw)
        return services.confirm_order(self.order({p.pk: 1}), self.admin)

    def take(self, order, kind, amount=None, receipt='', **kw):
        return services.record_order_payment(order, kind, amount and Decimal(amount), self.admin, receipt, **kw)

    def test_customised_items_need_40_percent_first(self):
        plain = self.confirmed(name='Plain')
        custom = self.confirmed(name='Custom', availability_type='made-to-order')
        self.assertEqual((plain.deposit_needed, custom.deposit_needed), (0, custom.total * 40 / 100))
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(f'/dashboard/orders/{custom.pk}/'), '40% deposit is KSh')
        self.assertNotContains(self.client.get(f'/dashboard/orders/{plain.pk}/'), '40% deposit')
        for url in ('/terms/', '/custom-furniture-policy/', '/cart/'):
            self.assertContains(self.client.get(url), '40%')
        shop = ShopSettings.load()
        shop.deposit_percent = 50
        shop.save()
        self.assertContains(self.client.get('/terms/'), '50%')

    def test_deposit_only_for_custom_designs_and_only_if_agreed(self):
        with self.assertRaisesMessage(services.RuleError, 'only for made-to-order'):
            self.take(self.confirmed(), 'deposit', 5000, 'AAAA1111', agreed=True)
        used = self.confirmed(name='Used', availability_type='made-to-order')
        Product.objects.filter(name='Used').update(condition='second-hand')
        with self.assertRaisesMessage(services.RuleError, 'only for made-to-order'):
            self.take(Order.objects.get(pk=used.pk), 'deposit', 5000, 'AAAA1111', agreed=True)
        custom = self.confirmed(name='Custom', availability_type='made-to-order')
        with self.assertRaisesMessage(services.RuleError, 'agreed'):
            self.take(custom, 'deposit', 5000, 'AAAA1111')
        self.take(custom, 'deposit', 5000, 'AAAA1111', agreed=True)
        self.assertEqual((custom.paid, custom.balance), (5000, 15000))
        self.take(custom, 'delivery', None, cash=True)
        custom = Order.objects.get(pk=custom.pk)
        self.assertEqual(custom.balance, 0)
        with self.assertRaises(services.RuleError):
            self.take(custom, 'delivery', 1, cash=True)
        services.complete_order(custom, self.admin)

    def test_customer_sees_how_to_pay_only_once_confirmed(self):
        ShopSettings.objects.update_or_create(pk=1, defaults={'payment_instructions': 'Till 123'})
        buyer = self.user('buyer', '254722000222')
        order = self.order({self.product().pk: 1}, user=buyer)
        self.client.force_login(buyer)
        page = self.client.get(f'/order/{order.reference}/')
        self.assertContains(page, 'One last step')
        self.assertNotContains(page, 'Till 123')
        services.confirm_order(order, self.admin)
        page = self.client.get(f'/order/{order.reference}/')
        self.assertNotContains(page, 'One last step')
        self.assertContains(page, 'Till 123')

    def test_no_money_before_confirming_or_above_the_balance(self):
        with self.assertRaises(services.RuleError):
            self.take(self.order({self.product('X').pk: 1}), 'delivery', cash=True)
        with self.assertRaises(services.RuleError):
            self.take(self.confirmed(), 'delivery', 20001, cash=True)

    def test_refused_record_leaves_nothing_behind(self):
        order = self.confirmed()
        with self.assertRaises(services.RuleError):
            self.take(order, 'delivery', receipt='bad')
        self.assertEqual(order.payments.count(), 0)

    def test_a_code_pays_once_across_the_whole_site(self):
        item = self.product('L', ownership='external-online')
        services.confirm_listing_payment(services.start_listing_payment(item, '0711000111'), 'SFK7X2Y9QP', self.admin)
        with self.assertRaisesMessage(services.RuleError, 'already used'):
            self.take(self.confirmed(), 'delivery', receipt='SFK7X2Y9QP')

    def test_paid_or_custom_orders_do_not_run_out_of_time(self):
        self.assertIsNone(self.confirmed(name='C', availability_type='made-to-order').reserved_until)
        order = self.confirmed()
        self.assertIsNotNone(order.reserved_until)
        self.take(order, 'delivery', 100, cash=True)
        order.refresh_from_db()
        self.assertIsNone(order.reserved_until)

    def test_money_we_collected_is_owed_to_the_seller(self):
        order = self.confirmed(ownership='external-online')
        self.take(order, 'delivery', cash=True)
        sale = services.complete_order(order, self.admin)[0]
        self.assertEqual((sale.money_received_by, sale.amount_to_settle), ('mjomba', 17000))

    def test_staff_record_payments_and_customers_are_never_prompted(self):
        order = self.confirmed(availability_type='made-to-order')
        url = f'/dashboard/orders/{order.pk}/'
        self.client.force_login(self.admin)
        with mock.patch.dict(mpesa.CONF, KEYS), mock.patch.object(mpesa, '_post') as sent:
            self.assertNotContains(self.client.get(url), 'prompt')
            self.client.post(url, {'action': 'prompt', 'kind': 'delivery'})
            self.assertEqual(order.payments.count(), 0)
            self.client.post(url, {'action': 'record', 'kind': 'deposit', 'amount': 5000, 'agreed': 'on',
                                   'receipt': 'SFKORDER1'})
        sent.assert_not_called()
        self.assertContains(self.client.get(url), 'Left to pay KSh 15,000')


@FAST
class Race(Base, TransactionTestCase):

    @skipUnlessDBFeature('has_select_for_update')
    def test_two_people_cannot_get_the_last_one(self):
        p = self.product(quantity=1)
        orders, results = [self.order({p.pk: 1}) for _ in range(4)], []
        gate = threading.Barrier(4)

        def go(order):
            gate.wait()
            try:
                services.confirm_order(order, self.admin)
                results.append('ok')
            except services.RuleError:
                results.append('no')
            finally:
                connection.close()
        threads = [threading.Thread(target=go, args=(o,)) for o in orders]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), ['no', 'no', 'no', 'ok'])


@FAST
class Listings(Base, TestCase):

    def pending(self, seller, name='Bed'):
        return self.product(name, ownership='external-online', seller=seller, status='pending',
                            listing_expires_at=None)

    def test_one_free_day_then_pay(self):
        seller = self.seller()
        first, second = self.pending(seller), self.pending(seller, 'Desk')
        services.approve_listing(first, self.admin)
        services.approve_listing(second, self.admin)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertAlmostEqual(first.listing_expires_at, timezone.now() + timedelta(hours=24),
                               delta=timedelta(minutes=1))
        self.assertEqual(second.status, 'awaiting-payment')
        self.assertEqual(list(Product.objects.public()), [first])

        payment = services.start_listing_payment(second, '0711 000 111')
        self.assertEqual(payment.amount, 100)
        self.assertNotIn(second, Product.objects.public())
        services.confirm_listing_payment(payment, 'SFK7X2Y9QP', self.admin)
        second.refresh_from_db()
        self.assertIn(second, Product.objects.public())
        self.assertAlmostEqual(second.listing_expires_at, timezone.now() + timedelta(days=5),
                               delta=timedelta(minutes=1))

    def test_fee_depends_on_the_price_of_the_item(self):
        seller = self.seller()
        self.client.force_login(seller.user)
        for price, fee in ((1, 60), (1500, 60), ('1500.50', 100), (1501, 100), (5000, 100), (5001, 130),
                           (10000, 130), (10001, 199), (90000, 199)):
            p = self.product(f'item {price}', price=price, ownership='external-online', seller=seller,
                             status='awaiting-payment', listing_expires_at=None)
            page = self.client.get(f'/seller/{p.pk}/pay/')
            for total in (fee, fee * 2, fee * 6):       # 5 days, 10 days, a month
                self.assertContains(page, f'KSh {total:,}<')
            self.assertEqual(services.start_listing_payment(p, '0711000111').amount, fee, price)
        for url in ('/terms/', '/seller/new/'):
            page = self.client.get(url)
            for fee in (60, 100, 130, 199, 398, '1,194'):
                self.assertContains(page, f'>{fee}</td>')

    def test_seller_chooses_how_long(self):
        seller = self.seller()
        self.client.force_login(seller.user)
        for plan, fee, days in (('short', 100, 5), ('long', 200, 10), ('month', 600, 30)):
            p = self.product(plan, ownership='external-online', seller=seller, status='awaiting-payment',
                             listing_expires_at=None)
            page = self.client.get(f'/seller/{p.pk}/pay/')
            self.assertContains(page, 'KSh 200')
            self.client.post(f'/seller/{p.pk}/pay/', {
                'phone': '0711000111', 'code': 'SFKPLAN' + plan, 'plan': plan, 'amount': 1})
            payment = p.listing_payments.get()
            self.assertEqual((payment.amount, payment.listing_days), (fee, days))
            services.confirm_listing_payment(payment, payment.claimed_receipt, self.admin)
            p.refresh_from_db()
            self.assertAlmostEqual(p.listing_expires_at, timezone.now() + timedelta(days=days),
                                   delta=timedelta(minutes=1))
        self.client.post(f'/seller/{p.pk}/pay/', {'phone': '0711000111', 'code': 'SFKPLANBAD', 'plan': 'free'})
        self.assertEqual(p.listing_payments.count(), 1)

    def test_expires_by_itself_and_renews(self):
        p = self.product(ownership='external-online', listing_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertNotIn(p, Product.objects.public())
        self.assertEqual(self.client.get(p.get_absolute_url()).status_code, 404)
        services.confirm_listing_payment(services.start_listing_payment(p, '0711000111'), 'SFK7X2Y9QP', self.admin)
        self.assertIn(p, Product.objects.public())

    def test_early_renewal_keeps_remaining_time(self):
        p = self.product(ownership='external-online', listing_expires_at=timezone.now() + timedelta(days=2))
        services.confirm_listing_payment(services.start_listing_payment(p, '0711000111'), 'SFK7X2Y9QP', self.admin)
        p.refresh_from_db()
        self.assertGreater(p.listing_expires_at, timezone.now() + timedelta(days=6, hours=23))

    def test_code_cannot_be_reused_and_verifying_twice_adds_nothing(self):
        a, b = self.product('A', ownership='external-online'), self.product('B', ownership='external-online')
        pay = services.start_listing_payment(a, '0711000111')
        services.confirm_listing_payment(pay, 'SFK7X2Y9QP', self.admin)
        a.refresh_from_db()
        until = a.listing_expires_at
        services.confirm_listing_payment(pay, 'SFK7X2Y9QP', self.admin)
        a.refresh_from_db()
        self.assertEqual(a.listing_expires_at, until)
        with self.assertRaises(services.RuleError):
            services.confirm_listing_payment(
                services.start_listing_payment(b, '0711000111'), 'sfk7x2y9qp', self.admin)

    def test_suspended_seller_disappears(self):
        p = self.product(ownership='external-online')
        services.set_seller_status(p.seller, 'suspended', self.admin)
        self.assertNotIn(p, Product.objects.public())


@FAST
class Referrals(Base, TestCase):

    def test_only_mjomba_owned_furniture_pays(self):
        friend = self.user('friend', '254733000333')
        own, online, consigned = self.product('A', 10000), self.product('B', 9000, 'external-online'), \
            self.product('C', 9000, 'consignment')
        order = services.confirm_order(
            self.order({p.pk: 1 for p in (own, online, consigned)}, referrer=friend, source='link'), self.admin)
        services.complete_order(order, self.admin)
        reward = Referral.objects.get()
        self.assertEqual((reward.sale.product, reward.amount, reward.status), (own, 1500, 'pending'))

    def test_no_self_referral_and_first_order_only(self):
        friend = self.user('friend', '254733000333')
        p = self.product(quantity=9)
        self.sell(p, referrer=friend, phone='254733000333')
        self.sell(p, referrer=friend, user=friend)
        self.assertEqual(Referral.objects.count(), 0)
        self.sell(p, referrer=friend, phone='254744000444')
        self.sell(p, referrer=friend, phone='254744000444')
        self.assertEqual(Referral.objects.count(), 1)

    def test_approval_steps(self):
        friend = self.user('friend', '254733000333')
        self.sell(self.product(), referrer=friend)
        reward = Referral.objects.get()
        with self.assertRaises(services.RuleError):
            services.move_referral(reward, 'paid', self.admin, 'X')
        services.move_referral(reward, 'approved', self.admin)
        with self.assertRaises(services.RuleError):
            services.move_referral(reward, 'paid', self.admin)
        services.move_referral(reward, 'paid', self.admin, 'SFK1')
        with self.assertRaises(services.RuleError):
            services.move_referral(reward, 'paid', self.admin, 'SFK1')


@FAST
class ShopPages(Base, TestCase):

    def test_every_public_page_opens(self):
        p = self.product(is_popular=True)
        for url in ['/', '/furniture/', self.category.get_absolute_url(), p.get_absolute_url(), '/cart/',
                    f'/compare/?ids={p.pk}', '/services/', '/about/', '/contact/', '/policies/', '/returns-policy/', '/delivery-policy/',
                    '/custom-furniture-policy/', '/second-hand-policy/', '/terms/', '/privacy/', '/accounts/signup/',
                    '/accounts/seller/', '/accounts/login/', '/accounts/reset/', '/healthz', '/robots.txt',
                    '/sitemap.xml']:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
            self.assertIn("default-src 'self'", response['Content-Security-Policy'])
        self.assertEqual(self.client.get('/nope/').status_code, 404)

    def test_visits_are_counted_on_public_pages_only(self):
        item = self.product()
        with self.settings(GA_ID='G-TEST'):
            for url in ('/', '/furniture/', item.get_absolute_url(), '/privacy/'):
                self.assertContains(self.client.get(url), 'data-id="G-TEST"')
            for url in ('/cart/', '/accounts/login/', '/accounts/reset/', '/accounts/seller/', '/nope/'):
                self.assertNotIn('G-TEST', self.client.get(url).content.decode(), url)
            self.client.force_login(self.admin)
            for url in ('/', '/dashboard/'):
                self.assertNotContains(self.client.get(url), 'G-TEST')
        self.client.logout()
        with self.settings(GA_ID=''):
            self.assertNotContains(self.client.get('/'), 'visits.js')

    def test_second_hand_items_warn_against_paying_early(self):
        new, used = self.product('New sofa'), self.product('Used sofa', availability_type='made-to-order')
        type(used).objects.filter(pk=used.pk).update(condition='second-hand')
        self.assertNotContains(self.client.get(new.get_absolute_url()), 'Inspect and receive the item')
        page = self.client.get(used.get_absolute_url())
        self.assertContains(page, 'Never pay in advance')
        self.assertNotContains(page, 'interested%20in%20Used')
        self.assertContains(self.client.get('/furniture/'), 'Never pay in advance', 1)
        self.assertNotContains(page, 'need a deposit')
        self.assertContains(self.client.get(self.product('Custom sofa', availability_type='made-to-order').get_absolute_url()), '40% deposit')

    def used(self, **kw):
        item = self.product('Used bed', **kw)
        item.condition = 'second-hand'
        item.save()
        return item

    def test_policy_pages_show_the_shop_email_only_once_it_is_set(self):
        pages = ['/policies/', '/second-hand-policy/']
        for url in pages:
            self.assertNotContains(self.client.get(url), 'mailto:')
        shop = ShopSettings.load()
        shop.email = 'shop@example.com'
        shop.save()
        for url in pages:
            self.assertContains(self.client.get(url), 'mailto:shop@example.com')

    def test_second_hand_contact_needs_the_box_ticked(self):
        url = self.used().get_absolute_url() + 'ask/'
        self.assertRedirects(self.client.get(url), url[:-4])
        self.assertTrue(self.client.get(url + '?agree=yes')['Location'].startswith('https://wa.me/'))

    def test_second_hand_checkout_needs_the_box_ticked(self):
        used, new = self.used(), self.product('New bed')

        def send(item, **extra):
            return self.client.post('/cart/', {
                'name': 'A', 'phone': '0722000333', 'location': 'Ruiru',
                'lines': json.dumps([{'id': item.pk, 'quantity': 1}]), **extra})
        self.assertContains(send(used), 'confirm the safety rules')
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(send(used, agree='yes').status_code, 302)
        self.assertEqual(send(new).status_code, 302)

    def test_report_a_seller(self):
        cache.clear()
        item = self.used(ownership='external-online')
        page = item.get_absolute_url()
        self.assertContains(self.client.get(page), page + 'report/')
        self.assertNotContains(self.client.get(self.product('Own').get_absolute_url()), 'Report seller')
        self.assertContains(self.client.post(page + 'report/', {'reason': 'deposit'}), 'required')
        self.assertContains(self.client.post(page + 'report/', {'reason': 'deposit', 'details': '<b>1000 first'}), 'Thank you')
        report = SellerReport.objects.get()
        self.assertEqual((report.product, report.seller_name), (item, item.seller.business_name))
        action = f'/dashboard/reports/{report.pk}/'
        self.assertEqual(self.client.post(action).status_code, 302)
        self.client.force_login(self.user('nosy'))
        self.assertEqual(self.client.get('/dashboard/reports/').status_code, 403)
        self.assertEqual(self.client.post(action).status_code, 403)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get('/dashboard/reports/'), '&lt;b&gt;1000 first')
        self.assertContains(self.client.get('/dashboard/'), 'Seller reports')
        self.client.post(action)
        report.refresh_from_db()
        self.assertEqual(report.status, 'reviewed')
        cache.clear()

    def test_search_filters_and_bad_input(self):
        self.product('Blue sofa', 3000)
        self.product('Oak table', 9000)

        def names(query):
            return [p.name for p in self.client.get('/furniture/?' + query).context['page']]
        self.assertEqual(names('q=blue'), ['Blue sofa'])
        self.assertEqual(names('min=4000'), ['Oak table'])
        self.assertEqual(names('max=4000'), ['Blue sofa'])
        self.assertEqual(names('sort=high'), ['Oak table', 'Blue sofa'])
        self.assertEqual(len(names('min=abc&max=NaN&page=zz&sort=x&condition=x&q=%00')), 2)

    def checkout(self, lines, **kw):
        return self.client.post('/cart/', {'lines': json.dumps(lines), 'name': 'Ann', 'phone': '0712345678',
                                           'location': 'Kahawa', **kw})

    def test_checkout_uses_real_prices_and_builds_the_message(self):
        p = self.product(price=22500, quantity=3)
        response = self.checkout([{'id': str(p.pk), 'quantity': 2, 'price': '1'}], follow=True)
        order = Order.objects.get()
        self.assertEqual((order.total, order.customer_phone), (45000, '254712345678'))
        page = self.client.get(response.url)
        self.assertContains(page, 'https://wa.me/254794605921?text=')
        message = services.order_message(order)
        for part in (order.reference, 'Sofa', 'Quantity: 2', 'KSh 22,500', 'Total: KSh 45,000', 'Kahawa'):
            self.assertIn(part, message)

    def test_checkout_refuses_nonsense(self):
        p = self.product(quantity=1)
        hidden = self.product('Hidden', status='inactive')
        for lines in ([], [{'id': p.pk, 'quantity': 2}], [{'id': p.pk, 'quantity': -1}], [{'id': hidden.pk, 'quantity': 1}],
                      [{'id': 'x', 'quantity': 1}], {'a': 1}, None):
            self.assertEqual(self.checkout(lines).status_code, 200)
        self.assertEqual(Order.objects.count(), 0)

    def test_strangers_cannot_read_an_order(self):
        order = self.order({self.product().pk: 1})
        self.assertEqual(self.client.get(f'/order/{order.reference}/').status_code, 404)

    def test_referral_link_is_remembered(self):
        friend = self.user('friend', '254733000333')
        p = self.product()
        self.client.get('/?ref=' + friend.customer_profile.referral_code)
        code = self.client.get('/cart/').context['form']['referral'].value()
        self.checkout([{'id': p.pk, 'quantity': 1}], referral=code)
        self.assertEqual((Order.objects.get().referrer, Order.objects.get().referral_source), (friend, 'link'))

    def test_descriptions_cannot_inject_code(self):
        p = self.product('<script>alert(1)</script>')
        self.assertNotContains(self.client.get(p.get_absolute_url()), '<script>alert(1)')


@FAST
class Accounts(Base, TestCase):
    details = {'first_name': 'Ann', 'username': 'ann', 'email': 'ann@example.com', 'phone_number': '0712345678',
               'password1': 'Kahawa-West-9', 'password2': 'Kahawa-West-9'}

    def test_signup(self):
        self.assertRedirects(self.client.post('/accounts/signup/', self.details), '/accounts/')
        self.assertEqual(User.objects.get(username='ann').customer_profile.phone_number, '254712345678')
        self.client.logout()
        again = self.client.post('/accounts/signup/', {**self.details, 'username': 'ann2'})
        self.assertEqual(set(again.context['form'].errors), {'email', 'phone_number'})

    def test_seller_signup_waits_for_approval(self):
        self.client.post('/accounts/seller/', {**self.details, 'business_name': 'Ann Beds', 'location': 'Ruiru'})
        seller = SellerProfile.objects.get()
        self.assertEqual(seller.status, 'pending')
        self.assertContains(self.client.get('/seller/'), 'Post your first item')
        page = self.client.get('/seller/new/').content.decode()
        self.assertTrue(0 < page.index('name="main_photo"') < page.index('name="video_file"') < page.index('name="name"'))
        services.set_seller_status(seller, 'rejected', self.admin)
        self.assertRedirects(self.client.get('/seller/new/'), '/seller/')

    def test_login_locks_after_ten_wrong_tries_even_for_admin(self):
        for _ in range(10):
            self.client.post('/accounts/login/', {'username': 'boss', 'password': 'no'})
        response = self.client.post('/accounts/login/', {'username': 'boss', 'password': 'pw'})
        self.assertContains(response, 'Too many wrong attempts')
        self.assertIn('/accounts/login/', self.client.get('/admin/login/').url)


@FAST
class SellerArea(Base, TestCase):

    def form(self, **kw):
        return {'name': 'Bed', 'category': self.category.pk, 'description': 'Good', 'price': 4000, 'quantity': 1,
                'condition': 'second-hand', 'availability_type': 'ready-stock', 'location': 'Ruiru',
                'ownership': 'external-online', 'main_photo': photo(gps=True), **kw}

    def test_listing_from_upload_to_live(self):
        seller = self.seller()
        self.client.force_login(seller.user)
        self.client.post('/seller/new/', self.form(more_photos=[photo('a.jpg'), photo('b.jpg')]))
        p = Product.objects.get()
        self.assertEqual((p.status, p.seller, p.extra_images.count()), ('pending', seller, 2))
        with Image.open(p.image.path) as saved:
            self.assertFalse(dict(saved.getexif()))
        self.assertNotIn(p, Product.objects.public())
        self.client.force_login(self.admin)
        self.client.post(f'/dashboard/products/{p.pk}/approve/')
        self.assertIn(p, Product.objects.public())
        # An edit goes back for approval, and cannot choose its own status.
        self.client.force_login(seller.user)
        self.client.post(f'/seller/{p.pk}/edit/', self.form(price=9, status='available', main_photo=''))
        p.refresh_from_db()
        self.assertEqual((p.status, p.price), ('pending', 9))
        self.assertNotIn(p, Product.objects.public())
        # Staff see what the price was, until they approve the new one.
        self.client.force_login(self.admin)
        self.assertContains(self.client.get('/dashboard/products/'), 'was KSh 4,000')
        self.client.post(f'/dashboard/products/{p.pk}/approve/')
        self.assertIn(p, Product.objects.public())
        self.assertNotContains(self.client.get('/dashboard/products/'), 'was KSh')
        # The same for a paid item that is live, whatever the size of the change.
        self.client.force_login(seller.user)
        self.client.post(f'/seller/{p.pk}/edit/', self.form(price=10, main_photo=''))
        p.refresh_from_db()
        self.assertEqual(p.status, 'pending')
        self.assertNotIn(p, Product.objects.public())

    def test_sellers_can_only_sell_second_hand(self):
        seller = self.seller()
        self.client.force_login(seller.user)
        self.assertNotContains(self.client.get('/seller/new/'), 'name="condition"')
        self.client.post('/seller/new/', self.form(condition='new', availability_type='made-to-order'))
        p = Product.objects.get()
        self.assertEqual((p.condition, p.availability_type), ('second-hand', 'ready-stock'))
        # Staff cannot mark an outside seller's item as new either.
        self.client.force_login(self.admin)
        data = self.form(condition='new', seller=seller.pk, status='available', main_photo='')
        page = self.client.post(f'/dashboard/products/{p.pk}/', data)
        self.assertIn('condition', page.context['form'].errors)
        # Taking the item over as the shop's own puts it live with no approval or fee.
        self.client.post(f'/dashboard/products/{p.pk}/', {**data, 'ownership': 'business-owned', 'seller': ''})
        self.assertIn(p, Product.objects.public())

    def test_new_seller_posts_but_nothing_shows_before_approval(self):
        seller = self.seller(status='pending')
        self.client.force_login(seller.user)
        self.client.post('/seller/new/', self.form())
        p = Product.objects.get()
        with self.assertRaises(services.RuleError):
            services.approve_listing(p, self.admin)
        self.assertNotIn(p, Product.objects.public())
        services.set_seller_status(seller, 'approved', self.admin)
        services.approve_listing(p, self.admin)
        self.assertIn(p, Product.objects.public())

    def test_video(self):
        self.client.force_login(self.seller().user)
        clip = SimpleUploadedFile('x.exe', b'\x00\x00\x00\x18ftypmp42' + b'0' * 50)
        self.client.post('/seller/new/', self.form(video_file=clip))
        p = Product.objects.get()
        self.assertTrue(p.video.name.endswith('.mp4'))
        self.assertContains(self.client.get(p.get_absolute_url()), '<video')
        self.client.post(f'/seller/{p.pk}/edit/', self.form(main_photo='', remove_video='on'))
        p.refresh_from_db()
        self.assertFalse(p.video)
        for bad in (b'<script>alert(1)</script>', b'\x00\x00\x00\x18ftypheic0000'):
            page = self.client.post('/seller/new/', self.form(video_file=SimpleUploadedFile('x.mp4', bad)))
            self.assertIn('video_file', page.context['form'].errors)

    def test_bad_uploads_are_refused(self):
        self.client.force_login(self.seller().user)
        for bad in (SimpleUploadedFile('x.jpg', b'<?php echo 1;', 'image/jpeg'),
                    SimpleUploadedFile('x.svg', b'<svg onload="alert(1)"/>', 'image/svg+xml'), ''):
            self.assertEqual(self.client.post('/seller/new/', self.form(main_photo=bad)).status_code, 200)
        self.client.post('/seller/new/', self.form(ownership='business-owned'))
        self.assertEqual(Product.objects.count(), 0)

    def test_cannot_touch_another_sellers_product(self):
        p = self.product(ownership='external-online')
        self.client.force_login(self.seller('rival').user)
        for url in (f'/seller/{p.pk}/edit/', f'/seller/{p.pk}/pay/'):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(f'/seller/{p.pk}/archive/').status_code, 404)

    def test_manual_payment(self):
        p = self.product(ownership='external-online', status='awaiting-payment', listing_expires_at=None)
        self.client.force_login(p.seller.user)
        self.client.post(f'/seller/{p.pk}/pay/', {'phone': '0711000111', 'plan': 'short', 'code': 'sfk7x2y9qp'})
        pay = ListingPayment.objects.get()
        self.assertEqual((pay.status, pay.claimed_receipt), ('pending', 'SFK7X2Y9QP'))
        self.assertNotIn(p, Product.objects.public())
        self.client.force_login(self.admin)
        self.client.post(f'/dashboard/payments/{pay.pk}/', {'action': 'verify', 'receipt': 'SFK7X2Y9QP'})
        self.assertIn(p, Product.objects.public())


KEYS = {'CONSUMER_KEY': 'k', 'CONSUMER_SECRET': 's', 'SHORTCODE': '174379', 'PASSKEY': 'p', 'CALLBACK_TOKEN': 'secret'}


@FAST
class Mpesa(Base, TestCase):

    def setUp(self):
        super().setUp()
        keys = mock.patch.dict(mpesa.CONF, KEYS)
        keys.start()
        self.addCleanup(keys.stop)
        self.item = self.product(ownership='external-online', status='awaiting-payment', listing_expires_at=None)
        self.client.force_login(self.item.seller.user)
        with mock.patch.object(mpesa, '_post', return_value={'ResponseCode': '0', 'CheckoutRequestID': 'ws_1'}):
            self.client.post(f'/seller/{self.item.pk}/pay/', {'phone': '0711000111', 'plan': 'short'})
        self.client.logout()

    def call(self, token='secret', code=0, amount=100, answer='0'):
        body = {'Body': {'stkCallback': {'CheckoutRequestID': 'ws_1', 'ResultCode': code, 'ResultDesc': 'x',
                'CallbackMetadata': {'Item': [{'Name': 'Amount', 'Value': amount},
                                              {'Name': 'MpesaReceiptNumber', 'Value': 'SFK7X2Y9QP'}]}}}}
        with self.safaricom(answer):
            response = self.client.post(f'/mpesa/callback/{token}/', json.dumps(body), 'application/json')
        return response.status_code, ListingPayment.objects.get().status

    def safaricom(self, answer):
        if answer is None:
            return mock.patch.object(mpesa, '_post', side_effect=mpesa.MpesaError('busy'))
        return mock.patch.object(mpesa, '_post', return_value={'ResultCode': answer})

    def poll(self, answer):
        cache.clear()
        self.client.force_login(self.item.seller.user)
        with self.safaricom(answer):
            return self.client.get(f'/seller/{self.item.pk}/pay/status/').json()['status']

    def test_paid(self):
        self.assertEqual(self.call(), (200, 'paid'))
        self.assertIn(self.item, Product.objects.public())
        self.assertEqual(self.call(), (200, 'paid'))

    def test_page_detects_payment_without_the_callback(self):
        self.assertEqual([self.poll(None), self.poll('4999')], ['pending', 'pending'])
        self.assertNotIn(self.item, Product.objects.public())
        self.assertEqual(self.poll('0'), 'paid')
        self.assertContains(self.client.get(f'/seller/{self.item.pk}/pay/'), 'Payment received')
        self.item.refresh_from_db()
        until = self.item.listing_expires_at
        self.call()                         # the late callback only adds the receipt
        self.item.refresh_from_db()
        self.assertEqual((self.item.listing_expires_at, ListingPayment.objects.get().mpesa_receipt_number),
                         (until, 'SFK7X2Y9QP'))

    def test_seller_sees_why_it_failed_and_can_retry(self):
        self.assertEqual(self.poll('1032'), 'failed')
        self.assertContains(self.client.get(f'/seller/{self.item.pk}/pay/'), 'cancelled on the phone')
        services.start_listing_payment(self.item, '0711000111')

    def test_only_the_owner_can_ask(self):
        self.client.force_login(self.seller('rival').user)
        self.assertEqual(self.client.get(f'/seller/{self.item.pk}/pay/status/').status_code, 404)

    def test_forged_underpaid_or_unconfirmed_never_activates(self):
        self.assertEqual(self.call(token='guess'), (404, 'pending'))
        self.assertEqual(self.call(amount=1), (200, 'pending'))
        self.assertEqual(self.call(answer=None), (200, 'pending'))
        self.assertNotIn(self.item, Product.objects.public())
        self.assertEqual(self.call(answer='1032'), (200, 'failed'))

    def test_till_and_send_money_still_work_with_prompts_on(self):
        self.poll('1032')
        self.assertContains(self.client.get(f'/seller/{self.item.pk}/pay/'), 'Paid by Till or Send Money')
        self.client.post(f'/seller/{self.item.pk}/pay/', {'phone': '0711000111', 'plan': 'short', 'code': 'SFKMANUAL1'})
        payment = self.item.listing_payments.first()
        self.assertEqual((payment.status, payment.claimed_receipt, payment.checkout_request_id),
                         ('pending', 'SFKMANUAL1', None))

    def test_wrong_store_number_is_not_shown_as_waiting(self):
        cache.clear()
        self.client.force_login(self.item.seller.user)
        with mock.patch.object(mpesa, '_post', return_value={
                'ResultCode': '4999', 'ResultDesc': 'Merchant does not exist'}):
            reply = self.client.get(f'/seller/{self.item.pk}/pay/status/').json()
        self.assertEqual(reply['status'], 'failed')
        self.assertContains(self.client.get(f'/seller/{self.item.pk}/pay/'), 'prompts are not working right now')
        self.assertNotIn(self.item, Product.objects.public())

    def test_prompt_asks_for_the_chosen_price(self):
        self.poll('1032')
        with mock.patch.object(mpesa, '_post', return_value={'ResponseCode': '0', 'CheckoutRequestID': 'ws_2'}) as sent:
            self.client.post(f'/seller/{self.item.pk}/pay/', {'phone': '0711000111', 'plan': 'long'})
        self.assertEqual(sent.call_args[0][1]['Amount'], 200)
        self.assertEqual(self.poll('0'), 'paid')
        self.item.refresh_from_db()
        self.assertGreater(self.item.listing_expires_at, timezone.now() + timedelta(days=9, hours=23))

    def test_rubbish_is_ignored(self):
        for body in ('x', '[]', '{"Body": 1}'):
            self.assertEqual(self.client.post('/mpesa/callback/secret/', body, 'application/json').status_code, 200)


@FAST
class Dashboard(Base, TestCase):
    pages = ['', 'products/', 'products/?status=expired', 'products/new/', 'categories/', 'sellers/', 'orders/',
             'sales/', 'sales/new/', 'payments/', 'referrals/', 'settings/', 'history/']

    def test_pages_open_with_data_for_admin_only(self):
        friend = self.user('friend', '254733000333')
        self.sell(self.product('A', quantity=2), referrer=friend)
        self.sell(self.product('B', 9000, 'consignment'))
        p = self.product('C', ownership='external-online')
        services.start_listing_payment(p, '0711000111')
        order = self.order({p.pk: 1})
        urls = ['/dashboard/' + x for x in self.pages] + [f'/dashboard/orders/{order.pk}/', f'/dashboard/products/{p.pk}/']
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 302, url)
        self.client.force_login(friend)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403, url)
        self.client.force_login(self.admin)
        for url in urls + ['/accounts/', '/admin/', '/admin/store/sale/']:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        money = self.client.get('/dashboard/').context['money']
        self.assertEqual((money['own'], money['commission'], money['owe_sellers']), (5000, 1350, 7650))
        self.client.force_login(p.seller.user)
        self.assertEqual(self.client.get('/seller/').status_code, 200)

    def test_shop_staff_cannot_see_or_move_money(self):
        call_command('setup_shop', verbosity=0)
        user = self.user('worker')
        user.is_staff = True
        user.save()
        user.groups.add(Group.objects.get(name='Shop staff'))
        sale = self.sell(self.product(ownership='consignment'))
        self.client.force_login(user)
        self.assertEqual(self.client.get('/dashboard/products/').status_code, 200)
        self.assertNotIn('money', self.client.get('/dashboard/').context)
        for url in ('/dashboard/sales/', '/dashboard/settings/', '/dashboard/referrals/'):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(f'/dashboard/sales/{sale.pk}/settle/', {'reference': 'x'}).status_code, 403)

    def test_whole_order_through_the_dashboard(self):
        p = self.product()
        order = self.order({p.pk: 1})
        self.client.force_login(self.admin)
        for action in ('confirm', 'complete'):
            self.client.post(f'/dashboard/orders/{order.pk}/', {'action': action})
        order.refresh_from_db()
        self.assertEqual(order.status, 'completed')
        self.assertEqual(Sale.objects.get().total_amount, 5000)

    def test_admin_adds_product_and_fee_limits_hold(self):
        self.client.force_login(self.admin)
        self.client.post('/dashboard/products/new/', {
            'name': 'Chair', 'category': self.category.pk, 'description': 'd', 'price': 2500, 'quantity': 4,
            'condition': 'new', 'availability_type': 'ready-stock', 'location': 'Nairobi',
            'ownership': 'business-owned', 'status': 'available', 'main_photo': photo()})
        self.assertEqual(Product.objects.public().get().name, 'Chair')
        form = self.client.get('/dashboard/settings/').context['form']
        data = {k: form[k].value() for k in form.fields}
        self.assertEqual(self.client.post('/dashboard/settings/', {**data, 'listing_fee': 5000}).status_code, 200)
        self.client.post('/dashboard/settings/', {**data, 'listing_fee': 150})
        self.assertEqual(ShopSettings.load().listing_fee, 150)

    def test_backup_command(self):
        self.product()
        folder = tempfile.mkdtemp()
        try:
            call_command('backup_data', folder, stdout=io.StringIO())
        finally:
            shutil.rmtree(folder)


@FAST
class TeamPage(Base, TestCase):
    def test_owner_gives_and_takes_access(self):
        call_command('setup_shop', verbosity=0)
        worker = self.user('worker', phone='254700111222')
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get('/dashboard/team/'), 'worker')
        self.assertContains(self.client.get('/dashboard/team/?q=0111222'), 'worker')
        self.client.post('/dashboard/team/', {'user': worker.pk, 'role': 'Shop managers'})
        worker.refresh_from_db()
        self.assertTrue(worker.is_staff and not worker.is_superuser)
        self.assertEqual(list(worker.groups.values_list('name', flat=True)), ['Shop managers'])
        self.client.post('/dashboard/team/', {'user': worker.pk, 'role': 'Finance'})
        self.assertEqual(list(worker.groups.values_list('name', flat=True)), ['Finance'])
        self.client.post('/dashboard/team/', {'user': worker.pk, 'role': 'none'})
        worker.refresh_from_db()
        self.assertFalse(worker.is_staff or worker.groups.exists())
        self.assertEqual(AuditLog.objects.filter(action='Team access changed').count(), 3)

    def test_only_full_admins_and_never_last_one(self):
        call_command('setup_shop', verbosity=0)
        manager = self.user('manager')
        manager.is_staff = True
        manager.save()
        manager.groups.add(Group.objects.get(name='Shop managers'))
        self.client.force_login(manager)
        self.assertEqual(self.client.get('/dashboard/team/').status_code, 403)
        self.assertEqual(self.client.post('/dashboard/team/', {'user': manager.pk, 'role': 'full'}).status_code, 403)
        self.assertNotContains(self.client.get('/dashboard/'), '/dashboard/team/')
        self.client.logout()
        self.assertEqual(self.client.get('/dashboard/team/').status_code, 302)
        with self.assertRaises(services.RuleError):
            services.set_team_role(self.admin, 'none', self.admin)
        second = self.user('second')
        services.set_team_role(second, 'full', self.admin)
        services.set_team_role(self.admin, 'none', second)
        self.admin.refresh_from_db()
        self.assertFalse(self.admin.is_superuser)
        with self.assertRaises(services.RuleError):
            services.set_team_role(second, 'none', self.admin)   # no longer a full admin


@FAST
class ShopOwner(Base, TestCase):
    def setUp(self):
        super().setUp()
        call_command('setup_shop', verbosity=0)
        shop = ShopSettings.load()
        shop.owner = self.admin
        shop.save()
        self.other = self.user('other')
        services.set_team_role(self.other, 'full', self.admin)

    def test_other_full_admin_cannot_touch_owner(self):
        with self.assertRaises(services.RuleError):
            services.set_team_role(self.admin, 'none', self.other)
        helper = self.user('helper')
        with self.assertRaises(services.RuleError):
            services.set_team_role(helper, 'full', self.other)
        services.set_team_role(helper, 'Shop staff', self.other)   # smaller roles are fine
        self.client.force_login(self.other)
        page = self.client.get('/dashboard/team/')
        self.assertContains(page, 'Owner')
        self.assertNotContains(page, 'value="full"')
        self.client.post('/dashboard/team/', {'user': self.admin.pk, 'role': 'none'})
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_superuser and self.admin.is_active)
        # The raw /admin/ screen is locked too: no edits, no password change, no delete.
        url = f'/admin/auth/user/{self.admin.pk}/'
        self.client.post(url + 'change/', {'username': 'hijack', 'is_superuser': '', 'is_active': ''})
        self.client.post(url + 'password/', {'password1': 'Newpass!2345', 'password2': 'Newpass!2345'})
        self.client.post(url + 'delete/', {'post': 'yes'})
        self.client.post('/admin/auth/user/', {'action': 'delete_selected', '_selected_action': [self.admin.pk],
                                               'post': 'yes'})
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.username, 'boss')
        self.assertTrue(self.admin.is_superuser and self.admin.is_active and self.admin.check_password('pw'))

    def test_owner_can_remove_full_admin(self):
        services.set_team_role(self.other, 'none', self.admin)
        self.other.refresh_from_db()
        self.assertFalse(self.other.is_superuser or self.other.is_staff)


class SubCategories(Base, TestCase):
    def setUp(self):
        super().setUp()
        self.beds = Category.objects.create(name='Beds')
        self.panel = Category.objects.create(name='Panel beds', parent=self.beds)
        self.tufted = Category.objects.create(name='Tufted beds', parent=self.beds)

    def test_main_page_shows_items_from_every_type_inside_it(self):
        self.product('Panel one', category=self.panel)
        self.product('Tufted one', category=self.tufted)
        page = self.client.get(self.beds.get_absolute_url()).content.decode()
        self.assertIn('Panel one', page)
        self.assertIn('Tufted one', page)
        self.assertIn('Panel beds', page)        # the type chips

    def test_type_page_shows_only_its_own_items(self):
        self.product('Panel one', category=self.panel)
        self.product('Tufted one', category=self.tufted)
        page = self.client.get(self.panel.get_absolute_url()).content.decode()
        self.assertIn('Panel one', page)
        self.assertNotIn('Tufted one', page)

    def test_menu_lists_main_categories_only(self):
        self.product('Panel one', category=self.panel)
        page = self.client.get('/').content.decode()
        self.assertIn('>Beds<', page)
        self.assertNotIn('>Panel beds<', page)

    def test_breadcrumb_names_the_main_category(self):
        item = self.product('Panel one', category=self.panel)
        page = self.client.get(item.get_absolute_url()).content.decode()
        self.assertIn(self.beds.get_absolute_url(), page)

    def test_a_type_cannot_hold_types_of_its_own(self):
        from .forms import CategoryForm
        form = CategoryForm(instance=self.panel)
        self.assertNotIn(self.panel, form.fields['parent'].queryset)
        self.assertNotIn(self.tufted, form.fields['parent'].queryset)
        form = CategoryForm({'name': 'Beds', 'parent': Category.objects.create(name='Tables').pk,
                             'position': 0}, instance=self.beds)
        self.assertFalse(form.is_valid())


@override_settings(SITE_URL='https://shop.example')
@FAST
class Google(Base, TestCase):
    """What search engines are told."""

    def data(self, url):
        page = self.client.get(url).content.decode()
        return json.loads(page.split('application/ld+json">')[1].split('</script>')[0])

    def test_empty_categories_are_hidden_until_they_have_items(self):
        beds = Category.objects.create(name='Beds')
        panel = Category.objects.create(name='Panel beds', parent=beds)
        Category.objects.create(name='Halves', parent=beds)
        self.product('Hidden', status='inactive')
        self.product('Panel one', category=panel)
        home, sitemap = self.client.get('/').content.decode(), self.client.get('/sitemap.xml').content.decode()
        self.assertIn('>Beds<', home)
        self.assertNotIn('>Sofas<', home)
        self.assertIn('https://shop.example/category/panel-beds/', sitemap)
        self.assertNotIn('/category/sofas/', sitemap)
        self.assertNotContains(self.client.get('/category/beds/'), '>Halves<')
        self.assertNotContains(self.client.get('/category/beds/'), 'noindex')
        self.assertContains(self.client.get('/category/sofas/'), 'noindex')

    def test_second_hand_button_needs_a_second_hand_item(self):
        item = self.product()
        self.assertNotContains(self.client.get('/'), 'Second-hand only')
        Product.objects.filter(pk=item.pk).update(condition='second-hand')
        self.assertContains(self.client.get('/'), 'Second-hand only')

    def test_pages_name_the_main_address(self):
        url = self.product().get_absolute_url()
        for path, main in [(url + '?ref=ABCDEFGH', url), ('/furniture/?sort=low', '/furniture/'), ('/', '/')]:
            self.assertContains(self.client.get(path), f'<link rel="canonical" href="https://shop.example{main}">')
        self.assertContains(self.client.get('/robots.txt'), 'Sitemap: https://shop.example/sitemap.xml')

    def test_product_facts_are_right_and_safe(self):
        item = self.product('Bed </script><b>', price=4500)
        data = self.data(item.get_absolute_url())
        self.assertEqual((data['name'], data['offers']['price'], data['offers']['priceCurrency']),
                         ('Bed </script><b>', '4500.00', 'KES'))
        self.assertTrue(data['image'][0].startswith('https://shop.example/'))
        self.assertTrue(data['offers']['availability'].endswith('/InStock'))
        self.assertTrue(data['offers']['itemCondition'].endswith('/NewCondition'))
        Product.objects.filter(pk=item.pk).update(status='sold', condition='second-hand')
        offer = self.data(item.get_absolute_url())['offers']
        self.assertTrue(offer['availability'].endswith('/SoldOut'))
        self.assertTrue(offer['itemCondition'].endswith('/UsedCondition'))

    def test_home_describes_the_shop(self):
        self.assertEqual(self.data('/')['@type'], 'FurnitureStore')


@FAST
class FrontWindow(Base, TestCase):

    def shown(self, day):
        moment = timezone.make_aware(datetime(2027, 1, 1, 12)) + timedelta(days=day)
        with mock.patch('django.utils.timezone.now', return_value=moment):
            return [p.name for p in self.client.get('/').context['hero']]

    def test_one_kind_a_day_and_everything_gets_a_turn(self):
        self.assertEqual(self.shown(0), [])
        beds = Category.objects.create(name='Beds')
        panel = Category.objects.create(name='Panel beds', parent=beds)
        for number in range(8):
            self.product(f'Sofa {number}')
        self.product('Bed A', category=beds)
        self.product('Bed B', category=panel)
        self.product('Sofa hidden', status='inactive')
        days = [self.shown(day) for day in range(4)]
        self.assertEqual(sorted(len(d) for d in days), [2, 2, 6, 6])
        self.assertTrue(all(len({name[:3] for name in d}) == 1 for d in days))
        self.assertNotEqual(days[0][0][:3], days[1][0][:3])
        self.assertEqual({name for d in days for name in d}, {'Bed A', 'Bed B', *(f'Sofa {n}' for n in range(8))})
        self.assertContains(self.client.get('/'), 'class="on"', 1)
