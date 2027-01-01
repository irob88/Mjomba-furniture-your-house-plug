from django.urls import path

from . import views

urlpatterns = [
    path('', views.home, name='mk_home'),
    path('products/', views.products, name='mk_products'),
    path('products/sheet.csv', views.sheet_download, name='mk_sheet_download'),
    path('products/import/', views.sheet_upload, name='mk_sheet_upload'),
    path('products/import/<int:pk>/', views.sheet_review, name='mk_sheet_review'),
    path('posts/', views.posts, name='mk_posts'),
    path('posts/new/', views.post_new, name='mk_post_new'),
    path('posts/<int:pk>/', views.post_detail, name='mk_post'),
    path('posts/<int:pk>/edit/', views.post_edit, name='mk_post_edit'),
    path('posts/<int:pk>/<slug:action>/', views.post_action, name='mk_post_action'),
    path('calendar/', views.calendar, name='mk_calendar'),
    path('test-connection/', views.test_connection, name='mk_test'),
    path('run/', views.run, name='mk_run'),
    path('settings/', views.marketing_settings, name='mk_settings'),
]
