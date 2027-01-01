"""Starter texts, built only from facts saved in the shop. No AI, no cost, nothing invented."""
from django.conf import settings

ANGLES = [
    ('features', 'What it is'), ('room', 'How it changes a room'), ('price', 'Price'),
    ('custom', 'Made the way you want'), ('trust', 'Trust'), ('delivery', 'Delivery'),
]


def money(amount):
    return f'KSh {amount:,.2f}'.removesuffix('.00')


def facts(product):
    rows = [('Size', product.dimensions), ('Material', product.material), ('Colour', product.colour)]
    return [f'{label}: {value}' for label, value in rows if value]


def opening(product, angle, rules):
    name = product.name
    return {
        'features': f'{name}, now at {rules.business_name}.',
        'room': f'Give your room a fresh look with this {name}.',
        'price': f'{name} at {money(product.price)}.',
        'custom': f'Like this {name} but want a different size or colour? Tell us what you need and we will talk it through.',
        'trust': f'Thinking about this {name}? Ask us for more photos or a video before you decide.',
        'delivery': f'{name}: tell us where you are and we will talk about getting it to you.',
    }[angle]


def compose(product, channel, angle, rules, shop):
    link = settings.SITE_URL + product.get_absolute_url()
    first = opening(product, angle, rules)
    lines = facts(product)
    if product.condition == 'second-hand':
        lines.insert(0, 'Condition: second-hand')
    if angle != 'price':
        lines.append(f'Price: {money(product.price)}')
    second_hand = product.condition == 'second-hand'
    if angle == 'delivery' and rules.delivery_confirmed and rules.delivery_rules and not (
            second_hand and rules.free_delivery_new_only):
        lines.append(rules.delivery_rules)
    if angle in ('price', 'trust') and rules.payment_confirmed and rules.payment_rules:
        lines.append(rules.payment_rules)
    ask = f'WhatsApp or call {shop.phone}'

    if channel == 'tiktok':
        detail = ', '.join(facts(product)) or 'the finish, the corners and the inside'
        return (f'SCRIPT\n1. Start close on the {product.name}. Say: "{first}"\n2. Walk around it slowly. Show: {detail}.\n'
                f'3. End wide. Say: "{money(product.price)}. {ask}."\n\nCAPTION\n{first}\n{ask}')
    if channel == 'whatsapp':
        return '\n'.join([first, *lines, link])
    if channel == 'google':             # Google can refuse updates with a phone number in the text
        return '\n'.join([first, *lines, 'See it on our website.'])
    if channel == 'instagram':
        return '\n'.join([first, '', *lines, '', f'{ask}, or tap the link in our profile.'])
    return '\n'.join([first, '', *lines, '', f'{ask}', link])
