from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("scoring", "0009_alter_scoringweightsversion_base_z")]

    operations = [
        # Existing versions are immutable snapshots of a formula that had no
        # Auteur term, so they get 0.0. The field default (0.15) then applies to
        # every version minted from here on.
        migrations.AddField(
            model_name="scoringweightsversion",
            name="auteur_weight",
            field=models.FloatField(default=0.0),
        ),
        migrations.AlterField(
            model_name="scoringweightsversion",
            name="auteur_weight",
            field=models.FloatField(
                default=0.15,
                help_text="Added per Auteur collection a film belongs to, times the square root of the count. Deliberately the smallest — a great director does not by itself make a film essential.",
                verbose_name="Auteur membership",
            ),
        ),
    ]
