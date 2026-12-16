from django.core.cache import cache


def client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    return (forwarded.split(',')[0].strip() or request.META.get('REMOTE_ADDR', ''))[:45]


def _key(name, who):
    return 'limit:' + name + ':' + ''.join(c if c.isalnum() else '_' for c in str(who).lower())[:120]


def blocked(name, who, limit):
    return (cache.get(_key(name, who)) or 0) >= limit


def count(name, who, seconds):
    key = _key(name, who)
    if not cache.add(key, 1, seconds):
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, seconds)


def clear(name, who):
    cache.delete(_key(name, who))
