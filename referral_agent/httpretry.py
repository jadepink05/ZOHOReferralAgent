
"""HTTP retry utility for external API requests."""

import logging
import time

import requests

log = logging.getLogger("referral_agent.httpretry")

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def call(request_function, max_attempts=3, base_delay=1, max_delay=30):
    """
    Execute an HTTP request with exponential backoff.

    Retries:
    - Connection errors
    - Timeout errors
    - HTTP 429 (rate limit)
    - HTTP 5xx (temporary server errors)

    Returns the successful or final HTTP response.
    Raises network exceptions if all attempts fail.
    """

    for attempt in range(max_attempts):
        try:
            response = request_function()

            if response.status_code not in RETRYABLE_STATUS_CODES:
                return response

            if attempt == max_attempts - 1:
                log.error(
                    "HTTP request failed after %s attempts. Status: %s",
                    max_attempts,
                    response.status_code
                )
                return response

            retry_after = response.headers.get("Retry-After")

            try:
                delay = (
                    float(retry_after)
                    if retry_after
                    else base_delay * (2 ** attempt)
                )
            except (ValueError, TypeError):
                delay = base_delay * (2 ** attempt)

            delay = min(delay, max_delay)

            log.warning(
                "Retryable HTTP status %s. Attempt %s/%s. "
                "Retrying in %s seconds.",
                response.status_code,
                attempt + 1,
                max_attempts,
                delay
            )

            time.sleep(delay)

        except (requests.Timeout, requests.ConnectionError):
            if attempt == max_attempts - 1:
                log.exception(
                    "HTTP request failed after %s attempts.",
                    max_attempts
                )
                raise

            delay = min(
                base_delay * (2 ** attempt),
                max_delay
            )

            log.warning(
                "Network error on attempt %s/%s. "
                "Retrying in %s seconds.",
                attempt + 1,
                max_attempts,
                delay
            )

            time.sleep(delay)

    raise RuntimeError("HTTP retry loop ended unexpectedly")
