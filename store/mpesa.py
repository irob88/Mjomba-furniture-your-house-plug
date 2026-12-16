"""M-Pesa prompts for listing fees (Safaricom Daraja STK push)."""
import base64
import hmac
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from django.conf import settings

logger = logging.getLogger(__name__)
CONF = settings.MPESA


class MpesaError(Exception):
    pass


def enabled():
    return all(CONF[k] for k in ('CONSUMER_KEY', 'CONSUMER_SECRET', 'SHORTCODE', 'PASSKEY', 'CALLBACK_TOKEN'))


def token_ok(token):
    return enabled() and hmac.compare_digest(token.encode(), CONF['CALLBACK_TOKEN'].encode())


_saved = {}


def _token():
    if _saved.get('until', 0) < time.monotonic():
        auth = requests.get(
            CONF['BASE_URL'] + '/oauth/v1/generate?grant_type=client_credentials',
            auth=(CONF['CONSUMER_KEY'], CONF['CONSUMER_SECRET']), timeout=15)
        auth.raise_for_status()
        _saved.update(value=auth.json()['access_token'], until=time.monotonic() + 3000)
    return _saved['value']


def _post(path, body):
    try:
        reply = requests.post(
            CONF['BASE_URL'] + path, json=body, timeout=20,
            headers={'Authorization': 'Bearer ' + _token()})
        data = reply.json()
    except (requests.RequestException, ValueError, KeyError) as error:
        logger.warning('M-Pesa request failed: %s', type(error).__name__)
        raise MpesaError('M-Pesa could not be reached. Please try again in a moment.') from error
    if not reply.ok:
        logger.warning('M-Pesa refused a request: %s', data.get('errorMessage'))
        raise MpesaError('M-Pesa did not accept the request. Please try again.')
    return data


def _signed():
    stamp = datetime.now(ZoneInfo('Africa/Nairobi')).strftime('%Y%m%d%H%M%S')
    password = base64.b64encode((CONF['SHORTCODE'] + CONF['PASSKEY'] + stamp).encode()).decode()
    return {'BusinessShortCode': CONF['SHORTCODE'], 'Password': password, 'Timestamp': stamp}


def send_prompt(payment, callback_url):
    data = _post('/mpesa/stkpush/v1/processrequest', {
        **_signed(), 'TransactionType': CONF['TRANSACTION_TYPE'], 'Amount': int(payment.amount),
        'PartyA': payment.phone_number, 'PartyB': CONF['PARTY_B'], 'PhoneNumber': payment.phone_number,
        'CallBackURL': callback_url, 'AccountReference': f'LIST{payment.pk}',
        'TransactionDesc': 'Listing fee'})
    if str(data.get('ResponseCode')) != '0' or not data.get('CheckoutRequestID'):
        raise MpesaError('M-Pesa did not accept the request. Please try again.')
    payment.checkout_request_id = data['CheckoutRequestID']
    payment.merchant_request_id = data.get('MerchantRequestID', '')
    payment.save(update_fields=['checkout_request_id', 'merchant_request_id'])


# Safaricom's way of saying "the customer has not finished yet".
STILL_WAITING = ('4999',)
REASONS = {
    '1': 'There was not enough money in the M-Pesa account.',
    '1032': 'The payment was cancelled on the phone.',
    '1037': 'The phone did not respond. Make sure it is on and unlocked, then try again.',
    '1019': 'The request took too long. Please try again.',
    '2001': 'The M-Pesa PIN was wrong.',
    'setup': 'M-Pesa prompts are not working right now. Please pay by Till or Send Money instead.',
}


def check(payment, receipt=''):
    """Asks Safaricom what happened and acts on the answer. Returns the status.

    Their answer is the only thing that counts, so a forged message to our
    callback address cannot activate a listing."""
    from . import services
    if payment.status != 'pending' or not payment.checkout_request_id:
        return payment.status
    try:
        data = _post('/mpesa/stkpushquery/v1/query', {
            **_signed(), 'CheckoutRequestID': payment.checkout_request_id})
    except MpesaError:
        return 'pending'            # also what they reply while the PIN is being typed
    code = str(data.get('ResultCode', ''))
    # Safaricom reports a wrong store number under the "still waiting" code.
    if 'merchant does not exist' in str(data.get('ResultDesc', '')).lower():
        logger.error('M-Pesa does not know this store number or Till. Check the M-Pesa settings.')
        code = 'setup'
    try:
        if code == '0':
            services.confirm_listing_payment(payment, receipt, by_mpesa=True)
        elif code and code not in STILL_WAITING:
            services.close_listing_payment(
                payment, 'failed', None, REASONS.get(code, 'M-Pesa did not complete the payment.'))
    except services.RuleError as error:
        logger.warning('M-Pesa payment %s needs a manual check: %s', payment.pk, error)
    payment.refresh_from_db()
    return payment.status
