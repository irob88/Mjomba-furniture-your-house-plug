"""Posting to Facebook and Instagram through Meta's official API.

Nothing here decides whether a post may go out. marketing.services does that first."""
import hashlib
import hmac
import logging
import time

import requests
from django.conf import settings
from django.utils import timezone

from .models import Connection

logger = logging.getLogger(__name__)
CONF = settings.META
AUTOMATIC = ('facebook', 'instagram')
EXPIRED = (102, 190)
# Instagram takes JPEGs between 4:5 and 1.9:1, up to 1440 wide. Others get white edges, never a crop.
INSTAGRAM_SHAPE = ('if_ar_lt_0.8/c_pad,ar_4:5,b_white/if_end/if_ar_gt_1.9/c_pad,ar_1.9,b_white/if_end/'
                   'c_limit,w_1440/f_jpg,q_90')


class ChannelError(Exception):
    """The message is safe to show. `unsure` means the post may have gone out anyway."""

    def __init__(self, message, unsure=False):
        super().__init__(message)
        self.unsure = unsure


def has_keys():
    return bool(CONF['PAGE_ID'] and CONF['PAGE_TOKEN'])


def connected(channel):
    return channel in AUTOMATIC and has_keys() and Connection.objects.filter(channel=channel, ok=True).exists()


def _call(method, path, **fields):
    fields['access_token'] = CONF['PAGE_TOKEN']
    if CONF['APP_SECRET']:
        fields['appsecret_proof'] = hmac.new(
            CONF['APP_SECRET'].encode(), CONF['PAGE_TOKEN'].encode(), hashlib.sha256).hexdigest()
    url = f'https://graph.facebook.com/{CONF["VERSION"]}/{path}'
    try:
        reply = requests.request(method, url, timeout=30, **{'params' if method == 'GET' else 'data': fields})
        data = reply.json()
    except (requests.RequestException, ValueError) as error:      # its text can hold the key, so only its type is logged
        logger.warning('Meta could not be reached: %s', type(error).__name__)
        raise ChannelError('Facebook did not answer.', unsure=True) from None
    if not isinstance(data, dict):
        raise ChannelError('Facebook sent an answer the website did not understand.', unsure=True)
    problem = data.get('error')
    if problem or not reply.ok:
        problem = problem if isinstance(problem, dict) else {}
        code = problem.get('code')
        logger.warning('Meta refused a request: code %s, subcode %s', code, problem.get('error_subcode'))
        if code in EXPIRED:
            Connection.objects.update(ok=False, error='The key from Meta has expired or was cancelled. A new one is needed.')
            raise ChannelError('The connection to Meta has expired. It needs a new key.')
        if code == 10 or isinstance(code, int) and 200 <= code <= 299:
            raise ChannelError('Meta says this key is not allowed to do that. A permission is missing.')
        if code in (4, 17, 32, 341, 613, 80001):
            raise ChannelError('Meta says there were too many requests. Wait an hour, then try again.')
        why = str(problem.get('error_user_msg') or problem.get('message') or 'no reason given')
        raise ChannelError(f'Meta said no: {why.replace(CONF["PAGE_TOKEN"], "[key]")[:250]}',
                           unsure=code in (None, 1, 2) or reply.status_code >= 500)
    return data


def _instagram_id():
    if CONF['INSTAGRAM_ID']:
        return CONF['INSTAGRAM_ID']
    found = _call('GET', CONF['PAGE_ID'], fields='instagram_business_account').get('instagram_business_account')
    if not found:
        raise ChannelError('No professional Instagram account is linked to this Facebook Page.')
    return found['id']


def test():
    """Asks Meta for the name of each account. Posts nothing."""
    for channel in AUTOMATIC:
        name, account, error = '', '', ''
        try:
            if not has_keys():
                raise ChannelError('The keys are not in Render yet.')
            if channel == 'facebook':
                account = CONF['PAGE_ID']
                name = _call('GET', account, fields='name')['name']
            else:
                account = _instagram_id()
                name = '@' + _call('GET', account, fields='username')['username']
        except ChannelError as problem:
            if problem.unsure and connected(channel):       # Meta is just slow today, nothing has changed
                continue
            error = str(problem)
        except KeyError:
            error = 'Meta did not say which account this is.'
        Connection.objects.update_or_create(channel=channel, defaults={
            'ok': not error, 'name': name[:200], 'account': account, 'error': error[:300], 'checked_at': timezone.now()})


def photo_url(item):
    """An address Meta can download the photo from."""
    url = item.image.url.replace('http://res.cloudinary', 'https://res.cloudinary') if item.image else ''
    if not url:
        return ''
    if not url.startswith('https://res.cloudinary.com/'):
        raise ChannelError('The photo is only on this computer, so Meta cannot fetch it.')
    shape = INSTAGRAM_SHAPE if item.channel == 'instagram' else 'c_limit,w_2048/f_jpg,q_90'
    return url.replace('/image/upload/', f'/image/upload/{shape}/', 1)


def publish(item):
    """Returns (Meta's id, link). Raises ChannelError."""
    return (_facebook if item.channel == 'facebook' else _instagram)(item)


def _link(path, field):
    try:                                    # it is already posted, so a missing link is not a failure
        link = str(_call('GET', path, fields=field).get(field) or '')
        return link if link.startswith('https://') else ''
    except ChannelError:
        return ''


def _posted_id(data):
    if not data.get('id') and not data.get('post_id'):
        raise ChannelError('Meta did not confirm the post.', unsure=True)
    return str(data.get('post_id') or data['id'])


def _facebook(item):
    photo = photo_url(item)
    if photo:
        data = _call('POST', f'{CONF["PAGE_ID"]}/photos', url=photo, caption=item.caption, published='true')
    else:
        data = _call('POST', f'{CONF["PAGE_ID"]}/feed', message=item.caption)
    post = _posted_id(data)
    return post, _link(post, 'permalink_url')


def _instagram(item):
    try:                                    # nothing is visible until the last step, so these can safely be retried
        account = _instagram_id()
        box = _posted_id(_call('POST', f'{account}/media', image_url=photo_url(item), caption=item.caption))
        for _ in range(10):
            state = _call('GET', box, fields='status_code').get('status_code')
            if state != 'IN_PROGRESS':
                break
            time.sleep(3)
    except ChannelError as error:
        error.unsure = False
        raise
    if state != 'FINISHED':
        raise ChannelError('Instagram could not prepare the photo. Try again, or choose another photo.')
    post = _posted_id(_call('POST', f'{account}/media_publish', creation_id=box))
    return post, _link(post, 'permalink')
