from datetime import timedelta
from decimal import Decimal
from unittest import mock

import requests
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from store.models import Product, ShopSettings
from store.services import RuleError, set_team_role
from store.tests import FAST, Base

from . import channels, services, sheets, views
from .models import CHANNELS, Connection, ContentEvent, ContentItem, MarketingSettings, SheetImport

ROOT = '/dashboard/marketing/'


class Marketing(Base):
    def setUp(self):
        super().setUp()
        call_command('setup_shop', verbosity=0)
        self.sofa = self.product(price=14500, dimensions='5 x 6 ft')
        Product.objects.filter(pk=self.sofa.pk).update(description='A strong sofa with soft seats.')
        self.sofa.refresh_from_db()
        self.worker = self.user('worker')
        set_team_role(self.worker, 'Marketing', self.admin)
        self.worker.refresh_from_db()

    def post(self, channel='facebook', product='sofa', **kw):
        kw.setdefault('caption', 'Strong sofa. KSh 14,500.')
        return ContentItem.objects.create(
            product=self.sofa if product == 'sofa' else product, channel=channel, created_by=self.worker, **kw)

    def approved(self, **kw):
        item = services.submit(self.post(**kw), self.worker)
        return services.approve(item, self.admin, item.fingerprint())


@FAST
class Access(Marketing, TestCase):
    PAGES = ['', 'products/', 'products/sheet.csv', 'posts/', 'posts/new/', 'calendar/', 'settings/']

    def test_only_the_marketing_team_gets_in(self):
        item, buyer = self.post(), self.user('buyer')
        pages = self.PAGES + [f'posts/{item.pk}/', f'posts/{item.pk}/edit/']
        for page in pages:
            self.assertEqual(self.client.get(ROOT + page).status_code, 302, page)
        finance = self.user('finance')
        set_team_role(finance, 'Finance', self.admin)
        for person in (buyer, self.seller().user, finance):
            self.client.force_login(person)
            for page in pages:
                self.assertEqual(self.client.get(ROOT + page).status_code, 403, page)
            self.assertEqual(self.client.post(f'{ROOT}posts/{item.pk}/approve/').status_code, 403)
        self.client.force_login(self.admin)
        for page in pages:
            self.assertEqual(self.client.get(ROOT + page).status_code, 200, page)
        self.client.force_login(self.worker)
        self.assertContains(self.client.get('/dashboard/'), ROOT)
        self.assertEqual(self.client.get(ROOT + 'settings/').status_code, 403)
        self.assertEqual(self.client.post(ROOT + 'products/import/').status_code, 403)
        self.assertNotContains(self.client.get('/'), ROOT)

    def test_only_the_named_owner_approves(self):
        second = self.user('second')
        set_team_role(second, 'full', self.admin)
        shop = ShopSettings.load()
        shop.owner = self.admin
        shop.save()
        item = services.submit(self.post(), self.worker)
        for person in (self.worker, second):
            person.refresh_from_db()
            self.client.force_login(person)
            self.client.post(f'{ROOT}posts/{item.pk}/approve/', {'print': item.fingerprint()})
            item.refresh_from_db()
            self.assertEqual(item.status, 'awaiting')
        self.client.force_login(self.admin)
        self.client.post(f'{ROOT}posts/{item.pk}/approve/', {'print': item.fingerprint()})
        item.refresh_from_db()
        self.assertEqual((item.status, item.approved_by), ('approved', self.admin))


