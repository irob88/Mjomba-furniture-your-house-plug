import re

CSP = ("default-src 'self'; img-src 'self' data: blob: https://res.cloudinary.com; "
       "media-src 'self' blob: https://res.cloudinary.com; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self' https://wa.me")


class SiteMiddleware:
    """Remembers ?ref=CODE from a shared link and adds the browser security policy."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        code = request.GET.get('ref', '')
        if code and re.fullmatch(r'[A-Za-z0-9]{6,12}', code):
            # The first person to share gets the credit.
            request.session.setdefault('ref', code.upper())
        response = self.get_response(request)
        response.setdefault('Content-Security-Policy', CSP)
        return response
