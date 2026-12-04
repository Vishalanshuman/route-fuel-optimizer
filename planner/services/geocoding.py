import logging
import time

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

class ExternalServiceError(Exception):
    pass

def geocode_us_location(query: str) -> dict:
    key = "route-geo:" + query.casefold().strip()
    cached = cache.get(key)
    if cached:
        logger.info("Geocoding cache hit")
        return cached
    provider = "Geoapify" if settings.GEOAPIFY_API_KEY else "Nominatim"
    started_at = time.monotonic()
    logger.info("Geocoding started: provider=%s", provider)
    try:
        if settings.GEOAPIFY_API_KEY:
            response = requests.get(
                "https://api.geoapify.com/v1/geocode/search",
                params={"text": query, "filter": "countrycode:us", "limit": 1, "apiKey": settings.GEOAPIFY_API_KEY}, timeout=20)
            response.raise_for_status(); features = response.json().get("features", [])
            if not features: raise ValueError(f"Could not find a US location for '{query}'.")
            feature = features[0]; props = feature.get("properties", {}); coords = feature.get("geometry", {}).get("coordinates", [])
            if len(coords) < 2 or props.get("country_code") != "us": raise ValueError(f"'{query}' did not resolve to a US location.")
            result = {"label": props.get("formatted", query), "latitude": float(coords[1]), "longitude": float(coords[0])}
        else:
            response = requests.get("https://nominatim.openstreetmap.org/search",
                params={"q": query, "format": "jsonv2", "countrycodes": "us", "limit": 1, "addressdetails": 1},
                headers={"User-Agent": "RouteFuelOptimizerAssessment/2.0 (local demo)"}, timeout=20)
            response.raise_for_status(); items = response.json()
            if not items: raise ValueError(f"Could not find a US location for '{query}'. Try 'City, State, USA'.")
            item = items[0]
            if item.get("address", {}).get("country_code", "").lower() != "us": raise ValueError(f"'{query}' does not appear to be in the USA.")
            result = {"label": item.get("display_name", query), "latitude": float(item["lat"]), "longitude": float(item["lon"])}
    except requests.RequestException as exc:
        logger.error("Geocoding request failed: provider=%s error_type=%s", provider, type(exc).__name__)
        raise ExternalServiceError(f"Geocoding service error: {exc}") from exc
    cache.set(key, result, settings.CACHE_TIMEOUT)
    logger.info(
        "Geocoding completed: provider=%s duration_ms=%.1f",
        provider,
        (time.monotonic() - started_at) * 1000,
    )
    return result
