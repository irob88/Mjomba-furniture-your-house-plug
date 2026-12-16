"""M-Pesa prompts for listing fees (Safaricom Daraja STK push)."""
import base64
import hmac
import logging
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


def _post(path, body):
    try:
        auth = requests.get(
            CONF['BASE_URL'] + '/oauth/v1/generate?grant_type=client_credentials',
            auth=(CONF['CONSUMER_KEY'], CONF['CONSUMER_SECRET']), timeout=15)
        auth.raise_for_status()
        reply = requests.post(
            CONF['BASE_URL'] + path, json=body, timeout=20,
            headers={'Authorization': 'Bearer ' + auth.json()['access_token']})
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


def really_paid(payment):
    """Asks Safaricom directly, so a forged callback cannot activate a listing."""
    data = _post('/mpesa/stkpushquery/v1/query', {
        **_signed(), 'CheckoutRequestID': payment.checkout_request_id})
    return str(data.get('ResultCode')) == '0'
