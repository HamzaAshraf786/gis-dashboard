from django.contrib.gis.db import models


class Boulevard(models.Model):
    """Major road centerline stored as a PostGIS geometry (WGS84 / SRID 4326)."""

    name = models.CharField(max_length=120, unique=True)
    geom = models.GeometryField(srid=4326, spatial_index=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class PlotStatus(models.TextChoices):
    POSSESSED = "Possessed", "Possessed"
    UNPOSSESSED = "Unpossessed", "Unpossessed"
    PURCHASED = "Purchased", "Purchased"
    LITIGATION = "Litigation", "Litigation"
    HOLD = "Hold", "Hold"
    MUTATED = "Mutated", "Mutated"


class Plot(models.Model):
    """Building footprint / plot polygon stored in PostGIS (WGS84 / SRID 4326)."""

    plot_id = models.CharField(max_length=32, unique=True, db_index=True)
    overture_id = models.CharField(max_length=128, blank=True, default="")
    source = models.CharField(max_length=64, blank=True, default="Overture Maps")
    sector = models.CharField(max_length=64, db_index=True)
    category = models.CharField(max_length=32, db_index=True)
    status = models.CharField(
        max_length=32,
        choices=PlotStatus.choices,
        default=PlotStatus.UNPOSSESSED,
        db_index=True,
    )
    area_marla = models.FloatField()
    distance_m = models.FloatField(default=0.0, db_index=True)
    geom = models.GeometryField(srid=4326, spatial_index=True)

    class Meta:
        ordering = ["plot_id"]

    def __str__(self):
        return f"{self.plot_id} ({self.sector} - {self.status})"
