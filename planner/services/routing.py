import logging
import time

import requests
from django.conf import settings
from django.core.cache import cache
from .geocoding import ExternalServiceError

logger = logging.getLogger(__name__)

METERS_PER_MILE = 1609.344

def get_driving_route(start: dict, finish: dict) -> dict:
    """One OSRM route call. OSRM coordinates are longitude,latitude."""
    key = (
        f"route:{start['longitude']:.5f},{start['latitude']:.5f}:"
        f"{finish['longitude']:.5f},{finish['latitude']:.5f}"
    )
    cached = cache.get(key)
    if cached:
        logger.info("Driving-route cache hit")
        return cached

    started_at = time.monotonic()
    logger.info("Driving-route cache miss; requesting OSRM route")
    coordinates = (
        f"{start['longitude']},{start['latitude']};"
        f"{finish['longitude']},{finish['latitude']}"
    )
    url = f"{settings.OSRM_URL.rstrip('/')}/route/v1/driving/{coordinates}"
    params = {"overview": "full", "geometries": "geojson", "steps": "false"}
    try:
        response = requests.get(url, params=params, timeout=25)
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        logger.error("Driving-route request failed: error_type=%s", type(exc).__name__)
        raise ExternalServiceError(f"Routing service error: {exc}") from exc

    if payload.get("code") != "Ok" or not payload.get("routes"):
        logger.warning("Routing service returned no usable driving route")
        raise ValueError("A driving route could not be found between these locations.")

    best = payload["routes"][0]
    result = {
        "distance_miles": best["distance"] / METERS_PER_MILE,
        "duration_minutes": best["duration"] / 60,
        "geometry": best["geometry"],
    }
    cache.set(key, result, settings.CACHE_TIMEOUT)
    logger.info(
        "Driving route cached: distance_miles=%.2f duration_ms=%.1f",
        result["distance_miles"],
        (time.monotonic() - started_at) * 1000,
    )
    return result
