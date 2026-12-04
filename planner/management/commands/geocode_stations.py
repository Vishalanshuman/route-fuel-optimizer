import csv
import hashlib
import json
import logging
import time
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


logger = logging.getLogger(__name__)
POLL_TIMEOUT = (10, 30)
MAX_RETRY_DELAY_SECONDS = 60


def _query_for_row(row):
    parts = [
        row.get("Truckstop Name", ""),
        row.get("Address", ""),
        row.get("City", ""),
        row.get("State", ""),
        "USA",
    ]
    return ", ".join(part for part in parts if part and part.strip())


class Command(BaseCommand):
    help = (
        "Geocode the supplied fuel station addresses in Geoapify batches; "
        "writes a separate CSV and never edits the source."
    )

    def add_arguments(self, parser):
        parser.add_argument("--poll-seconds", type=int, default=8)
        parser.add_argument("--timeout-minutes", type=int, default=30)

    def handle(self, *args, **opts):
        logger.info("Station geocoding command started")
        key = settings.GEOAPIFY_API_KEY
        if not key:
            raise CommandError(
                "Set GEOAPIFY_API_KEY in your .env file. "
                "Create a key at https://myprojects.geoapify.com/"
            )

        poll_seconds = opts["poll_seconds"]
        timeout_minutes = opts["timeout_minutes"]
        if poll_seconds < 1:
            raise CommandError("--poll-seconds must be at least 1.")
        if timeout_minutes < 1:
            raise CommandError("--timeout-minutes must be at least 1.")

        source = Path(settings.FUEL_PRICE_CSV)
        output = Path(settings.GEOCODED_FUEL_PRICE_CSV)
        checkpoint_path = output.with_suffix(output.suffix + ".progress.json")
        if not source.exists():
            raise CommandError(f"Source CSV not found: {source}")

        with source.open("r", encoding="utf-8-sig", newline="") as source_file:
            reader = csv.DictReader(source_file)
            rows = list(reader)
            fields = reader.fieldnames or []
        logger.info("Loaded source station rows: count=%s", len(rows))

        required = ["Truckstop Name", "Address", "City", "State", "Retail Price"]
        missing = [field for field in required if field not in fields]
        if missing:
            raise CommandError("Missing required source columns: " + ", ".join(missing))

        query_to_rows = {}
        for index, row in enumerate(rows):
            query_to_rows.setdefault(_query_for_row(row), []).append(index)
        queries = list(query_to_rows)
        self.stdout.write(f"{len(rows)} source rows; {len(queries)} unique address queries.")
        logger.info("Prepared unique station queries: count=%s", len(queries))

        batch_size = 1000
        batch_count = (len(queries) + batch_size - 1) // batch_size
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        checkpoint = self._load_checkpoint(
            checkpoint_path, source_hash, len(queries), batch_size
        )
        results = checkpoint["results"]
        next_batch = checkpoint["next_batch"]
        current_job = checkpoint["current_job"]
        if next_batch > batch_count:
            raise CommandError(f"Geocoding progress file {checkpoint_path} is invalid.")

        for batch_index in range(next_batch, batch_count):
            batch_number = batch_index + 1
            batch = queries[batch_index * batch_size : (batch_index + 1) * batch_size]
            if current_job is not None:
                job_id = current_job["id"]
                self.stdout.write(
                    f"Resuming Geoapify job {job_id} for batch {batch_number}."
                )
                logger.info(
                    "Resuming station geocoding batch: number=%s job_id=%s",
                    batch_number,
                    job_id,
                )
            else:
                logger.info(
                    "Submitting station geocoding batch %s: count=%s",
                    batch_number,
                    len(batch),
                )
                self.stdout.write(
                    f"Submitting batch {batch_number}: {len(batch)} addresses..."
                )
                job_id = self._submit_batch(batch, key)
                current_job = {"id": job_id, "batch_number": batch_number}
                checkpoint["current_job"] = current_job
                self._save_checkpoint(checkpoint_path, checkpoint)
                self.stdout.write(
                    f"Geoapify job ID for batch {batch_number}: {job_id}"
                )

            payload = self._poll_batch(
                job_id, key, poll_seconds, timeout_minutes, checkpoint_path
            )
            for item in payload:
                query = (item.get("query") or {}).get("text", "")
                if item.get("lat") is not None and item.get("lon") is not None:
                    results[query] = {
                        "lat": item["lat"],
                        "lon": item["lon"],
                        "status": "matched",
                        "match": item.get("formatted", ""),
                        "confidence": (item.get("rank") or {}).get("confidence", ""),
                    }
                else:
                    results[query] = {
                        "lat": "",
                        "lon": "",
                        "status": "not_found",
                        "match": "",
                        "confidence": "",
                    }

            checkpoint["results"] = results
            checkpoint["next_batch"] = batch_index + 1
            checkpoint["current_job"] = None
            self._save_checkpoint(checkpoint_path, checkpoint)
            current_job = None
            self.stdout.write(f"Completed batch {batch_number}.")
            logger.info(
                "Station geocoding batch completed: number=%s results=%s",
                batch_number,
                len(payload),
            )

        matched = self._write_output(output, rows, fields, results)
        checkpoint_path.unlink(missing_ok=True)
        self.stdout.write(
            self.style.SUCCESS(
                f"Wrote {output} — {matched}/{len(rows)} rows geocoded. "
                "Original CSV was not changed."
            )
        )
        self.stdout.write(
            "Review Geocode Match/Confidence for low-quality or ambiguous "
            "station matches before relying on route results."
        )
        logger.info(
            "Station geocoding command completed: matched=%s total=%s output=%s",
            matched,
            len(rows),
            output,
        )

    def _submit_batch(self, batch, key):
        try:
            response = requests.post(
                settings.GEOAPIFY_BATCH_URL,
                params={"apiKey": key, "filter": "countrycode:us"},
                json=batch,
                timeout=POLL_TIMEOUT,
            )
            response.raise_for_status()
            job = response.json()
        except (requests.RequestException, ValueError) as exc:
            logger.error(
                "Could not submit station geocoding batch: error_type=%s",
                type(exc).__name__,
            )
            raise CommandError(
                "Could not submit Geoapify batch. Check network connectivity and "
                "the API key, then retry."
            ) from exc

        job_id = job.get("id") if isinstance(job, dict) else None
        if not job_id:
            raise CommandError("Geoapify did not return a batch job ID.")
        logger.info("Station geocoding batch submitted: job_id=%s", job_id)
        return str(job_id)

    def _poll_batch(self, job_id, key, poll_seconds, timeout_minutes, checkpoint_path):
        deadline = time.monotonic() + timeout_minutes * 60
        consecutive_failures = 0
        next_progress_log = time.monotonic() + 60

        while time.monotonic() < deadline:
            try:
                response = requests.get(
                    settings.GEOAPIFY_BATCH_URL,
                    params={"id": job_id, "apiKey": key, "format": "json"},
                    timeout=POLL_TIMEOUT,
                )
            except (requests.ConnectionError, requests.Timeout) as exc:
                consecutive_failures += 1
                delay = min(
                    poll_seconds * 2 ** min(consecutive_failures - 1, 4),
                    MAX_RETRY_DELAY_SECONDS,
                )
                logger.warning(
                    "Batch poll connection failed; retrying: job_id=%s "
                    "attempt=%s error_type=%s retry_in_seconds=%s",
                    job_id,
                    consecutive_failures,
                    type(exc).__name__,
                    delay,
                )
                self.stderr.write(
                    f"Could not reach Geoapify while polling job {job_id}; "
                    f"retrying in {delay}s."
                )
                time.sleep(min(delay, max(0, deadline - time.monotonic())))
                continue
            except requests.RequestException as exc:
                logger.error(
                    "Batch polling failed: job_id=%s error_type=%s",
                    job_id,
                    type(exc).__name__,
                )
                raise CommandError(
                    f"Could not poll Geoapify job {job_id}; progress is saved in "
                    f"{checkpoint_path}. Rerun the command to resume."
                ) from exc

            if response.status_code == 202:
                consecutive_failures = 0
                self._log_poll_progress(job_id, next_progress_log)
                if time.monotonic() >= next_progress_log:
                    next_progress_log = time.monotonic() + 60
                time.sleep(min(poll_seconds, max(0, deadline - time.monotonic())))
                continue

            if response.status_code == 429 or response.status_code >= 500:
                consecutive_failures += 1
                delay = min(
                    poll_seconds * 2 ** min(consecutive_failures - 1, 4),
                    MAX_RETRY_DELAY_SECONDS,
                )
                logger.warning(
                    "Geoapify poll returned retryable HTTP status: "
                    "job_id=%s status=%s retry_in_seconds=%s",
                    job_id,
                    response.status_code,
                    delay,
                )
                time.sleep(min(delay, max(0, deadline - time.monotonic())))
                continue

            try:
                response.raise_for_status()
                body = response.json()
            except (requests.RequestException, ValueError) as exc:
                logger.error(
                    "Could not read Geoapify batch response: job_id=%s error_type=%s",
                    job_id,
                    type(exc).__name__,
                )
                raise CommandError(
                    f"Could not read the response for Geoapify job {job_id}; "
                    f"progress is saved in {checkpoint_path}. Rerun the command "
                    "to resume."
                ) from exc

            if isinstance(body, dict) and body.get("status") in {
                "pending",
                "running",
                "processing",
            }:
                consecutive_failures = 0
                self._log_poll_progress(job_id, next_progress_log)
                if time.monotonic() >= next_progress_log:
                    next_progress_log = time.monotonic() + 60
                time.sleep(min(poll_seconds, max(0, deadline - time.monotonic())))
                continue
            if isinstance(body, list):
                return body
            if isinstance(body, dict) and body.get("results") is not None:
                return body["results"]
            if isinstance(body, dict) and body.get("status") in {"failed", "error"}:
                raise CommandError(
                    f"Geoapify job {job_id} failed. Check the Geoapify dashboard "
                    "before retrying."
                )
            raise CommandError(
                f"Geoapify returned an unexpected response for job {job_id}; "
                f"progress is saved in {checkpoint_path}."
            )

        raise CommandError(
            f"Timed out waiting for Geoapify job {job_id}. Progress is saved in "
            f"{checkpoint_path}; rerun the command to resume without submitting "
            "this batch again."
        )

    @staticmethod
    def _log_poll_progress(job_id, next_progress_log):
        if time.monotonic() >= next_progress_log:
            logger.info("Geoapify batch is still processing: job_id=%s", job_id)

    @staticmethod
    def _load_checkpoint(path, source_hash, query_count, batch_size):
        if not path.exists():
            return {
                "source_hash": source_hash,
                "query_count": query_count,
                "batch_size": batch_size,
                "results": {},
                "next_batch": 0,
                "current_job": None,
            }

        try:
            checkpoint = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CommandError(
                f"Could not read geocoding progress file {path}. "
                "Preserve or inspect it before removing it."
            ) from exc

        if (
            checkpoint.get("source_hash") != source_hash
            or checkpoint.get("query_count") != query_count
            or checkpoint.get("batch_size") != batch_size
        ):
            raise CommandError(
                f"Geocoding progress file {path} does not match the current "
                "source CSV. Preserve it and resolve the mismatch before retrying."
            )
        if (
            not isinstance(checkpoint.get("results"), dict)
            or not isinstance(checkpoint.get("next_batch"), int)
            or checkpoint["next_batch"] < 0
        ):
            raise CommandError(f"Geocoding progress file {path} is invalid.")

        current_job = checkpoint.get("current_job")
        if current_job is not None and (
            not isinstance(current_job, dict)
            or not isinstance(current_job.get("id"), str)
            or not isinstance(current_job.get("batch_number"), int)
            or current_job["batch_number"] != checkpoint["next_batch"] + 1
        ):
            raise CommandError(f"Geocoding progress file {path} is invalid.")
        return checkpoint

    @staticmethod
    def _save_checkpoint(path, checkpoint):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = path.with_suffix(path.suffix + ".tmp")
        temporary_path.write_text(
            json.dumps(checkpoint, ensure_ascii=True),
            encoding="utf-8",
        )
        temporary_path.replace(path)

    @staticmethod
    def _write_output(output, rows, fields, results):
        output.parent.mkdir(parents=True, exist_ok=True)
        output_fields = fields + [
            "Latitude",
            "Longitude",
            "Geocode Status",
            "Geocode Match",
            "Geocode Confidence",
        ]
        matched = 0
        temporary_output = output.with_suffix(output.suffix + ".tmp")
        with temporary_output.open("w", encoding="utf-8-sig", newline="") as output_file:
            writer = csv.DictWriter(output_file, fieldnames=output_fields)
            writer.writeheader()
            for row in rows:
                geo = results.get(_query_for_row(row), {})
                output_row = dict(row)
                output_row.update(
                    {
                        "Latitude": geo.get("lat", ""),
                        "Longitude": geo.get("lon", ""),
                        "Geocode Status": geo.get("status", "not_found"),
                        "Geocode Match": geo.get("match", ""),
                        "Geocode Confidence": geo.get("confidence", ""),
                    }
                )
                if geo.get("status") == "matched":
                    matched += 1
                writer.writerow(output_row)
        temporary_output.replace(output)
        return matched
