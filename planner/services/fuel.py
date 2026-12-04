import csv
import json
import logging
import math
from pathlib import Path

logger = logging.getLogger(__name__)
_station_data_cache: dict[tuple[str, int, int, str, int, int], list[dict]] = {}


def _get(row, *names):
    data = {str(k).strip().lower(): v for k, v in row.items()}
    for name in names:
        value = data.get(name.lower())
        if value is not None and str(value).strip() != "": return str(value).strip()
    return ""


def station_geocoding_query(row):
    parts = [
        row.get("Truckstop Name", ""),
        row.get("Address", ""),
        row.get("City", ""),
        row.get("State", ""),
        "USA",
    ]
    return ", ".join(part for part in parts if part and part.strip())


def load_fuel_stations(csv_path: Path, geocoding_json_path: Path) -> list[dict]:
    csv_path = Path(csv_path)
    geocoding_json_path = Path(geocoding_json_path)
    if not csv_path.exists():
        logger.error("Fuel station CSV is missing: %s", csv_path)
        raise ValueError(f"Fuel station CSV not found: {csv_path}")
    if not geocoding_json_path.exists():
        logger.error("Geocoding results JSON is missing: %s", geocoding_json_path)
        raise ValueError(f"Geocoding results JSON not found: {geocoding_json_path}")

    csv_stat = csv_path.stat()
    json_stat = geocoding_json_path.stat()
    cache_key = (
        str(csv_path),
        csv_stat.st_mtime_ns,
        csv_stat.st_size,
        str(geocoding_json_path),
        json_stat.st_mtime_ns,
        json_stat.st_size,
    )
    cached_stations = _station_data_cache.get(cache_key)
    if cached_stations is not None:
        return cached_stations

    stations = _read_fuel_stations(csv_path, geocoding_json_path)
    _station_data_cache.clear()
    _station_data_cache[cache_key] = stations
    return stations


def _read_fuel_stations(csv_path: Path, geocoding_json_path: Path) -> list[dict]:
    try:
        with geocoding_json_path.open("r", encoding="utf-8") as json_file:
            checkpoint = json.load(json_file)
    except (OSError, ValueError) as exc:
        logger.error("Could not read geocoding results JSON: %s", geocoding_json_path)
        raise ValueError(f"Could not read geocoding results JSON: {geocoding_json_path}") from exc

    geocoding_results = checkpoint.get("results") if isinstance(checkpoint, dict) else None
    if not isinstance(geocoding_results, dict):
        raise ValueError(
            f"Geocoding results JSON has no valid results mapping: {geocoding_json_path}"
        )

    logger.info("Reading fuel station data from %s", csv_path)
    logger.info("Reading geocoding coordinates from %s", geocoding_json_path)
    stations = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                geo = geocoding_results.get(station_geocoding_query(row))
                if not isinstance(geo, dict) or geo.get("status") != "matched":
                    continue
                lat = float(geo["lat"])
                lon = float(geo["lon"])
                price = float(
                    _get(row, "Retail Price", "price_per_gallon")
                    .replace("$", "")
                    .replace(",", "")
                )
                if not (-90 <= lat <= 90 and -180 <= lon <= 180 and price > 0):
                    continue
                stations.append({
                    "id": _get(row, "OPIS Truckstop ID", "station_id"),
                    "name": _get(row, "Truckstop Name", "station_name", "name") or "Fuel station",
                    "latitude": lat,
                    "longitude": lon,
                    "price_per_gallon": price,
                    "address": _get(row, "Address", "address"),
                    "city": _get(row, "City", "city"),
                    "state": _get(row, "State", "state"),
                    "formatted_address": geo.get("match", ""),
                })
            except (KeyError, TypeError, ValueError):
                continue
    if not stations:
        logger.error(
            "No valid geocoded fuel stations found in CSV=%s using JSON=%s",
            csv_path,
            geocoding_json_path,
        )
        raise ValueError(
            "No geocoded stations found in the results JSON. "
            "Run `python manage.py geocode_stations` and check geocoding coverage."
        )
    logger.info("Finished reading fuel stations: valid_count=%s", len(stations))
    return stations


