# Route & Fuel Optimizer — updated Django project

This project keeps the assessment's original `fuel-prices-for-be-assessment.csv` unchanged. It geocodes station addresses into a separate generated CSV, then uses the coordinates to identify stations near an OSRM driving route.

## Features
- Django REST Framework API and Leaflet demo page.
- User-entered US start/destination geocoding (Geoapify when configured; Nominatim fallback).
- One OSRM driving-route request for uncached route pairs.
- Geoapify batch geocoding command for the source station addresses (up to 1,000 per batch).
- Separate generated `data/fuel-prices-geocoded.csv`; source file is never overwritten.
- Dynamic-programming fuel-stop selection using 500-mile range and 10 MPG defaults.

## Prerequisites
1. Windows 10/11 or macOS/Linux.
2. Python 3.11 or newer (Python 3.12 recommended).
3. Internet connection.
4. Geoapify account/API key to geocode the station dataset. The project can start without it, but the bulk station geocoding command requires it.
5. The original assessment CSV in `data/fuel-prices-for-be-assessment.csv` (included in this ZIP).

## Get your API key (Geoapify)
1. Open https://myprojects.geoapify.com/ and create a free account.
2. Create a project (if prompted) and copy its API key.
3. Put it in `.env` as `GEOAPIFY_API_KEY=your_key`.
4. Free tier currently lists 3,000 credits/day and up to 5 requests/second; a basic geocoding request is generally 1 credit. Batch API supports up to 1,000 addresses per job. The complete 8,151-row source may therefore need more than one quota day depending on deduplication and batch pricing. Check current account quota/pricing before running.

## Setup — Windows PowerShell
```powershell
cd route_fuel_optimizer
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```
Paste your Geoapify key into `.env`, save, then run:
```powershell
python manage.py check
python manage.py geocode_stations
python manage.py runserver
```
The geocoding command writes `data/fuel-prices-geocoded.csv` and stores its address-to-coordinate results in `data/fuel-prices-geocoded.csv.progress.json`. The API reads station prices and details from the original CSV and coordinates from this JSON file. The JSON is retained after geocoding so the API can continue to use it; if polling is interrupted or times out, rerun `python manage.py geocode_stations` to resume the saved job without submitting that batch again. The original source CSV is never modified.

Open the demo UI: http://127.0.0.1:8000/

## API endpoints
### Health
`GET http://127.0.0.1:8000/health/`

### Plan route
`POST http://127.0.0.1:8000/api/v1/plan/` (or `http://127.0.0.1:8000/api/v1/plan`)
Header: `Content-Type: application/json`
```json
{
  "start_location": "New York, NY, USA",
  "finish_location": "Miami, FL, USA"
}
```

## Third-party services and token URLs
| Service | Purpose | Token required? | URL |
|---|---|---:|---|
| Geoapify | Bulk station address geocoding and optional input geocoding | Yes | https://myprojects.geoapify.com/ |
| OSRM public demo | Driving route | No | https://router.project-osrm.org/ |
| OpenStreetMap tiles | Map display | No | https://www.openstreetmap.org/ |
| Leaflet | Browser map library | No | https://leafletjs.com/ |

OSRM public demo is a shared community service, not a production SLA. For a production or assessed deployment with guaranteed quota, configure a commercial routing provider separately. This project currently uses OSRM for routing, so there is no OSRM token to obtain.

## Important accuracy notes
- The CSV does not contain coordinates. Geocoding derives a best-match coordinate from station name/address/city/state; it is not guaranteed to be the exact driveway/entrance. Review `Geocode Match` and `Geocode Confidence` in the generated file.
- The CSV `Retail Price` is used as supplied. It is treated as a price per gallon for the cost estimate; confirm the assessment's intended unit/currency.
- Fuel prices are static and not live.
- The model assumes a full tank at the origin. Since starting fuel level is not provided, the nearest station within the corridor is used as a price proxy for the first leg.
- A route can fail to produce a feasible plan if geocoded stations are missing or too far from the route.
- Default corridor is 15 miles. Change `STATION_CORRIDOR_MILES` in `.env` if the assessment expects a different detour tolerance.

## Tests
```powershell
python manage.py test
```

## Application progress logs
The Django server and management commands write timestamped progress logs to the console. Logs cover incoming/completed requests, route-planning stages, geocoding and routing cache/provider activity, fuel-station loading and optimization, and bulk station-geocoding batches. Set `LOG_LEVEL=DEBUG`, `INFO`, `WARNING`, or `ERROR` in `.env` to adjust verbosity; the default is `INFO`. Location text and API keys are not included in application progress logs.

## Before sharing/submission
- Keep `.env` and API keys out of GitHub.
- Review generated coordinates and low-confidence matches.
- Add a production-grade routing provider if public OSRM is not acceptable.
- Add tests using representative routes and validate fuel-cost assumptions with the assessor.
