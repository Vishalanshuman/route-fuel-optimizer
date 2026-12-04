import csv
import hashlib
import json
import os
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests
from django.core.management import call_command
from django.test import SimpleTestCase
from django.test import override_settings
from .services.fuel import (
    haversine_miles,
    load_fuel_stations,
    optimize_fuel_stops,
)

class FuelAlgorithmTests(SimpleTestCase):
    def test_haversine_same_point_is_zero(self):
        self.assertAlmostEqual(haversine_miles(40,-73,40,-73),0.0)

    def test_optimizer_selects_feasible_path(self):
        geometry={'type':'LineString','coordinates':[[-80,35],[-76,35]]}
        stations=[{'id':'1','name':'Origin','latitude':35,'longitude':-80,'price_per_gallon':3.2,'address':'','city':'','state':''},
                  {'id':'2','name':'Middle','latitude':35,'longitude':-78,'price_per_gallon':3.0,'address':'','city':'','state':''}]
        result=optimize_fuel_stops(geometry,227,stations,500,10,15)
        self.assertGreater(result['total_fuel_gallons'],0)
        self.assertGreater(result['estimated_total_fuel_cost_usd'],0)

    def test_optimizer_keeps_stations_inside_the_route_corridor_bounds(self):
        geometry = {"type": "LineString", "coordinates": [[-80, 35], [-76, 35]]}
        stations = [
            {"id": "origin", "name": "Origin", "latitude": 35, "longitude": -80, "price_per_gallon": 3.5, "address": "", "city": "", "state": ""},
            {"id": "near", "name": "Near route", "latitude": 35.2, "longitude": -78, "price_per_gallon": 3.0, "address": "", "city": "", "state": ""},
            {"id": "far", "name": "Far from route", "latitude": 36, "longitude": -78, "price_per_gallon": 1.0, "address": "", "city": "", "state": ""},
        ]

        result = optimize_fuel_stops(
            geometry,
            227,
            stations,
            max_range_miles=150,
            mpg=10,
            corridor_miles=15,
        )

        self.assertEqual(
            [stop["opis_truckstop_id"] for stop in result["selected_stops"]],
            ["near"],
        )


class FuelStationLoadingTests(SimpleTestCase):
    def test_station_cache_refreshes_when_geocoding_json_changes(self):
        with TemporaryDirectory() as directory:
            csv_path = Path(directory) / "stations.csv"
            csv_path.write_text(
                "OPIS Truckstop ID,Truckstop Name,Address,City,State,Retail Price\n"
                "1,Station,123 Main St,Springfield,IL,3.50\n",
                encoding="utf-8",
            )
            json_path = Path(directory) / "geocoding.json"
            query = "Station, 123 Main St, Springfield, IL, USA"

            def save_coordinates(latitude):
                json_path.write_text(
                    json.dumps(
                        {
                            "results": {
                                query: {
                                    "lat": latitude,
                                    "lon": -90,
                                    "status": "matched",
                                }
                            }
                        }
                    ),
                    encoding="utf-8",
                )

            save_coordinates(40)
            first = load_fuel_stations(csv_path, json_path)
            previous_stat = json_path.stat()
            save_coordinates(41)
            os.utime(
                json_path,
                ns=(previous_stat.st_atime_ns, previous_stat.st_mtime_ns + 1_000_000_000),
            )
            refreshed = load_fuel_stations(csv_path, json_path)

        self.assertEqual(first[0]["latitude"], 40)
        self.assertEqual(refreshed[0]["latitude"], 41)


