import logging
import time


logger = logging.getLogger("config.request")


class RequestLoggingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started_at = time.monotonic()
        logger.info("Request started: %s %s", request.method, request.path)
        try:
            response = self.get_response(request)
        except Exception as exc:
            elapsed_ms = (time.monotonic() - started_at) * 1000
            logger.error(
                "Request failed: %s %s error_type=%s after %.1f ms",
                request.method,
                request.path,
                type(exc).__name__,
                elapsed_ms,
            )
            raise

        elapsed_ms = (time.monotonic() - started_at) * 1000
        logger.info(
            "Request completed: %s %s status=%s duration_ms=%.1f",
            request.method,
            request.path,
            response.status_code,
            elapsed_ms,
        )
        return response
