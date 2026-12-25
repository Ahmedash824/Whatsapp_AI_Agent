"""Retry helper for outbound HTTP calls (429 / 5xx / network errors)."""
import asyncio
import logging
import random
from collections.abc import Awaitable, Callable

import httpx

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


def _retry_after(response: httpx.Response | None) -> int | None:
    """Seconds the server asked us to wait: Retry-After header, or Telegram's JSON equivalent."""
    if response is None:
        return None
    header = response.headers.get('retry-after', '')
    if header.isdigit():
        return int(header)
    try:
        return int(response.json()['parameters']['retry_after'])
    except (ValueError, KeyError, TypeError):
        return None


async def request_with_retry(send: Callable[[], Awaitable[httpx.Response]], *, attempts: int, what: str,
                             base_delay: float = 1.0) -> httpx.Response:
    """Call send() until it returns a non-retryable response or attempts run out.

    Returns the last response (the caller decides how to treat its status); re-raises the last
    network error if every attempt failed at the transport level.
    """
    last_exc: Exception | None = None
    for attempt in range(1, max(attempts, 1) + 1):
        try:
            response = await send()
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            last_exc, response = exc, None
            logger.warning('%s: network error on attempt %d/%d: %s', what, attempt, attempts, type(exc).__name__)
        else:
            if response.status_code not in RETRYABLE_STATUS:
                return response
            logger.warning('%s: HTTP %d on attempt %d/%d', what, response.status_code, attempt, attempts)
        if attempt < attempts:
            delay = base_delay * 2 ** (attempt - 1)
            retry_after = _retry_after(response)
            if retry_after is not None:
                delay = min(retry_after, 30)
            await asyncio.sleep(delay + random.uniform(0, delay / 4))
    if response is not None:
        return response
    assert last_exc is not None
    raise last_exc
