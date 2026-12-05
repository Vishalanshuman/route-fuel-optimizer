import logging
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import status
from django.conf import settings
from django.shortcuts import render
from .services.geocoding import geocode_us_location
from .services.routing import get_driving_route
from .services.fuel import load_fuel_stations, optimize_fuel_stops

logger = logging.getLogger(__name__)

def home(request):
    context = {
        "geoapify_api_key": settings.GEOAPIFY_API_KEY,
    }
    return render(request, "index.html", context)

@api_view(["GET"])
def health(request):
    logger.info("Health check requested")
    return Response({"status": "ok", "service": "route-fuel-optimizer"})

@api_view(["POST"])
def plan_route(request):
    start = request.data.get("start_location")
    finish = request.data.get("finish_location")
    if not isinstance(start, str) or not start.strip():
        logger.warning("Route planning rejected: start_location is missing or invalid")
        return Response({"error": "start_location is required."}, status=status.HTTP_400_BAD_REQUEST)
    if not isinstance(finish, str) or not finish.strip():
        logger.warning("Route planning rejected: finish_location is missing or invalid")
        return Response({"error": "finish_location is required."}, status=status.HTTP_400_BAD_REQUEST)

    logger.info("Route planning started")
    try:
        logger.info("Resolving route endpoints")
        start_point = geocode_us_location(start.strip())
        finish_point = geocode_us_location(finish.strip())
        logger.info("Route endpoints resolved")
        logger.info("Requesting driving route")
        route = get_driving_route(start_point, finish_point)
        logger.info("Driving route received: distance_miles=%.2f", route["distance_miles"])
        logger.info("Loading fuel station data")
        stations = load_fuel_stations(
            settings.FUEL_PRICE_CSV,
            settings.GEOCODED_FUEL_PRICE_JSON,
        )
        logger.info("Fuel station data loaded: count=%s", len(stations))
        logger.info("Calculating fuel-stop plan")
        plan = optimize_fuel_stops(
            route_geometry=route["geometry"],
            total_distance_miles=route["distance_miles"],
            stations=stations,
            max_range_miles=settings.MAX_RANGE_MILES,
            mpg=settings.FUEL_EFFICIENCY_MPG,
            corridor_miles=settings.STATION_CORRIDOR_MILES,
        )
        logger.info(
            "Route planning completed: selected_stops=%s estimated_cost_usd=%.2f",
            len(plan["selected_stops"]),
            plan["estimated_total_fuel_cost_usd"],
        )
        return Response({
            "start": start_point,
            "finish": finish_point,
            "route": {
                "distance_miles": round(route["distance_miles"], 2),
                "duration_minutes": round(route["duration_minutes"], 1),
                "geometry": route["geometry"],
            },
            "vehicle": {
                "maximum_range_miles": settings.MAX_RANGE_MILES,
                "fuel_efficiency_mpg": settings.FUEL_EFFICIENCY_MPG,
            },
            "fuel_plan": plan,
            "map": {
                "provider": "OpenStreetMap",
                "attribution": "© OpenStreetMap contributors",
                "route_geometry_format": "GeoJSON LineString [longitude, latitude]",
            },
            "assumptions": [
                "The route is driven in the order returned by OSRM.",
                "Fuel prices are taken from the supplied CSV and are not live prices.",
                "Station coordinates are stored in a separate generated file; the original source CSV is not modified.",
                "The optimizer assumes the vehicle starts with a full tank; cost includes fuel consumed on the entire journey, priced using selected station prices.",
                "Stations outside the configured route corridor are ignored.",
            ],
        })
    except ValueError as exc:
        logger.warning("Route planning could not be completed: error_type=%s", type(exc).__name__)
        return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except Exception as exc:
        logger.error("Route planning failed: error_type=%s", type(exc).__name__)
        return Response(
            {"error": "Unable to calculate route right now.", "detail": str(exc)},
            status=status.HTTP_502_BAD_GATEWAY,
        )