@FAST
class Posts(Marketing, TestCase):

    def test_from_product_to_posted(self):
        self.client.force_login(self.worker)
        self.client.post(ROOT + 'posts/new/', {
            'products': [self.sofa.pk], 'channels': list(CHANNELS), 'angle': 'features'})
        self.assertEqual(ContentItem.objects.count(), len(CHANNELS))
        for item in ContentItem.objects.all():
            self.assertIn('14,500', item.caption)
            self.assertEqual(services.problems(item), [], item.caption)
        item = ContentItem.objects.get(channel='facebook')
        self.assertIn(self.sofa.get_absolute_url(), item.caption)
        when = timezone.localtime() + timedelta(days=2)
        self.client.post(f'{ROOT}posts/{item.pk}/edit/', {
            'caption': item.caption, 'publish_at': f'{when:%Y-%m-%dT%H:%M}', 'submit': '1'})
        item.refresh_from_db()
        self.assertEqual(item.status, 'awaiting')
        self.client.post(f'{ROOT}posts/{item.pk}/posted/')                      # not without approval
        item.refresh_from_db()
        self.assertEqual(item.status, 'awaiting')
        services.approve(item, self.admin, item.fingerprint())
        self.assertContains(self.client.get(f'{ROOT}posts/{item.pk}/'), 'Copy the text')
        self.assertContains(self.client.get(f'{ROOT}calendar/?month={when:%Y-%m}'), f'posts/{item.pk}/')
        self.client.post(f'{ROOT}posts/{item.pk}/posted/', {'link': 'https://facebook.com/x'})
        item.refresh_from_db()
        self.assertEqual((item.status, item.published_link), ('published', 'https://facebook.com/x'))
        self.client.post(f'{ROOT}posts/{item.pk}/edit/', {'caption': 'changed'})
        self.client.post(f'{ROOT}posts/{item.pk}/delete/')
        item.refresh_from_db()
        self.assertNotEqual(item.caption, 'changed')
        self.assertEqual(list(item.events.values_list('action', flat=True)),
                         ['Posted by hand', 'Approved', 'Awaiting approval', 'Edited', 'Created'])

    def test_every_starter_text_is_true(self):
        for angle, _ in services.drafts.ANGLES:
            for item in services.create_drafts([self.sofa], list(CHANNELS), angle, self.worker):
                self.assertEqual(services.problems(item), [], item.caption)
                self.assertNotIn('None', item.caption)

    def test_wrong_facts_are_stopped(self):
        for text in ('Sofa KSh 12,000', 'Sofa at 14k', 'Only 13,000/=', 'KES 1,450', 'Ksh.14,000', '14,000 bob', 'Now 12,500!', 'Price: 12000',
                     'was 20,000 now KSh 14,500', 'KSh 14.5', 'KSh 9k',
                     'Free delivery on Thika Road', 'Delivery is free', 'Pay on delivery', '50% deposit',
                     'Size [ask]', '', ' '):
            self.assertTrue(services.problems(self.post(caption=text)), text)
        for text in ('Sofa KSh 14,500', 'KES 14500 only', '14,500/=', '14.5k bob', 'A 5 x 6 sofa, 3 seats', 'Call 0794605921',
                     'Sofa at 14.5k', 'Fits a 4K TV', 'For 2 people', 'Made in 2026', 'Call for 0794605921', 'Price: 14500.'):
            self.assertEqual(services.problems(self.post(caption=text)), [], text)
        item = services.submit(self.post(caption='Sofa KSh 9'), self.worker)
        self.assertEqual(item.status, 'needs-info')
        with self.assertRaises(RuleError):
            services.approve(item, self.admin, item.fingerprint())
        self.assertTrue(services.warnings(self.post(caption='With a 2 year warranty')))

    def test_confirmed_rules_may_be_used(self):
        MarketingSettings(delivery_rules='Free delivery along Thika Road.', delivery_confirmed=True).save()
        item = services.create_drafts([self.sofa], ['facebook'], 'delivery', self.worker)[0]
        self.assertIn('Free delivery along Thika Road.', item.caption)
        self.assertEqual(services.problems(item), [])
        item = services.submit(item, self.worker)
        services.approve(item, self.admin, item.fingerprint())
        self.client.force_login(self.admin)
        rules = {'business_name': 'Mjomba', 'tone': 'Kind', 'posts_per_week': 3}
        self.client.post(ROOT + 'settings/', {**rules, 'delivery_confirmed': 'on'})       # confirmed but empty
        self.assertEqual(MarketingSettings.load().delivery_rules, 'Free delivery along Thika Road.')
        self.client.post(ROOT + 'settings/', {**rules, 'delivery_rules': 'Free in Ruiru.', 'delivery_confirmed': 'on'})
        services.drop_stale_approvals()
        item.refresh_from_db()
        self.assertEqual(item.status, 'awaiting')

    def test_free_delivery_is_for_new_items_only(self):
        MarketingSettings(delivery_rules='Free delivery along Thika Road for new items.', delivery_confirmed=True).save()
        Product.objects.filter(pk=self.sofa.pk).update(condition='second-hand')
        self.sofa.refresh_from_db()
        self.assertTrue(services.problems(self.post(caption='Free delivery in Ruiru')))
        item = services.create_drafts([self.sofa], ['facebook'], 'delivery', self.worker)[0]
        self.assertNotIn('Free', item.caption)
        self.assertEqual(services.problems(item), [])
        Product.objects.filter(pk=self.sofa.pk).update(condition='new')
        self.sofa.refresh_from_db()
        elsewhere = self.post(caption='Free delivery in Kisumu')
        self.assertEqual(services.problems(elsewhere), [])
        self.assertTrue(services.warnings(elsewhere))            # the owner is shown the real rule

    def test_the_owners_own_rule_needs_no_second_look(self):
        rule = 'Customised items need a 40% deposit.'
        MarketingSettings(payment_rules=rule, payment_confirmed=True).save()
        self.assertEqual(services.warnings(self.post(caption=rule)), [])
        self.assertTrue(services.warnings(self.post(caption=rule + ' 10% off')))

    def test_changes_cancel_the_approval(self):
        changes = [{'price': 15000}, {'quantity': 0}, {'status': 'sold'}, {'image': 'products/y.jpg'}]
        for n, change in enumerate(changes):
            item = self.approved(caption=f'Strong sofa number {"x" * n}')
            self.assertTrue(services.ready(item))
            before = {k: getattr(self.sofa, k) for k in change}
            Product.objects.filter(pk=self.sofa.pk).update(**change)
            with self.assertRaises(RuleError):
                services.mark_posted(item, self.worker)
            services.drop_stale_approvals()
            item.refresh_from_db()
            self.assertIn(item.status, ('awaiting', 'needs-info'), change)
            self.assertEqual(item.approved_by, None)
            Product.objects.filter(pk=self.sofa.pk).update(**before)
        item = self.approved(caption='Edited later')
        self.client.force_login(self.worker)
        self.client.post(f'{ROOT}posts/{item.pk}/edit/', {'caption': 'Something else'})
        item.refresh_from_db()
        self.assertEqual((item.status, item.approved_print), ('draft', ''))

    def test_owner_approves_only_what_was_on_the_screen(self):
        item = services.submit(self.post(), self.worker)
        seen = item.fingerprint()
        ContentItem.objects.filter(pk=item.pk).update(caption='Swapped. KSh 14,500')
        with self.assertRaises(RuleError):
            services.approve(item, self.admin, seen)

    def test_same_post_twice_is_stopped(self):
        first, second = self.post(), self.post()
        services.approve(services.submit(first, self.worker), self.admin, first.fingerprint())
        self.assertEqual(services.submit(second, self.worker).status, 'needs-info')
        services.drop_stale_approvals()
        first.refresh_from_db()
        self.assertEqual(first.status, 'approved')

    def test_outside_sellers_items_are_never_advertised(self):
        theirs = self.product('Their bed', ownership='external-online')
        self.client.force_login(self.worker)
        self.client.post(ROOT + 'posts/new/', {'products': [theirs.pk], 'channels': ['facebook'], 'angle': 'price'})
        self.assertFalse(ContentItem.objects.exists())
        self.assertTrue(services.problems(self.post(product=theirs, caption='Bed')))
        self.assertNotIn('Their bed', sheets.export())

    def test_reject_and_delete(self):
        item = services.submit(self.post(), self.worker)
        with self.assertRaises(RuleError):
            services.reject(item, self.worker, 'no')
        services.reject(item, self.admin, 'Use a better photo')
        self.client.force_login(self.worker)
        self.assertContains(self.client.get(f'{ROOT}posts/{item.pk}/'), 'Use a better photo')
        self.client.post(f'{ROOT}posts/{item.pk}/delete/')
        self.assertFalse(ContentItem.objects.exists() or ContentEvent.objects.exists())
        kept = self.approved()
        self.client.post(f'{ROOT}posts/{kept.pk}/delete/')
        self.assertTrue(ContentItem.objects.filter(pk=kept.pk).exists())

    def test_text_is_never_run_as_code(self):
        item = self.post(caption='<script>alert(1)</script>')
        self.client.force_login(self.worker)
        for page in (f'posts/{item.pk}/', f'posts/{item.pk}/edit/', 'posts/', ''):
            self.assertNotContains(self.client.get(ROOT + page), '<script>alert')
        for month in ('x', '0001-01', '2026-13', '9999-12', '2026-12'):
            self.assertEqual(self.client.get(f'{ROOT}calendar/?month={month}').status_code, 200)


