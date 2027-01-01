import calendar as months
import hmac
import time as clock
from datetime import date, datetime, time, timedelta
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from store.services import RuleError, log

from . import channels, services, sheets
from .forms import ContentForm, NewPostsForm, PostedForm, SettingsForm, SheetForm
from .models import CHANNELS, Connection, ContentEvent, ContentItem, MarketingSettings, SheetImport


def team(perm='view_contentitem'):
    """Staff with this marketing permission. Administrators have them all."""
    def wrap(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not request.user.is_staff or not request.user.has_perm('marketing.' + perm):
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return inner
    return wrap


def owner_only(view):
    @wraps(view)
    def inner(request, *args, **kwargs):
        if not services.is_owner(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return team()(inner)


@team()
def home(request):
    services.drop_stale_approvals()
    now, items = timezone.now(), ContentItem.objects.all()
    month = timezone.localtime(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    catalogue = list(services.advertised())
    return render(request, 'marketing/home.html', {
        'products': len(catalogue),
        'on_sale': sum(p.status == 'available' for p in catalogue),
        'missing': sum(bool(services.missing_facts(p)[0]) for p in catalogue),
        'awaiting': items.filter(status='awaiting').count(),
        'needs_info': items.filter(status='needs-info').count(),
        'planned': items.filter(status='scheduled').count(),
        'posted': items.filter(status='published', published_at__gte=month).count(),
        'due': items.filter(status__in=services.LIVE).exclude(publish_at__gt=now).select_related('product')[:10],
        'events': ContentEvent.objects.select_related('item__product', 'actor')[:10],
        'failed': items.filter(status='failed').count(),
        'rules': MarketingSettings.load(), 'channels': channel_rows()})


# --------------------------------------------------------------- products

@team()
def products(request):
    only, rows = request.GET.get('show', ''), []
    for p in services.advertised().select_related('category').order_by('name'):
        must, nice = services.missing_facts(p)
        if only == 'must' and not must or only == 'any' and not (must or nice):
            continue
        rows.append({'p': p, 'must': must, 'nice': nice})
    return render(request, 'marketing/products.html', {
        'page': Paginator(rows, 40).get_page(request.GET.get('page')), 'show': only, 'query': f'show={only}' if only else '',
        'form': SheetForm(), 'imports': SheetImport.objects.filter(applied_at=None)[:3]})


@team()
def sheet_download(request):
    response = HttpResponse(sheets.export(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="mjomba-products-{timezone.localdate()}.csv"'
    return response


def can_change_products(view):
    @wraps(view)
    def inner(request, *args, **kwargs):
        if not request.user.has_perm('store.change_product'):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return team()(inner)


@can_change_products
@require_POST
def sheet_upload(request):
    form = SheetForm(request.POST, request.FILES)
    if form.is_valid():
        try:
            return redirect('mk_sheet_review', sheets.read(form.cleaned_data['sheet'], request.user).pk)
        except RuleError as error:
            messages.error(request, str(error))
    else:
        messages.error(request, 'Choose a CSV file with something in it.')
    return redirect('mk_products')


@can_change_products
def sheet_review(request, pk):
    sheet, owner = get_object_or_404(SheetImport, pk=pk), services.is_owner(request.user)
    if request.method == 'POST':
        ticked = {int(n) for n in request.POST.getlist('keep') if n.isdecimal() and len(n) < 7}
        try:
            done, skipped = sheets.apply(sheet, ticked, request.user)
            messages.success(request, f'{done} change{"" if done == 1 else "s"} saved to the shop.' + (
                f' {skipped} skipped, because the product changed after you uploaded the sheet.' if skipped else ''))
            return redirect('mk_products')
        except RuleError as error:
            messages.error(request, str(error))
            return redirect('mk_sheet_review', pk)
    rows = [{**c, 'n': n, 'label': sheets.LABELS[c['field']], 'locked': c['field'] == 'price' and not owner,
             # Filling a gap is ticked for you. Replacing something never is.
             'ticked': not c['old'] and c['field'] != 'price'} for n, c in enumerate(sheet.changes)]
    return render(request, 'marketing/sheet_review.html', {'sheet': sheet, 'rows': rows})


# ------------------------------------------------------------------ posts

@team()
def posts(request):
    services.drop_stale_approvals()
    rows, status = ContentItem.objects.select_related('product', 'photo', 'created_by'), request.GET.get('status', '')
    if status in dict(ContentItem.STATUS_CHOICES):
        rows = rows.filter(status=status)
    return render(request, 'marketing/posts.html', {
        'page': Paginator(rows, 30).get_page(request.GET.get('page')), 'status': status,
        'query': f'status={status}' if status else '',
        'statuses': [s for s in ContentItem.STATUS_CHOICES if s[0] != 'sending']})


@team('add_contentitem')
def post_new(request):
    start = {'angle': 'features', 'products': [n for n in request.GET.getlist('product') if n.isdecimal()]}
    form = NewPostsForm(request.POST or None, initial=start)
    if request.method == 'POST' and form.is_valid():
        d = form.cleaned_data
        made = services.create_drafts(d['products'], d['channels'], d['angle'], request.user, d['campaign'])
        if len(made) == 1:
            return redirect('mk_post_edit', made[0].pk)
        messages.success(request, f'{len(made)} drafts made. Check each one, then send it for approval.')
        return redirect('/dashboard/marketing/posts/?status=draft')
    return render(request, 'marketing/post_new.html', {'form': form})


def _item(pk):
    return get_object_or_404(ContentItem.objects.select_related('product', 'photo', 'created_by', 'approved_by'), pk=pk)


@team()
def post_detail(request, pk):
    services.drop_stale_approvals()
    item = _item(pk)
    done = item.status == 'published'
    return render(request, 'marketing/post.html', {
        'item': item, 'problems': [] if done else services.problems(item), 'warnings': [] if done else services.warnings(item),
        'print': item.fingerprint(), 'auto': services.will_post(item.channel), 'now': timezone.now(), 'is_owner': services.is_owner(request.user),
        'ready': services.ready(item), 'steps': CHANNELS[item.channel][2], 'form': PostedForm(),
        'events': item.events.select_related('actor')})


@team('change_contentitem')
def post_edit(request, pk):
    item, before = _item(pk), _item(pk)
    if item.status in ('published', 'sending'):
        messages.error(request, 'This was already posted, so it cannot be changed.')
        return redirect('mk_post', pk)
    form = ContentForm(request.POST or None, instance=item)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            # Someone may have marked it as posted while this page was open.
            before = ContentItem.objects.select_for_update().get(pk=pk)
            try:
                services.save_edit(form.save(commit=False), before, request.user)
                if 'submit' in request.POST:
                    sent = services.submit(item, request.user)
                    if sent.status == 'awaiting':
                        messages.success(request, 'Sent for approval.')
                    else:
                        messages.error(request, 'Saved, but it needs something fixed first. See below.')
                else:
                    messages.success(request, 'Draft saved.')
            except RuleError as error:
                messages.error(request, str(error))
        return redirect('mk_post', pk)
    return render(request, 'marketing/post_edit.html', {
        'item': item, 'form': form, 'limit': CHANNELS[item.channel][1], 'was_approved': before.status in services.LIVE})


def _report(request, item):
    if item and item.status == 'published':
        messages.success(request, f'Posted on {item.get_channel_display()}.')
    elif item:
        messages.error(request, 'It was not posted. The reason is below.')
    else:
        messages.error(request, 'It was not posted, because something about it changed. Look at it again.')


@team('change_contentitem')
@require_POST
def post_action(request, pk, action):
    item = _item(pk)
    try:
        if action == 'submit':
            sent = services.submit(item, request.user)
            if sent.status == 'awaiting':
                messages.success(request, 'Sent for approval.')
            else:
                messages.error(request, 'It needs something fixed first. See below.')
        elif action == 'approve':
            item = services.approve(item, request.user, request.POST.get('print', ''), request.POST.get('auto') == '1')
            _next_look['at'] = 0
            if not item.auto:
                messages.success(request, 'Approved. It is ready to post by hand.')
            elif item.publish_at and item.publish_at > timezone.now():
                messages.success(request, f'Approved. The website will post it on {item.get_channel_display()} at the time you chose.')
            else:
                _report(request, services.send(item, request.user))
        elif action == 'retry':
            if not services.is_owner(request.user):
                raise RuleError('Only the shop owner can post this.')
            _report(request, services.send(item, request.user, retry=item.status == 'failed'))
        elif action == 'reject':
            services.reject(item, request.user, request.POST.get('reason', ''))
            messages.success(request, 'Rejected.')
        elif action == 'posted':
            form = PostedForm(request.POST)
            if not form.is_valid():
                raise RuleError('That link does not look right. Leave it empty if you do not have one.')
            services.mark_posted(item, request.user, form.cleaned_data['link'])
            messages.success(request, 'Marked as posted.')
        elif action == 'delete':
            services.delete_draft(item, request.user)
            messages.success(request, 'Deleted.')
            return redirect('mk_posts')
        else:
            raise Http404
    except RuleError as error:
        messages.error(request, str(error))
    return redirect('mk_post', pk)


@team()
def calendar(request):
    services.drop_stale_approvals()
    today = timezone.localdate()
    try:
        first = datetime.strptime(request.GET.get('month', ''), '%Y-%m').date()
        if not 2020 <= first.year <= 2100:
            raise ValueError
    except ValueError:
        first = today.replace(day=1)
    weeks = months.Calendar().monthdatescalendar(first.year, first.month)
    zone = timezone.get_current_timezone()
    start = datetime.combine(weeks[0][0], time.min, zone)
    end = datetime.combine(weeks[-1][-1] + timedelta(days=1), time.min, zone)
    days = {}
    for item in ContentItem.objects.select_related('product').exclude(status='rejected').filter(
            publish_at__gte=start, publish_at__lt=end).order_by('publish_at'):
        days.setdefault(timezone.localdate(item.publish_at), []).append(item)
    return render(request, 'marketing/calendar.html', {
        'weeks': [[{'day': d, 'items': days.get(d, []), 'other': d.month != first.month} for d in week] for week in weeks],
        'first': first, 'today': today, 'before': first - timedelta(days=1), 'after': date(
            first.year + first.month // 12, first.month % 12 + 1, 1),
        'undated': ContentItem.objects.select_related('product').filter(
            publish_at=None).exclude(status__in=('published', 'rejected'))[:20]})


@owner_only
def marketing_settings(request):
    rules, old = MarketingSettings.load(), MarketingSettings.load()
    form = SettingsForm(request.POST or None, instance=rules)
    if request.method == 'POST' and form.is_valid():
        form.save()
        for name in ('delivery_rules', 'payment_rules'):
            text = getattr(old, name)
            if text and text != getattr(rules, name):       # approved posts may still quote the old rule
                ContentItem.objects.filter(status__in=services.LIVE, caption__contains=text).update(approved_print='')
        log(request.user, 'Marketing settings changed', 'Marketing', ', '.join(form.changed_data))
        messages.success(request, 'Settings saved.')
        return redirect('mk_settings')
    return render(request, 'marketing/settings.html', {
        'form': form, 'channels': channel_rows(), 'has_keys': channels.has_keys(), 'timer': bool(settings.MARKETING_RUN_KEY)})


def channel_rows():
    """Each channel and what is really true about it."""
    known = {c.channel: c for c in Connection.objects.all()} if channels.has_keys() else {}
    return [{'name': row[0], 'auto': services.will_post(code), 'can': code in channels.AUTOMATIC,
             'link': known.get(code)} for code, row in CHANNELS.items()]


@owner_only
@require_POST
def test_connection(request):
    channels.test()
    for c in Connection.objects.all():
        if c.ok:
            messages.success(request, f'{c.get_channel_display()} answered: {c.name}.')
        else:
            messages.error(request, f'{c.get_channel_display()}: {c.error}')
    return redirect('mk_settings')


# The timer knocks every 10 minutes. Between posts we answer without waking the database,
# which has limited free hours, and look again at least once an hour.
_next_look = {'at': 0}


@csrf_exempt
@require_POST
def run(request):
    key = settings.MARKETING_RUN_KEY
    if not key or not hmac.compare_digest(request.headers.get('X-Run-Key', '').encode(), key.encode()):
        raise Http404
    if clock.time() < _next_look['at']:
        return JsonResponse({'looked': False})
    sent, due = services.send_due()
    wait = max(0, (due - timezone.now()).total_seconds()) if due else 3600
    _next_look['at'] = clock.time() + min(wait, 3600)
    return JsonResponse({'looked': True, 'sent': sent})
