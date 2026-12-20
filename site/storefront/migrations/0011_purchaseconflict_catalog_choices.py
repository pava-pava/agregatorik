from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("storefront", "0010_comparison_quantities"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchaseconflict",
            name="catalog_choices",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