@FAST
class Sheets(Marketing, TestCase):

    def upload(self, text, name='s.csv'):
        self.client.force_login(self.admin)
        self.client.post(ROOT + 'products/import/', {'sheet': SimpleUploadedFile(name, text.encode())})
        return SheetImport.objects.first()

    def test_what_goes_out_comes_back_unchanged(self):
        self.product('=HYPERLINK("x")', sku='-1', material='Wood, "hard"', colour='Red\nBlue')
        out = sheets.export()
        self.assertIn("'=HYPERLINK", out)
        sheet = self.upload(out)
        self.assertEqual((sheet.changes, sheet.problems), ([], []))

    def test_nothing_changes_until_ticked(self):
        sheet = self.upload(f'ID,Code,Price,Size,Material\n{self.sofa.pk},S-1,"KSh 9,000",6 x 6 ft,Mahogany\n')
        self.sofa.refresh_from_db()
        self.assertEqual((self.sofa.price, self.sofa.sku), (14500, None))
        page = self.client.get(f'{ROOT}products/import/{sheet.pk}/')
        ticked = {r['field'] for r in page.context['rows'] if r['ticked']}
        self.assertEqual(ticked, {'sku', 'material'})            # never a price, never a replacement
        keep = [n for n, c in enumerate(sheet.changes) if c['field'] in ('sku', 'price')]
        self.client.post(f'{ROOT}products/import/{sheet.pk}/', {'keep': keep})
        self.sofa.refresh_from_db()
        self.assertEqual((self.sofa.price, self.sofa.sku, self.sofa.dimensions, self.sofa.material),
                         (Decimal(9000), 'S-1', '5 x 6 ft', ''))
        with self.assertRaises(RuleError):
            sheets.apply(sheet, {0}, self.admin)

    def test_staff_cannot_change_prices_from_a_sheet(self):
        sheet = self.upload(f'ID,Price\n{self.sofa.pk},9000\n')
        manager = self.user('manager')
        set_team_role(manager, 'Shop staff', self.admin)
        manager.groups.add(Group.objects.get(name='Marketing'))
        self.client.force_login(manager)
        self.client.post(f'{ROOT}products/import/{sheet.pk}/', {'keep': ['0']})
        self.sofa.refresh_from_db()
        self.assertEqual(self.sofa.price, 14500)

    def test_newer_shop_changes_win(self):
        sheet = self.upload(f'ID,Price\n{self.sofa.pk},9000\n')
        Product.objects.filter(pk=self.sofa.pk).update(price=15000)
        self.assertEqual(sheets.apply(sheet, {0}, self.admin), (0, 1))
        self.sofa.refresh_from_db()
        self.assertEqual(self.sofa.price, 15000)

    def test_bad_rows_are_left_out_and_explained(self):
        theirs, desk = self.product('Theirs', ownership='external-online'), self.product('Desk', sku='D1')
        sheet = self.upload(
            f'ID,Code,Price\n999999,,5\n{theirs.pk},,5\n{self.sofa.pk},d1,free\n{self.sofa.pk},,8\n{desk.pk},,NaN\n,,\n')
        self.assertEqual(sheet.changes, [])
        self.assertEqual(len(sheet.problems), 6)
        before = SheetImport.objects.count()
        for text in ('', 'ID,Price\n', 'Name,Price\nx,5\n'):
            self.upload(text)
        self.client.post(ROOT + 'products/import/', {'sheet': SimpleUploadedFile('a.xlsx', b'PK\x03\x04\xff\xfe')})
        self.assertEqual(SheetImport.objects.count(), before)


