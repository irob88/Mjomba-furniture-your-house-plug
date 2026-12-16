from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('store', '0008_fill_marketplace')]
    operations = [
        migrations.AlterField(
            model_name='category', name='slug',
            field=models.SlugField(blank=True, unique=True)),
        migrations.RemoveField(model_name='sellerprofile', name='is_approved'),
    ]