def haversine_miles(lat1, lon1, lat2, lon2):
    r = 3958.7613
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _prepare_route_segments(coordinates, latitude_margin, longitude_margin):
    segments = []
    cumulative = 0.0
    for i in range(len(coordinates) - 1):
        lon1, lat1 = coordinates[i]
        lon2, lat2 = coordinates[i + 1]
        length = haversine_miles(lat1, lon1, lat2, lon2)
        if length <= 0:
            continue
        base_radians = math.radians((lat1 + lat2) / 3)
        segments.append(
            (
                lon1,
                lat1,
                lon2,
                lat2,
                length,
                cumulative,
                math.cos(base_radians),
                math.sin(base_radians),
                min(lat1, lat2) - latitude_margin,
                max(lat1, lat2) + latitude_margin,
                min(lon1, lon2) - longitude_margin,
                max(lon1, lon2) + longitude_margin,
            )
        )
        cumulative += length
    return segments


def _project_point_to_route(lat, lon, segments):
    best = None
    station_radians = math.radians(lat / 3)
    station_cos = math.cos(station_radians)
    station_sin = math.sin(station_radians)
    for (
        lon1,
        lat1,
        lon2,
        lat2,
        length,
        cumulative,
        base_cos,
        base_sin,
        min_latitude,
        max_latitude,
        min_longitude,
        max_longitude,
    ) in segments:
        if not min_latitude <= lat <= max_latitude:
            continue
        if not min_longitude <= lon <= max_longitude:
            continue
        mean_cos = base_cos * station_cos - base_sin * station_sin
        xs, ys = 69.172 * mean_cos, 69.0
        ax, ay = (lon1 - lon) * xs, (lat1 - lat) * ys
        bx, by = (lon2 - lon) * xs, (lat2 - lat) * ys
        vx, vy = bx - ax, by - ay
        denominator = vx * vx + vy * vy
        t = 0 if denominator == 0 else max(
            0, min(1, -(ax * vx + ay * vy) / denominator)
        )
        offset = math.hypot(ax + t * vx, ay + t * vy)
        candidate = (offset, cumulative + t * length)
        if best is None or candidate[0] < best[0]:
            best = candidate
    return (best[1], best[0]) if best else (0, float("inf"))