KEYS = {'PAGE_ID': '11', 'PAGE_TOKEN': 'SECRETKEY', 'APP_SECRET': 'shh', 'INSTAGRAM_ID': ''}


class Meta:
    """Stands in for Meta. Remembers every call."""

    def __init__(self, **answers):
        self.calls, self.answers = [], answers

    def __call__(self, method, url, timeout, params=None, data=None):
        sent, path = params or data, url.split('/', 4)[4]
        self.calls.append((method, path, sent))
        assert sent['access_token'] == 'SECRETKEY' and len(sent['appsecret_proof']) == 64
        last = path.split('/')[-1]
        answer = self.answers.get(last) or self.answers.get(sent.get('fields')) or {
            'photos': {'id': '5', 'post_id': '11_5'}, 'feed': {'id': '11_6'}, 'media': {'id': '70'},
            'media_publish': {'id': '71'}, 'name': {'name': 'Mjomba Furniture'}, 'username': {'username': 'mjomba'},
            'instagram_business_account': {'instagram_business_account': {'id': '22'}},
            'status_code': {'status_code': 'FINISHED'}, 'permalink_url': {'permalink_url': 'https://facebook.com/p/5'},
            'permalink': {'permalink': 'https://instagram.com/p/71'}}[sent['fields'] if method == 'GET' else last]
        if isinstance(answer, Exception):
            raise answer
        reply = mock.Mock(ok='error' not in answer, status_code=400 if 'error' in answer else 200)
        reply.json.return_value = answer
        return reply

    def posted(self):
        return [path for method, path, _ in self.calls if method == 'POST' and not path.endswith('/media')]


