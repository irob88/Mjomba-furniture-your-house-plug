from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth.decorators import login_required
from django.urls import include, path

# One login page for everyone, so failed-login limits also protect the admin.
admin.site.login = login_required(admin.site.login)
admin.site.site_header = admin.site.site_title = 'Mjomba Your House Plug records'

urlpatterns = [
    path('admin/', admin.site.urls),
    path('dashboard/marketing/', include('marketing.urls')),
    path('', include('store.urls')),
]

handler404 = 'store.views.shop.not_found'

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
