import json
import math

from django.contrib.gis.db.models.functions import AsGeoJSON
from django.db import connection
from django.db.models import Case, Count, IntegerField, Q, Sum, Value, When
from django.http import JsonResponse
from django.shortcuts import render

from .models import Boulevard, Plot, PlotStatus

ORIGIN_LON, ORIGIN_LAT = 73.155, 33.515
M_PER_DEG_LAT = 110_540
M_PER_DEG_LON = 111_320 * math.cos(math.radians(ORIGIN_LAT))

STATUS_ORDER = [
    PlotStatus.POSSESSED,
    PlotStatus.UNPOSSESSED,
    PlotStatus.PURCHASED,
    PlotStatus.LITIGATION,
    PlotStatus.HOLD,
    PlotStatus.MUTATED,
]


def to_meters(lon, lat, z=None):
    """Flat-earth meter projection helper kept for fetch_real_data.py compatibility."""
    x = (lon - ORIGIN_LON) * M_PER_DEG_LON
    y = (lat - ORIGIN_LAT) * M_PER_DEG_LAT
    return x, y


def pct(part, whole):
    return round(part / whole * 100, 1) if whole else 0


def build_analysis(plots_qs, sector_plots_qs):
    """Compute dashboard KPIs and breakdowns using SQL aggregations in PostGIS."""
    totals = plots_qs.aggregate(
        total=Count("id"),
        possessed=Count("id", filter=Q(status=PlotStatus.POSSESSED)),
        total_area=Sum("area_marla"),
        unpossessed_area=Sum("area_marla", filter=Q(status=PlotStatus.UNPOSSESSED)),
    )

    total_count = totals["total"] or 0
    possessed_count = totals["possessed"] or 0

    area_by_status = {s: 0.0 for s in STATUS_ORDER}
    for row in plots_qs.values("status").annotate(area=Sum("area_marla")):
        if row["status"] in area_by_status:
            area_by_status[row["status"]] = round(row["area"] or 0.0, 1)

    by_category = {}
    cat_rows = plots_qs.values("category").annotate(
        count=Count("id"),
        possessed=Count("id", filter=Q(status=PlotStatus.POSSESSED)),
    )
    cat_map = {r["category"]: r for r in cat_rows}
    for cat in ("Residential", "Commercial"):
        row = cat_map.get(cat, {"count": 0, "possessed": 0})
        by_category[cat] = {
            "count": row["count"],
            "possession_rate": pct(row["possessed"], row["count"]),
        }

    by_sector = {}
    sec_rows = (
        plots_qs.values("sector")
        .annotate(
            count=Count("id"),
            possessed=Count("id", filter=Q(status=PlotStatus.POSSESSED)),
        )
        .order_by("sector")
    )
    for row in sec_rows:
        by_sector[row["sector"]] = {
            "count": row["count"],
            "possession_rate": pct(row["possessed"], row["count"]),
        }

    near_far = sector_plots_qs.aggregate(
        near_count=Count("id", filter=Q(distance_m__lte=100)),
        near_possessed=Count(
            "id", filter=Q(distance_m__lte=100, status=PlotStatus.POSSESSED)
        ),
        far_count=Count("id", filter=Q(distance_m__gt=100)),
        far_possessed=Count(
            "id", filter=Q(distance_m__gt=100, status=PlotStatus.POSSESSED)
        ),
    )

    opportunities_qs = (
        plots_qs.filter(
            status=PlotStatus.UNPOSSESSED, area_marla__gte=10, distance_m__lte=100
        )
        .annotate(
            is_commercial=Case(
                When(category="Commercial", then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .order_by("is_commercial", "-area_marla", "distance_m")
    )

    return {
        "possession_rate": pct(possessed_count, total_count),
        "unpossessed_area_marla": round(totals["unpossessed_area"] or 0.0, 1),
        "area_by_status": area_by_status,
        "by_category": by_category,
        "by_sector": by_sector,
        "near_vs_far": {
            "near": {
                "count": near_far["near_count"] or 0,
                "possession_rate": pct(
                    near_far["near_possessed"] or 0, near_far["near_count"] or 0
                ),
            },
            "far": {
                "count": near_far["far_count"] or 0,
                "possession_rate": pct(
                    near_far["far_possessed"] or 0, near_far["far_count"] or 0
                ),
            },
        },
        "opportunity_count": opportunities_qs.count(),
        "opportunities": list(
            opportunities_qs.values(
                "plot_id", "sector", "category", "area_marla", "distance_m"
            )[:10]
        ),
        "_total_area_marla": round(totals["total_area"] or 0.0, 1),
    }


def dashboard(request):
    return render(request, "dashboard/dashboard.html")


# ---------------------------------------------------------------------------
# Map layers: computed with RAW SPATIAL SQL in PostGIS
# ---------------------------------------------------------------------------
def rows_to_feature_collection(cursor):
    """Turn cursor rows into GeoJSON. The LAST column must be ST_AsGeoJSON(...)."""
    columns = [col.name for col in cursor.description]
    features = []
    for row in cursor.fetchall():
        *props, geojson = row
        features.append({
            "type": "Feature",
            "properties": dict(zip(columns[:-1], props)),
            "geometry": json.loads(geojson),
        })
    return {"type": "FeatureCollection", "features": features}


SECTORS_SQL = """
    SELECT
        sector,
        COUNT(*)                                          AS plots,
        ROUND(SUM(area_marla)::numeric, 1)::float         AS area_marla,
        ROUND(100.0 * COUNT(*) FILTER (WHERE status = 'Possessed') / COUNT(*), 1)::float
                                                          AS possession_rate,
        -- Build each sector's outline from its plots:
        -- 1. ST_Centroid      each plot polygon -> one point
        -- 2. ST_Collect       all points of the sector -> one multipoint
        -- 3. ST_ConcaveHull   shrink-wrap the points (0.3 = how tight)
        -- 4. ST_Transform     degrees (4326) -> metres (UTM 43N, 32643)
        -- 5. ST_Buffer 20     grow the outline 20 m so edge plots fall inside
        -- 6. ST_Transform     back to 4326 for Leaflet
        ST_AsGeoJSON(
            ST_Transform(
                ST_Buffer(
                    ST_Transform(ST_ConcaveHull(ST_Collect(ST_Centroid(geom)), 0.3), 32643),
                    20
                ),
                4326
            )
        )                                                 AS geojson
    FROM dashboard_plot
    GROUP BY sector
    ORDER BY sector;
"""

BUFFER_SQL = """
    -- geography type => the buffer distance is in METRES, not degrees
    SELECT
        100 AS distance_m,
        ST_AsGeoJSON(ST_Union(ST_Buffer(geom::geography, 100)::geometry)) AS geojson
    FROM dashboard_boulevard;
"""


_sectors_cache = None


def sectors_layer(request):
    # Sector outlines only change when plots are reloaded, and the hull query
    # takes a few seconds, so compute it once and keep it in memory.
    global _sectors_cache
    if _sectors_cache is None:
        with connection.cursor() as cursor:
            cursor.execute(SECTORS_SQL)
            _sectors_cache = rows_to_feature_collection(cursor)
    return JsonResponse(_sectors_cache)


def boulevards_layer(request):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT name,
                   ROUND(ST_Length(geom::geography))::int AS length_m,
                   ST_AsGeoJSON(geom) AS geojson
            FROM dashboard_boulevard
            ORDER BY name;
        """)
        return JsonResponse(rows_to_feature_collection(cursor))


def buffer_layer(request):
    with connection.cursor() as cursor:
        cursor.execute(BUFFER_SQL)
        return JsonResponse(rows_to_feature_collection(cursor))


def sector_analytics(request):
    sector = request.GET.get("sector")
    status_filter = request.GET.get("status")
    near_boulevard = request.GET.get("near_boulevard", "false").lower() == "true"

    plots_qs = Plot.objects.all()
    if sector:
        plots_qs = plots_qs.filter(sector=sector)
    if status_filter:
        plots_qs = plots_qs.filter(status=status_filter)
    sector_plots_qs = plots_qs
    if near_boulevard:
        plots_qs = plots_qs.filter(distance_m__lte=100)

    status_counts = {s: 0 for s in STATUS_ORDER}
    for row in plots_qs.values("status").annotate(count=Count("id")):
        if row["status"] in status_counts:
            status_counts[row["status"]] = row["count"]

    analysis = build_analysis(plots_qs, sector_plots_qs)
    total_area_marla = analysis.pop("_total_area_marla")

    # Serialize geometries directly in PostGIS with ST_AsGeoJSON
    plot_rows = plots_qs.annotate(geojson=AsGeoJSON("geom")).values(
        "plot_id", "sector", "category", "status", "area_marla", "distance_m", "source", "geojson"
    )
    features = [
        {
            "type": "Feature",
            "geometry": json.loads(row["geojson"]),
            "properties": {
                "plot_id": row["plot_id"],
                "sector": row["sector"],
                "category": row["category"],
                "status": row["status"],
                "area_marla": row["area_marla"],
                "distance_m": row["distance_m"],
                "source": row["source"] or "Overture Maps",
            },
        }
        for row in plot_rows
    ]

    blvd_rows = Boulevard.objects.annotate(geojson=AsGeoJSON("geom")).values("name", "geojson")
    boulevards = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": b["name"]},
                "geometry": json.loads(b["geojson"]),
            }
            for b in blvd_rows
        ],
    }

    sectors = list(
        Plot.objects.values_list("sector", flat=True).distinct().order_by("sector")
    )

    return JsonResponse({
        "data_source": "postgis",
        "sectors": sectors,
        "statuses": STATUS_ORDER,
        "kpis": {
            "total_plots": len(features),
            "total_area_marla": total_area_marla,
        },
        "chart": status_counts,
        "analysis": analysis,
        "geojson": {"type": "FeatureCollection", "features": features},
        "boulevards": boulevards,
    })
