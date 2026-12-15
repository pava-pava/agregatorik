from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("storefront", "0002_purchaseline"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchase",
            name="revision",
            field=models.PositiveBigIntegerField(default=0),
        ),
    ]
