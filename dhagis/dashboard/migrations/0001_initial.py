import django.contrib.gis.db.models.fields
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Boulevard",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120, unique=True)),
                ("geom", django.contrib.gis.db.models.fields.GeometryField(srid=4326)),
            ],
            options={
                "ordering": ["name"],
            },
        ),
        migrations.CreateModel(
            name="Plot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("plot_id", models.CharField(db_index=True, max_length=32, unique=True)),
                ("overture_id", models.CharField(blank=True, default="", max_length=128)),
                ("source", models.CharField(blank=True, default="Overture Maps", max_length=64)),
                ("sector", models.CharField(db_index=True, max_length=64)),
                ("category", models.CharField(db_index=True, max_length=32)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("Possessed", "Possessed"),
                            ("Unpossessed", "Unpossessed"),
                            ("Purchased", "Purchased"),
                            ("Litigation", "Litigation"),
                            ("Hold", "Hold"),
                            ("Mutated", "Mutated"),
                        ],
                        db_index=True,
                        default="Unpossessed",
                        max_length=32,
                    ),
                ),
                ("area_marla", models.FloatField()),
                ("distance_m", models.FloatField(db_index=True, default=0.0)),
                ("geom", django.contrib.gis.db.models.fields.GeometryField(srid=4326)),
            ],
            options={
                "ordering": ["plot_id"],
            },
        ),
    ]
