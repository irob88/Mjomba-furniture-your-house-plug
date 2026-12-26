from django.db import migrations


def fix(apps, schema_editor):
    Category = apps.get_model('store', 'Category')
    row = Category.objects.filter(name__in=['Dinning sets.', 'Dinning sets'], slug='dinning-sets').first()
    if row:
        row.name = 'Dining sets'
        if not Category.objects.filter(slug='dining-sets').exists():
            row.slug = 'dining-sets'
        row.save()


class Migration(migrations.Migration):

    dependencies = [('store', '0017_seller_report')]

    operations = [migrations.RunPython(fix, migrations.RunPython.noop)]