class RequestLoggingTests(SimpleTestCase):
    def test_request_start_and_completion_are_logged(self):
        with self.assertLogs("config.request", level="INFO") as logs:
            response = self.client.get("/health/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(any("Request started: GET /health/" in message for message in logs.output))
        self.assertTrue(any("Request completed: GET /health/ status=200" in message for message in logs.output))


class PlanRouteUrlTests(SimpleTestCase):
    def test_post_without_trailing_slash_reaches_plan_view(self):
        response = self.client.post(
            "/api/v1/plan",
            data="{}",
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "start_location is required."})

    def test_plan_route_loads_station_coordinates_from_checkpoint_json(self):
        with TemporaryDirectory() as directory:
            source_csv = Path(directory) / "fuel-prices.csv"
            source_csv.write_text(
                "OPIS Truckstop ID,Truckstop Name,Address,City,State,Retail Price\n"
                "1,Origin Station,123 Main St,Springfield,IL,3.50\n",
                encoding="utf-8",
            )
            geocoding_json = Path(directory) / "fuel-prices-geocoded.csv.progress.json"
            geocoding_json.write_text(
                json.dumps(
                    {
                        "results": {
                            "Origin Station, 123 Main St, Springfield, IL, USA": {
                                "lat": 40,
                                "lon": -90,
                                "status": "matched",
                                "match": "123 Main St, Springfield, IL",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            with (
                override_settings(
                    FUEL_PRICE_CSV=source_csv,
                    GEOCODED_FUEL_PRICE_JSON=geocoding_json,
                ),
                patch(
                    "planner.views.geocode_us_location",
                    return_value={
                        "label": "Springfield, IL",
                        "latitude": 40,
                        "longitude": -90,
                    },
                ),
                patch(
                    "planner.views.get_driving_route",
                    return_value={
                        "distance_miles": 10,
                        "duration_minutes": 15,
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [[-90, 40], [-89.8, 40]],
                        },
                    },
                ),
            ):
                response = self.client.post(
                    "/api/v1/plan",
                    data={
                        "start_location": "Springfield, IL",
                        "finish_location": "Springfield, IL",
                    },
                    content_type="application/json",
                )

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["fuel_plan"]["geocoded_station_count"], 1)


class GeocodeStationsCommandTests(SimpleTestCase):
    source_csv = (
        "Truckstop Name,Address,City,State,Retail Price\n"
        "Station,123 Main St,Springfield,IL,3.50\n"
    )
    geocode_result = [
        {
            "query": {"text": "Station, 123 Main St, Springfield, IL, USA"},
            "lat": 39.8,
            "lon": -89.6,
            "formatted": "123 Main St, Springfield, IL",
            "rank": {"confidence": 0.9},
        }
    ]

    def _write_source(self, directory):
        source = Path(directory) / "stations.csv"
        source.write_text(self.source_csv, encoding="utf-8")
        return source

    def _settings_for_files(self, source, output):
        return override_settings(
            FUEL_PRICE_CSV=source,
            GEOCODED_FUEL_PRICE_CSV=output,
            GEOAPIFY_API_KEY="test-key",
        )

    @staticmethod
    def _api_response(status_code, payload):
        response = Mock(status_code=status_code)
        response.json.return_value = payload
        response.raise_for_status.return_value = None
        return response

    def test_transient_poll_connection_error_retries_and_completes(self):
        with TemporaryDirectory() as directory:
            source = self._write_source(directory)
            output = Path(directory) / "geocoded.csv"
            stdout = StringIO()
            stderr = StringIO()
            with self._settings_for_files(source, output):
                with (
                    patch(
                        "planner.management.commands.geocode_stations.requests.post",
                        return_value=self._api_response(200, {"id": "sample-job"}),
                    ) as post,
                    patch(
                        "planner.management.commands.geocode_stations.requests.get",
                        side_effect=[
                            requests.ConnectionError("temporary network issue"),
                            self._api_response(200, self.geocode_result),
                        ],
                    ) as get,
                    patch("planner.management.commands.geocode_stations.time.sleep"),
                ):
                    call_command(
                        "geocode_stations",
                        poll_seconds=1,
                        timeout_minutes=1,
                        stdout=stdout,
                        stderr=stderr,
                    )

            self.assertEqual(post.call_count, 1)
            self.assertEqual(get.call_count, 2)
            self.assertIn("Geoapify job ID for batch 1: sample-job", stdout.getvalue())
            self.assertIn("Could not reach Geoapify", stderr.getvalue())
            checkpoint_path = Path(str(output) + ".progress.json")
            self.assertTrue(checkpoint_path.exists())
            checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            self.assertEqual(checkpoint["results"][self.geocode_result[0]["query"]["text"]]["status"], "matched")
            with output.open(encoding="utf-8-sig", newline="") as output_file:
                row = next(csv.DictReader(output_file))
            self.assertEqual(row["Geocode Status"], "matched")

    def test_saved_job_resumes_without_submitting_duplicate_batch(self):
        with TemporaryDirectory() as directory:
            source = self._write_source(directory)
            output = Path(directory) / "geocoded.csv"
            checkpoint_path = Path(str(output) + ".progress.json")
            checkpoint_path.write_text(
                json.dumps(
                    {
                        "source_hash": hashlib.sha256(source.read_bytes()).hexdigest(),
                        "query_count": 1,
                        "batch_size": 1000,
                        "results": {},
                        "next_batch": 0,
                        "current_job": {"id": "saved-job", "batch_number": 1},
                    }
                ),
                encoding="utf-8",
            )
            stdout = StringIO()
            with self._settings_for_files(source, output):
                with (
                    patch(
                        "planner.management.commands.geocode_stations.requests.post"
                    ) as post,
                    patch(
                        "planner.management.commands.geocode_stations.requests.get",
                        return_value=self._api_response(200, self.geocode_result),
                    ),
                ):
                    call_command(
                        "geocode_stations",
                        poll_seconds=1,
                        timeout_minutes=1,
                        stdout=stdout,
                        stderr=StringIO(),
                    )

            post.assert_not_called()
            self.assertIn("Resuming Geoapify job saved-job", stdout.getvalue())
            self.assertTrue(checkpoint_path.exists())
            checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            self.assertEqual(checkpoint["results"][self.geocode_result[0]["query"]["text"]]["status"], "matched")
