from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def set_owner(apps, schema_editor):
    User = apps.get_model(*settings.AUTH_USER_MODEL.split('.'))
    ShopSettings = apps.get_model('store', 'ShopSettings')
    owner = (User.objects.filter(username='mjombaadmin', is_superuser=True).first()
             or User.objects.filter(is_superuser=True).order_by('date_joined', 'pk').first())
    if owner:
        shop, _ = ShopSettings.objects.get_or_create(pk=1)
        shop.owner = owner
        shop.save(update_fields=['owner'])


class Migration(migrations.Migration):

    dependencies = [
        ('store', '0014_longer_listing'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='shopsettings',
            name='owner',
            field=models.ForeignKey(blank=True, editable=False, null=True,
                                    on_delete=django.db.models.deletion.PROTECT, related_name='+',
                                    to=settings.AUTH_USER_MODEL),
        ),
        migrations.RunPython(set_owner, migrations.RunPython.noop),
    ]