@FAST
class DirectPosting(Marketing, TestCase):
    def setUp(self):
        super().setUp()
        for patch in (mock.patch.dict(channels.CONF, KEYS), mock.patch.object(
                channels, 'photo_url', return_value='https://res.cloudinary.com/x.jpg'), mock.patch('time.sleep')):
            patch.start()
            self.addCleanup(patch.stop)
        views._next_look['at'] = 0
        for channel in channels.AUTOMATIC:
            Connection.objects.create(channel=channel, ok=True, name='Mjomba', checked_at=timezone.now())
        MarketingSettings(auto_facebook=True, auto_instagram=True).save()
        timer = self.settings(MARKETING_RUN_KEY='knock')
        timer.enable()
        self.addCleanup(timer.disable)

    def meta(self, **answers):
        fake = Meta(**answers)
        patch = mock.patch.object(channels.requests, 'request', fake)
        patch.start()
        self.addCleanup(patch.stop)
        return fake

    def approve(self, item, auto='1', by=None):
        self.client.force_login(by or self.admin)
        reply = self.client.post(f'{ROOT}posts/{item.pk}/approve/', {'print': item.fingerprint(), 'auto': auto}, follow=True)
        item.refresh_from_db()
        return reply

    def waiting(self, **kw):
        return services.submit(self.post(**kw), self.worker)

    def scheduled(self, hours, **kw):
        item = self.waiting(publish_at=timezone.now() + timedelta(hours=5), **kw)
        services.approve(item, self.admin, item.fingerprint(), auto=True)
        item.refresh_from_db()
        item.publish_at = timezone.now() + timedelta(hours=hours)
        item.approved_print = item.fingerprint()
        item.save()
        return item

    def test_approve_posts_once_on_each_channel(self):
        for channel, last in (('facebook', '11/photos'), ('instagram', '22/media_publish')):
            fake, item = self.meta(), self.waiting(channel=channel, caption=f'{channel} sofa')
            self.assertEqual(fake.calls, [])
            self.client.force_login(self.admin)
            self.assertContains(self.client.get(f'{ROOT}posts/{item.pk}/'), 'Approve and post now')
            self.approve(item)
            self.assertEqual((item.status, fake.posted()), ('published', [last]))
            self.assertIn(channel, item.published_link)
            self.approve(item)
            self.client.post(f'{ROOT}posts/{item.pk}/retry/')
            self.assertIsNone(services.send(item))
            self.assertEqual(fake.posted(), [last])
            self.assertContains(self.client.get(f'{ROOT}posts/{item.pk}/'), 'by the website')

    def test_nothing_goes_out_without_the_owner(self):
        fake, item = self.meta(), self.waiting()
        self.approve(item, by=self.worker)
        self.client.post(f'{ROOT}posts/{item.pk}/retry/')
        services.send(item)
        services.send_due()
        self.assertEqual((item.status, fake.calls), ('awaiting', []))
        self.approve(item, auto='0')                    # the screen said "by hand"
        self.assertEqual((item.status, fake.calls), ('awaiting', []))

    def test_posts_approved_by_hand_never_go_out_later(self):
        MarketingSettings(auto_facebook=False).save()
        fake, item = self.meta(), self.waiting(publish_at=timezone.now() + timedelta(minutes=1))
        self.approve(item, auto='0')
        self.assertEqual((item.status, item.auto), ('scheduled', False))
        MarketingSettings(auto_facebook=True).save()
        with mock.patch.object(services.timezone, 'now', return_value=timezone.now() + timedelta(hours=1)):
            services.send_due()
        self.assertEqual(fake.calls, [])

    def test_timer_posts_what_is_due(self):
        fake, soon, due = self.meta(), self.scheduled(3, caption='Later'), self.scheduled(-1, caption='Now')
        self.assertEqual(self.client.post(ROOT + 'run/').status_code, 404)
        with self.settings(MARKETING_RUN_KEY=''):
            self.assertEqual(self.client.post(ROOT + 'run/', headers={'X-Run-Key': ''}).status_code, 404)
            dated = self.waiting(publish_at=timezone.now() + timedelta(hours=5), caption='No timer')
            self.approve(dated)
            self.assertEqual(dated.status, 'awaiting')
        with self.settings(MARKETING_RUN_KEY='knock'):
            self.assertEqual(self.client.post(ROOT + 'run/', headers={'X-Run-Key': 'wrong'}).status_code, 404)
            self.assertEqual(self.client.get(ROOT + 'run/', headers={'X-Run-Key': 'knock'}).status_code, 405)
            self.assertEqual(self.client.post(ROOT + 'run/', headers={'X-Run-Key': 'knock'}).json(), {'looked': True, 'sent': 1})
            with self.assertNumQueries(0):              # the database may sleep between posts
                self.assertEqual(self.client.post(ROOT + 'run/', headers={'X-Run-Key': 'knock'}).json(), {'looked': False})
        for item, status in ((soon, 'scheduled'), (due, 'published')):
            item.refresh_from_db()
            self.assertEqual(item.status, status)
        self.assertEqual(len(fake.posted()), 1)

    def test_changed_or_missed_posts_wait_for_a_person(self):
        fake, late = self.meta(), self.scheduled(-7, caption='Missed')
        changed = self.scheduled(-1, caption='Strong sofa')
        Product.objects.filter(pk=self.sofa.pk).update(price=20000)
        services.send_due()
        changed.refresh_from_db()
        late.refresh_from_db()
        self.assertEqual((changed.status, late.status, fake.calls), ('awaiting', 'awaiting', []))
        late = self.scheduled(-7, caption='Missed again')
        services.send_due()
        late.refresh_from_db()
        self.assertEqual((late.status, fake.calls), ('failed', []))

    def test_failures_are_told_and_can_be_retried(self):
        item = self.waiting()
        self.meta(photos={'error': {'code': 100, 'message': 'Bad SECRETKEY photo'}})
        page = self.approve(item)
        self.assertEqual(item.status, 'failed')
        self.assertContains(page, 'Bad [key] photo')
        self.assertNotContains(page, 'may still have gone out')
        fake = self.meta()
        self.client.post(f'{ROOT}posts/{item.pk}/retry/')
        item.refresh_from_db()
        self.assertEqual((item.status, len(fake.posted())), ('published', 1))

    def test_no_answer_is_never_retried_alone(self):
        item = self.waiting()
        fake = self.meta(photos=requests.Timeout('url?access_token=SECRETKEY'))
        page = self.approve(item)
        self.assertEqual(item.status, 'failed')
        self.assertContains(page, 'may still have gone out')
        self.assertNotContains(page, 'SECRETKEY')
        services.send_due()
        self.assertEqual(len(fake.posted()), 1)
        services.mark_posted(item, self.admin)          # the owner looked, and it was there
        stuck = self.scheduled(-1, caption='Cut off')
        ContentItem.objects.filter(pk=stuck.pk).update(
            status='sending', sending_since=timezone.now() - timedelta(minutes=11))
        services.send_due()
        stuck.refresh_from_db()
        self.assertEqual((stuck.status, len(fake.posted())), ('failed', 1))

    def test_expired_key_switches_posting_off(self):
        self.meta(photos={'error': {'code': 190, 'message': 'expired'}})
        self.approve(self.waiting())
        self.assertFalse(services.will_post('facebook') or services.will_post('instagram'))
        self.assertContains(self.client.get(ROOT + 'settings/'), 'has expired')

    def test_connection_test_posts_nothing(self):
        Connection.objects.all().delete()
        self.assertFalse(services.will_post('facebook'))
        fake = self.meta()
        self.client.force_login(self.worker)
        self.assertEqual(self.client.post(ROOT + 'test-connection/').status_code, 403)
        self.client.force_login(self.admin)
        page = self.client.post(ROOT + 'test-connection/', follow=True)
        self.assertContains(page, 'Connected to Mjomba Furniture')
        self.assertContains(page, '@mjomba')
        self.assertNotContains(page, 'SECRETKEY')
        self.assertEqual(fake.posted(), [])
        self.meta(name=requests.Timeout())
        channels.test()
        self.assertTrue(services.will_post('facebook'))         # one slow answer changes nothing

    def test_instagram_needs_a_photo(self):
        self.assertIn('Instagram needs a photo.', services.problems(self.post('instagram', product=None, caption='Hello')))
