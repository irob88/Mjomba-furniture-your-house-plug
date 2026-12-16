from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from .. import services, throttle
from ..forms import SellerForm, SellerSignupForm, SignupForm


def _signup(request, form_class, template, goes_to):
    if request.user.is_authenticated:
        return redirect(goes_to)
    form = form_class(request.POST or None)
    ip = throttle.client_ip(request)
    if request.method == 'POST' and form.is_valid():
        if throttle.blocked('signup', ip, 10):
            form.add_error(None, 'Too many new accounts from here. Please try again in an hour.')
        else:
            user = form.save()
            throttle.count('signup', ip, 3600)
            login(request, user)
            return redirect(goes_to)
    return render(request, template, {'form': form})


def signup(request):
    return _signup(request, SignupForm, 'accounts/signup.html', 'account')


def seller_signup(request):
    """New visitors get an account and a shop. Existing customers just add the shop."""
    if not request.user.is_authenticated:
        return _signup(request, SellerSignupForm, 'accounts/seller_signup.html', 'seller_home')
    if hasattr(request.user, 'seller_profile'):
        return redirect('seller_home')
    form = SellerForm(request.POST or None, initial={
        'phone_number': services.profile_for(request.user).phone_number})
    if request.method == 'POST' and form.is_valid():
        form.instance.user = request.user
        form.save()
        messages.success(request, 'Thank you. We will review your seller account.')
        return redirect('seller_home')
    return render(request, 'accounts/seller_signup.html', {'form': form})


@login_required
def account(request):
    profile = services.profile_for(request.user)
    return render(request, 'accounts/account.html', {
        'profile': profile,
        'referral_url': request.build_absolute_uri('/') + f'?ref={profile.referral_code}',
        'orders': request.user.orders.prefetch_related('items')[:20],
        'referrals': request.user.referrals.select_related('sale__product')[:50],
    })
