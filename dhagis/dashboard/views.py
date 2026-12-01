import csv
import json
import math

from django.contrib.gis.db.models.functions import AsGeoJSON
from django.contrib.gis.geos import GEOSGeometry
from django.db import connection
from django.db.models import Case, Count, IntegerField, Q, Sum, Value, When
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render

from .models import Boulevard, Plot, PlotStatus

ORIGIN_LON, ORIGIN_LAT = 73.155, 33.515
M_PER_DEG_LAT = 110_540
M_PER_DEG_LON = 111_320 * math.cos(math.radians(ORIGIN_LAT))

STATUS_ORDER = [
    PlotStatus.CONSTRUCTED,
    PlotStatus.UNDER_CONSTRUCTION,
    PlotStatus.VACANT,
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
        built=Count("id", filter=Q(status=PlotStatus.CONSTRUCTED)),
        total_area=Sum("area_marla"),
        vacant_area=Sum("area_marla", filter=Q(status=PlotStatus.VACANT)),
    )

    total_count = totals["total"] or 0
    built_count = totals["built"] or 0

    area_by_status = {s: 0.0 for s in STATUS_ORDER}
    for row in plots_qs.values("status").annotate(area=Sum("area_marla")):
        if row["status"] in area_by_status:
            area_by_status[row["status"]] = round(row["area"] or 0.0, 1)

    by_category = {}
    cat_rows = plots_qs.values("category").annotate(
        count=Count("id"),
        built=Count("id", filter=Q(status=PlotStatus.CONSTRUCTED)),
    )
    cat_map = {r["category"]: r for r in cat_rows}
    for cat in ("Residential", "Commercial"):
        row = cat_map.get(cat, {"count": 0, "built": 0})
        by_category[cat] = {
            "count": row["count"],
            "built_rate": pct(row["built"], row["count"]),
        }

    by_sector = {}
    sec_rows = (
        plots_qs.values("sector")
        .annotate(
            count=Count("id"),
            built=Count("id", filter=Q(status=PlotStatus.CONSTRUCTED)),
        )
        .order_by("sector")
    )
    for row in sec_rows:
        by_sector[row["sector"]] = {
            "count": row["count"],
            "built_rate": pct(row["built"], row["count"]),
        }

    near_far = sector_plots_qs.aggregate(
        near_count=Count("id", filter=Q(distance_m__lte=100)),
        near_built=Count(
            "id", filter=Q(distance_m__lte=100, status=PlotStatus.CONSTRUCTED)
        ),
        far_count=Count("id", filter=Q(distance_m__gt=100)),
        far_built=Count(
            "id", filter=Q(distance_m__gt=100, status=PlotStatus.CONSTRUCTED)
        ),
    )

    opportunities_qs = (
        plots_qs.filter(
            status=PlotStatus.VACANT, area_marla__gte=10, distance_m__lte=100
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
        "built_rate": pct(built_count, total_count),
        "vacant_area_marla": round(totals["vacant_area"] or 0.0, 1),
        "area_by_status": area_by_status,
        "by_category": by_category,
        "by_sector": by_sector,
        "near_vs_far": {
            "near": {
                "count": near_far["near_count"] or 0,
                "built_rate": pct(
                    near_far["near_built"] or 0, near_far["near_count"] or 0
                ),
            },
            "far": {
                "count": near_far["far_count"] or 0,
                "built_rate": pct(
                    near_far["far_built"] or 0, near_far["far_count"] or 0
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
        ROUND(100.0 * COUNT(*) FILTER (WHERE status = 'Constructed') / COUNT(*), 1)::float
                                                          AS built_rate,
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


def filter_plots(request):
    """Apply the dashboard filters (?sector=&status=&near_boulevard=true).
    Returns (filtered plots, same plots before the 100 m filter)."""
    plots_qs = Plot.objects.all()
    if request.GET.get("sector"):
        plots_qs = plots_qs.filter(sector=request.GET["sector"])
    if request.GET.get("status"):
        plots_qs = plots_qs.filter(status=request.GET["status"])
    sector_plots_qs = plots_qs
    if request.GET.get("near_boulevard", "false").lower() == "true":
        plots_qs = plots_qs.filter(distance_m__lte=100)
    return plots_qs, sector_plots_qs


# ---------------------------------------------------------------------------
# Button 1: draw an area on the map -> statistics for the plots inside it
# ---------------------------------------------------------------------------
def area_analysis(request):
    # The browser sends the drawn polygon as GeoJSON text: ?geojson={...}
    try:
        area = GEOSGeometry(request.GET["geojson"], srid=4326)
    except Exception:  # missing or invalid GeoJSON
        return JsonResponse({"error": "send ?geojson=<polygon>"}, status=400)

    # Spatial filter: plots that touch/overlap the drawn polygon
    plots_qs = Plot.objects.filter(geom__intersects=area)

    by_status = {s: 0 for s in STATUS_ORDER}
    for row in plots_qs.values("status").annotate(n=Count("id")):
        by_status[row["status"]] = row["n"]
    totals = plots_qs.aggregate(plots=Count("id"), area_marla=Sum("area_marla"))

    # Size of the drawn area in m²: let PostGIS transform to UTM 43N (metres) and measure
    with connection.cursor() as cursor:
        cursor.execute("SELECT ST_Area(ST_Transform(ST_GeomFromEWKT(%s), 32643))", [area.ewkt])
        drawn_area_m2 = cursor.fetchone()[0]

    return JsonResponse({
        "drawn_area_m2": round(drawn_area_m2),
        "plots": totals["plots"],
        "plot_area_marla": round(totals["area_marla"] or 0, 1),
        "by_status": by_status,
        "built_rate": pct(by_status[PlotStatus.CONSTRUCTED], totals["plots"]),
    })


# ---------------------------------------------------------------------------
# Button 2: click the map -> nearest boulevard (KNN) and the plot at that point
# ---------------------------------------------------------------------------
NEAREST_SQL = """
    WITH pt AS (SELECT ST_SetSRID(ST_MakePoint(%s, %s), 4326) AS geom)  -- (lon, lat)
    SELECT
        b.name,
        ROUND(ST_Distance(ST_Transform(b.geom, 32643), ST_Transform(pt.geom, 32643)))::int AS distance_m,
        (SELECT plot_id FROM dashboard_plot p WHERE ST_Contains(p.geom, pt.geom) LIMIT 1) AS plot_id
    FROM dashboard_boulevard b, pt
    ORDER BY b.geom <-> pt.geom      -- <-> = nearest first (uses the spatial index)
    LIMIT 1;
"""


def nearest_boulevard(request):
    try:
        lat, lon = float(request.GET["lat"]), float(request.GET["lon"])
    except (KeyError, ValueError):
        return JsonResponse({"error": "send ?lat=&lon="}, status=400)
    with connection.cursor() as cursor:
        cursor.execute(NEAREST_SQL, [lon, lat])   # parameters, never f-strings (SQL injection)
        name, distance_m, plot_id = cursor.fetchone()
    return JsonResponse({"boulevard": name, "distance_m": distance_m, "plot_id": plot_id})


# ---------------------------------------------------------------------------
# Button 3: export the currently filtered plots as CSV (opens in Excel)
# ---------------------------------------------------------------------------
def export_csv(request):
    plots_qs, _ = filter_plots(request)
    fields = ["plot_id", "sector", "category", "status", "area_marla", "distance_m"]
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="plots.csv"'
    writer = csv.writer(response)
    writer.writerow(fields)
    writer.writerows(plots_qs.values_list(*fields))
    return response


def sector_analytics(request):
    plots_qs, sector_plots_qs = filter_plots(request)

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
