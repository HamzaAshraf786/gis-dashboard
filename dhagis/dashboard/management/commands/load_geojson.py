"""
Load plots.geojson and boulevards.geojson into PostGIS using GeoDjango,
then compute exact meter distances to the nearest boulevard via PostGIS
UTM Zone 43N (SRID 32643).

Usage:
    python manage.py load_geojson
    python manage.py load_geojson --reload
"""
import json
import random
import zlib
from pathlib import Path

from django.contrib.gis.geos import GEOSGeometry
from django.core.management.base import BaseCommand
from django.db import connection, transaction

from dashboard.models import Boulevard, Plot, PlotStatus

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
PLOTS_FILE = DATA_DIR / "plots.geojson"
BOULEVARDS_FILE = DATA_DIR / "boulevards.geojson"
UTM_SRID = 32643  # WGS 84 / UTM zone 43N (Islamabad)

DHA_STATUSES = [
    PlotStatus.POSSESSED,
    PlotStatus.UNPOSSESSED,
    PlotStatus.PURCHASED,
    PlotStatus.LITIGATION,
    PlotStatus.HOLD,
    PlotStatus.MUTATED,
]
DHA_STATUS_WEIGHTS = [40, 20, 15, 6, 7, 12]
VALID_STATUSES = set(DHA_STATUSES)


class Command(BaseCommand):
    help = "Load GeoJSON features into PostGIS and compute spatial distances."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reload",
            action="store_true",
            help="Clear existing Plot/Boulevard rows and reload from GeoJSON.",
        )

    def handle(self, *args, **options):
        if Plot.objects.exists() and not options["reload"]:
            self.stdout.write("PostGIS already populated (use --reload to refresh).")
            return

        if not PLOTS_FILE.exists() or not BOULEVARDS_FILE.exists():
            self.stderr.write(
                f"GeoJSON files not found in {DATA_DIR}. Run `python manage.py fetch_real_data` first."
            )
            return

        boulevards_fc = json.loads(BOULEVARDS_FILE.read_text())
        plots_fc = json.loads(PLOTS_FILE.read_text())

        with transaction.atomic():
            Boulevard.objects.all().delete()
            Plot.objects.all().delete()

            blvd_objs = [
                Boulevard(
                    name=feat["properties"]["name"],
                    geom=GEOSGeometry(json.dumps(feat["geometry"]), srid=4326),
                )
                for feat in boulevards_fc["features"]
            ]
            Boulevard.objects.bulk_create(blvd_objs)

            plot_objs = []
            for feat in plots_fc["features"]:
                props = feat["properties"]
                raw_status = props.get("status", "")
                if raw_status in VALID_STATUSES:
                    status = raw_status
                else:
                    seed = zlib.crc32(props["plot_id"].encode())
                    status = random.Random(seed).choices(
                        DHA_STATUSES, weights=DHA_STATUS_WEIGHTS
                    )[0]
                plot_objs.append(
                    Plot(
                        plot_id=props["plot_id"],
                        overture_id=props.get("overture_id", ""),
                        source=props.get("source", "Overture Maps"),
                        sector=props["sector"],
                        category=props["category"],
                        status=status,
                        area_marla=props["area_marla"],
                        distance_m=props.get("distance_m", 0.0),
                        geom=GEOSGeometry(json.dumps(feat["geometry"]), srid=4326),
                    )
                )
            Plot.objects.bulk_create(plot_objs, batch_size=500)

            # Recompute distance_m directly in PostGIS (ST_Distance on UTM 32643)
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE dashboard_plot
                    SET distance_m = ROUND(
                        ST_Distance(
                            ST_Transform(geom, %s),
                            (SELECT ST_Transform(ST_Union(geom), %s) FROM dashboard_boulevard)
                        )::numeric,
                        1
                    )
                    """,
                    [UTM_SRID, UTM_SRID],
                )

        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded {Boulevard.objects.count()} boulevards and {Plot.objects.count()} plots into PostGIS."
            )
        )
