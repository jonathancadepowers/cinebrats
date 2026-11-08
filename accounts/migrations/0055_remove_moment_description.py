from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0054_blank_member_names"),
    ]

    operations = [
        migrations.RemoveField(model_name="moment", name="description"),
    ]