def optimize_fuel_stops(route_geometry,total_distance_miles,stations,max_range_miles=500,mpg=10,corridor_miles=15):
    logger.info(
        "Fuel-stop optimization started: distance_miles=%.2f stations=%s range_miles=%.2f corridor_miles=%.2f",
        total_distance_miles,
        len(stations),
        max_range_miles,
        corridor_miles,
    )
    if mpg<=0 or max_range_miles<=0: raise ValueError('MPG and maximum range must be positive.')
    coords=route_geometry.get('coordinates',[])
    if len(coords)<2: raise ValueError('Routing API returned insufficient route geometry.')
    route_latitudes = [coordinate[1] for coordinate in coords]
    route_longitudes = [coordinate[0] for coordinate in coords]
    latitude_margin = corridor_miles / 69.0
    min_latitude = max(-90.0, min(route_latitudes) - latitude_margin)
    max_latitude = min(90.0, max(route_latitudes) + latitude_margin)
    if len(coords) > 1:
        max_mean_latitude = max(
            abs((lat1 + lat2 + station_latitude) / 3)
            for (_, lat1), (_, lat2) in zip(coords, coords[1:])
            for station_latitude in (min_latitude, max_latitude)
        )
        min_longitude_scale = 69.172 * math.cos(math.radians(max_mean_latitude))
        longitude_margin = (
            corridor_miles / min_longitude_scale
            if min_longitude_scale > 0
            else float("inf")
        )
    else:
        longitude_margin = float("inf")
    min_longitude = min(route_longitudes) - longitude_margin
    max_longitude = max(route_longitudes) + longitude_margin
    route_segments = _prepare_route_segments(
        coords,
        latitude_margin,
        longitude_margin,
    )
    candidates=[]
    for st in stations:
        if not min_latitude <= st["latitude"] <= max_latitude:
            continue
        if not min_longitude <= st["longitude"] <= max_longitude:
            continue
        along,off=_project_point_to_route(
            st['latitude'], st['longitude'], route_segments
        )
        if off<=corridor_miles and 0.1<along<total_distance_miles-0.1:
            candidates.append({**st,'route_mile':along,'off_route_miles':off})
    candidates.sort(key=lambda x:(x['route_mile'],x['price_per_gallon']))
    logger.info("Found in-corridor route station candidates: count=%s", len(candidates))
    # Collapse near-identical positions but preserve the least expensive station.
    filtered=[]
    for st in candidates:
        if filtered and st['route_mile']-filtered[-1]['route_mile']<0.5:
            if st['price_per_gallon']<filtered[-1]['price_per_gallon']: filtered[-1]=st
        else: filtered.append(st)
    origin_lat,origin_lon=coords[0][1],coords[0][0]
    origin_candidates=[s for s in stations if haversine_miles(origin_lat,origin_lon,s['latitude'],s['longitude'])<=corridor_miles]
    if not origin_candidates: raise ValueError(f'No fuel station within {corridor_miles} miles of the route origin. The dataset may not cover this area.')
    origin=min(origin_candidates,key=lambda s:s['price_per_gallon'])
    nodes=[{'kind':'origin','route_mile':0.0,'price_per_gallon':origin['price_per_gallon'],'station':origin,'off_route_miles':haversine_miles(origin_lat,origin_lon,origin['latitude'],origin['longitude'])}]
    nodes += [{'kind':'station','route_mile':s['route_mile'],'price_per_gallon':s['price_per_gallon'],'station':s,'off_route_miles':s['off_route_miles']} for s in filtered]
    nodes.append({'kind':'destination','route_mile':total_distance_miles,'price_per_gallon':0,'station':None,'off_route_miles':0})
    n=len(nodes); dp=[float('inf')]*n; prev=[None]*n; dp[0]=0
    for i in range(1,n):
        for j in range(i):
            leg=nodes[i]['route_mile']-nodes[j]['route_mile']
            if leg<=max_range_miles and dp[j]<float('inf'):
                cost=dp[j]+(leg/mpg)*nodes[j]['price_per_gallon']
                if cost<dp[i]: dp[i]=cost; prev[i]=j
    dest=n-1
    if not math.isfinite(dp[dest]): raise ValueError(f'No feasible sequence of stations can cover this route with a {max_range_miles}-mile range. Increase corridor distance or check geocoding coverage.')
    path=[]; cur=dest
    while cur is not None: path.append(cur); cur=prev[cur]
    path.reverse(); selected=[]
    for idx in path[1:-1]:
        nd=nodes[idx]; st=nd['station']
        selected.append({'opis_truckstop_id':st['id'],'station_name':st['name'],'address':', '.join(x for x in [st['address'],st['city'],st['state']] if x),'latitude':st['latitude'],'longitude':st['longitude'],'price_per_gallon':round(st['price_per_gallon'],3),'route_distance_mile':round(nd['route_mile'],2),'distance_from_route_miles':round(nd['off_route_miles'],2)})
    result = {'selected_stops':selected,'total_fuel_gallons':round(total_distance_miles/mpg,2),'estimated_total_fuel_cost_usd':round(dp[dest],2),'fuel_cost_method':'Dynamic programming; each route leg is costed at the departure node station price.','stations_considered':len(filtered),'geocoded_station_count':len(stations),'note':'Estimate assumes a full tank at origin. The nearest in-corridor station is used as the origin fuel-price proxy; prices are from the supplied static CSV.'}
    logger.info(
        "Fuel-stop optimization completed: selected_stops=%s estimated_cost_usd=%.2f",
        len(selected),
        result["estimated_total_fuel_cost_usd"],
    )
    return result
