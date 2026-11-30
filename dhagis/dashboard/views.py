import json
import math

from django.contrib.gis.db.models.functions import AsGeoJSON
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
