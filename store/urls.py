from django.contrib.auth import views as auth
from django.urls import path

from .forms import LoginForm
from .views import accounts, dashboard, seller, shop

urlpatterns = [
    path('', shop.home, name='home'),
    path('furniture/', shop.catalogue, name='catalogue'),
    path('category/<slug:slug>/', shop.catalogue, name='category'),
    path('product/<slug:slug>/', shop.product_detail, name='product_detail'),
    path('product/<slug:slug>/ask/', shop.ask, name='product_ask'),
    path('product/<slug:slug>/report/', shop.report, name='product_report'),
    path('compare/', shop.compare, name='compare'),
    path('cart/', shop.cart, name='cart'),
    path('cart/data/', shop.cart_data, name='cart_data'),
    path('order/<str:reference>/', shop.order_done, name='order_done'),
    path('services/', shop.page, {'name': 'services'}, name='services'),
    path('about/', shop.page, {'name': 'about'}, name='about'),
    path('contact/', shop.page, {'name': 'contact'}, name='contact'),
    path('policies/', shop.page, {'name': 'policies'}, name='policies'),
    path('returns-policy/', shop.page, {'name': 'returns'}, name='returns'),
    path('delivery-policy/', shop.page, {'name': 'delivery'}, name='delivery'),
    path('custom-furniture-policy/', shop.page, {'name': 'custom'}, name='custom'),
    path('second-hand-policy/', shop.page, {'name': 'second_hand'}, name='second_hand'),
    path('terms/', shop.page, {'name': 'terms'}, name='terms'),
    path('privacy/', shop.page, {'name': 'privacy'}, name='privacy'),
    path('healthz', shop.health),
    path('robots.txt', shop.robots),
    path('sitemap.xml', shop.sitemap, name='sitemap'),

    path('accounts/signup/', accounts.signup, name='signup'),
    path('accounts/seller/', accounts.seller_signup, name='seller_signup'),
    path('accounts/', accounts.account, name='account'),
    path('accounts/login/', auth.LoginView.as_view(
        template_name='accounts/login.html', authentication_form=LoginForm,
        redirect_authenticated_user=True), name='login'),
    path('accounts/logout/', auth.LogoutView.as_view(), name='logout'),
    path('accounts/password/', auth.PasswordChangeView.as_view(
        template_name='accounts/form.html', success_url='/accounts/',
        extra_context={'title': 'Change your password', 'button': 'Change password'}), name='password_change'),
    path('accounts/reset/', auth.PasswordResetView.as_view(
        template_name='accounts/form.html', email_template_name='accounts/reset_email.txt',
        subject_template_name='accounts/reset_subject.txt',
        extra_context={'title': 'Reset your password', 'button': 'Email me a link'}), name='password_reset'),
    path('accounts/reset/sent/', auth.PasswordResetDoneView.as_view(
        template_name='accounts/message.html',
        extra_context={'title': 'Check your email', 'message':
                       'If an account uses that address, a link to set a new password is on its way.'}),
        name='password_reset_done'),
    path('accounts/reset/<uidb64>/<token>/', auth.PasswordResetConfirmView.as_view(
        template_name='accounts/form.html',
        extra_context={'title': 'Choose a new password', 'button': 'Save password'}),
        name='password_reset_confirm'),
    path('accounts/reset/done/', auth.PasswordResetCompleteView.as_view(
        template_name='accounts/message.html',
        extra_context={'title': 'Password changed', 'message': 'You can log in with your new password.'}),
        name='password_reset_complete'),

    path('seller/', seller.home, name='seller_home'),
    path('seller/new/', seller.product_edit, name='seller_product_new'),
    path('seller/<int:pk>/edit/', seller.product_edit, name='seller_product_edit'),
    path('seller/<int:pk>/pay/', seller.pay, name='seller_pay'),
    path('seller/<int:pk>/pay/status/', seller.pay_status, name='seller_pay_status'),
    path('seller/<int:pk>/<slug:action>/', seller.product_action, name='seller_product_action'),
    path('mpesa/callback/<str:token>/', seller.mpesa_callback, name='mpesa_callback'),

    path('dashboard/', dashboard.home, name='dashboard'),
    path('dashboard/products/', dashboard.products, name='dash_products'),
    path('dashboard/products/new/', dashboard.product_edit, name='dash_product_new'),
    path('dashboard/products/<int:pk>/', dashboard.product_edit, name='dash_product_edit'),
    path('dashboard/products/<int:pk>/<slug:action>/', dashboard.product_action, name='dash_product_action'),
    path('dashboard/categories/', dashboard.categories, name='dash_categories'),
    path('dashboard/categories/<int:pk>/', dashboard.categories, name='dash_category_edit'),
    path('dashboard/sellers/', dashboard.sellers, name='dash_sellers'),
    path('dashboard/sellers/<int:pk>/', dashboard.seller_action, name='dash_seller_action'),
    path('dashboard/reports/', dashboard.reports, name='dash_reports'),
    path('dashboard/reports/<int:pk>/', dashboard.report_action, name='dash_report_action'),
    path('dashboard/orders/', dashboard.orders, name='dash_orders'),
    path('dashboard/orders/<int:pk>/', dashboard.order_detail, name='dash_order'),
    path('dashboard/sales/', dashboard.sales, name='dash_sales'),
    path('dashboard/sales/new/', dashboard.sale_new, name='dash_sale_new'),
    path('dashboard/sales/<int:pk>/settle/', dashboard.sale_settle, name='dash_sale_settle'),
    path('dashboard/payments/', dashboard.payments, name='dash_payments'),
    path('dashboard/payments/<int:pk>/', dashboard.payment_action, name='dash_payment_action'),
    path('dashboard/referrals/', dashboard.referrals, name='dash_referrals'),
    path('dashboard/referrals/<int:pk>/', dashboard.referral_action, name='dash_referral_action'),
    path('dashboard/settings/', dashboard.shop_settings, name='dash_settings'),
    path('dashboard/history/', dashboard.history, name='dash_history'),
    path('dashboard/team/', dashboard.team, name='dash_team'),
]
