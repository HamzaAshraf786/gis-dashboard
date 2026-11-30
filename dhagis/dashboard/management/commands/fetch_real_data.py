"""
Download REAL building footprints and boulevards for DHA Phase 2 Islamabad
from Overture Maps (free, open data) and save them as GeoJSON files.

Footprints come from Google Open Buildings, Microsoft ML Buildings and
OpenStreetMap: shapes that were detected/traced from satellite imagery.

Usage:
    python manage.py fetch_real_data
"""
import json
import random
import zlib
from pathlib import Path

import duckdb
from django.core.management.base import BaseCommand
from shapely import wkt
from shapely.geometry import mapping
from shapely.ops import nearest_points, transform, unary_union

from dashboard.views import to_meters

RELEASE = "s3://overturemaps-us-west-2/release/2026-11-18.0"
# Area around Iqbal Boulevard & Jinnah Boulevard, DHA Phase 2 (west, south, east, north)
BBOX = (73.148, 33.522, 73.166, 33.538)
SQM_PER_MARLA = 25.2929
DATA_DIR = Path(__file__).resolve().parents[2] / "data"


class Command(BaseCommand):
    help = "Fetch real building footprints + boulevards from Overture Maps"

    def handle(self, *args, **options):
        w, s, e, n = BBOX
        where = (f"bbox.xmin > {w} AND bbox.xmax < {e} "
                 f"AND bbox.ymin > {s} AND bbox.ymax < {n}")

        con = duckdb.connect()
        con.sql("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial; "
                "SET s3_region='us-west-2';")

        self.stdout.write("Downloading boulevards (about 1 minute)...")
        roads = con.sql(f"""
            SELECT names.primary, ST_AsText(geometry)
            FROM read_parquet('{RELEASE}/theme=transportation/type=segment/*', hive_partitioning=1)
            WHERE {where} AND names.primary ILIKE '%boulevard%'
        """).fetchall()

        # Merge the many small road segments into one shape per boulevard
        by_name = {}
        for name, geom_wkt in roads:
            by_name.setdefault(name, []).append(wkt.loads(geom_wkt))
        boulevards = {name: unary_union(parts) for name, parts in by_name.items()}
        self.stdout.write(f"  found: {', '.join(sorted(boulevards))}")

        self.stdout.write("Downloading building footprints (about 2 minutes)...")
        buildings = con.sql(f"""
            SELECT id, subtype, sources[1].dataset, ST_AsText(geometry)
            FROM read_parquet('{RELEASE}/theme=buildings/type=building/*', hive_partitioning=1)
            WHERE {where}
        """).fetchall()
        self.stdout.write(f"  found {len(buildings)} footprints")

        all_blvd_m = transform(to_meters, unary_union(list(boulevards.values())))
        iqbal = boulevards.get("Iqbal Boulevard")
        jinnah = boulevards.get("Jinnah Boulevard")

        features = []
        for i, (bid, subtype, source, geom_wkt) in enumerate(buildings, start=1):
            geom = wkt.loads(geom_wkt)
            if geom.geom_type not in ("Polygon", "MultiPolygon"):
                continue
            geom_m = transform(to_meters, geom)
            area_marla = round(geom_m.area / SQM_PER_MARLA, 1)
            if area_marla < 2:  # skip sheds, water tanks, etc.
                continue
            distance_m = round(geom_m.distance(all_blvd_m), 1)

            # Sector: the 4 blocks made by Iqbal Blvd (north-south) and Jinnah Blvd (east-west)
            c = geom.centroid
            east = iqbal is not None and c.x > nearest_points(iqbal, c)[0].x
            north = jinnah is not None and c.y > nearest_points(jinnah, c)[0].y
            sector = {(False, True): "Sector A", (True, True): "Sector B",
                      (False, False): "Sector C", (True, False): "Sector D"}[(east, north)]

            # Category: use Overture's tag if present, else a rule of thumb
            # (large buildings fronting a boulevard are usually commercial)
            if subtype in ("commercial", "retail", "office"):
                category = "Commercial"
            elif subtype == "residential":
                category = "Residential"
            else:
                category = "Commercial" if distance_m <= 40 and area_marla >= 15 else "Residential"

            # Status: NOT available in any free dataset, so it is SIMULATED.
            # Seeded from the building id so it stays the same every run.
            rng = random.Random(zlib.crc32(bid.encode()))
            status = rng.choices(
                ["Possessed", "Unpossessed", "Purchased", "Litigation", "Hold", "Mutated"],
                weights=[40, 20, 15, 6, 7, 12],
            )[0]

            features.append({
                "type": "Feature",
                "geometry": mapping(geom),
                "properties": {
                    "plot_id": f"D2-{i:04d}",
                    "overture_id": bid,
                    "source": source,
                    "sector": sector,
                    "category": category,
                    "status": status,
                    "area_marla": area_marla,
                    "distance_m": distance_m,
                },
            })

        DATA_DIR.mkdir(exist_ok=True)
        (DATA_DIR / "plots.geojson").write_text(
            json.dumps({"type": "FeatureCollection", "features": features}))
        (DATA_DIR / "boulevards.geojson").write_text(json.dumps({
            "type": "FeatureCollection",
            "features": [{"type": "Feature", "properties": {"name": name},
                          "geometry": mapping(g)} for name, g in sorted(boulevards.items())],
        }))
        self.stdout.write(self.style.SUCCESS(
            f"Saved {len(features)} plots and {len(boulevards)} boulevards to {DATA_DIR}"))
