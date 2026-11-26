"""Shared async HTTP transport for REST/JSON based ERP adapters.

Responsibilities: connection reuse, timeouts, bounded retry with exponential
backoff for transient failures and mapping of generic HTTP status codes to the
standard ERP exceptions. Provider-specific error bodies are handled by the
adapter itself.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .exceptions import (
    ERPAuthenticationError,
    ERPConnectionError,
    ERPError,
    ERPNotFoundError,
    ERPRateLimitError,
    ERPResponseError,
    ERPValidationError,
)

logger = logging.getLogger(__name__)

TRANSIENT_STATUS = frozenset({429, 502, 503, 504})
MAX_RETRY_AFTER = 30.0


class ERPHttpClient:
    def __init__(
        self,
        provider: str,
        *,
        timeout: float = 30.0,
        max_retries: int = 3,
        backoff: float = 0.5,
        headers: dict[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.provider = provider
        self.max_retries = max(0, max_retries)
        self.backoff = backoff
        self._timeout = timeout
        self._headers = headers or {}
        self._client = client
        self._owns_client = client is None
        self._lock = asyncio.Lock()

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            async with self._lock:
                if self._client is None:
                    self._client = httpx.AsyncClient(
                        timeout=httpx.Timeout(self._timeout, connect=10.0),
                        headers=self._headers,
                    )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
        self._client = None

    async def send(
        self,
        method: str,
        url: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Send a request retrying transient failures. HTTP error statuses are NOT raised."""
        client = await self._get_client()
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                response = await client.request(method, url, json=json, params=params, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt >= self.max_retries:
                    break
                delay = self.backoff * (2**attempt)
                logger.warning("[%s] transport error (%s); retry %d in %.1fs", self.provider, exc, attempt + 1, delay)
                await asyncio.sleep(delay)
                continue

            if response.status_code in TRANSIENT_STATUS and attempt < self.max_retries:
                delay = self._retry_delay(response, attempt)
                logger.warning(
                    "[%s] HTTP %s; retry %d in %.1fs", self.provider, response.status_code, attempt + 1, delay
                )
                await asyncio.sleep(delay)
                continue

            return response

        raise ERPConnectionError(
            f"Request failed after {self.max_retries + 1} attempts: {last_error!r}",
            provider=self.provider,
        ) from last_error

    def _retry_delay(self, response: httpx.Response, attempt: int) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return min(float(retry_after), MAX_RETRY_AFTER)
            except ValueError:
                pass
        return self.backoff * (2**attempt)

    @staticmethod
    def parse_json(response: httpx.Response, provider: str) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            raise ERPResponseError(
                "Response is not valid JSON",
                provider=provider,
                status_code=response.status_code,
                payload=response.text[:500],
            ) from exc

    def raise_for_status(self, response: httpx.Response) -> None:
        """Map a generic HTTP error status to a standard ERP exception."""
        status = response.status_code
        if status < 400:
            return
        text = response.text[:500]
        kwargs: dict[str, Any] = {"provider": self.provider, "status_code": status, "payload": text}
        error: ERPError
        if status in (401, 403):
            error = ERPAuthenticationError("Authentication failed", **kwargs)
        elif status == 404:
            error = ERPNotFoundError("Resource not found", **kwargs)
        elif status == 429:
            retry_after = response.headers.get("Retry-After")
            error = ERPRateLimitError(
                "Rate limit exceeded",
                retry_after=float(retry_after) if retry_after and retry_after.isdigit() else None,
                **kwargs,
            )
        elif status in (400, 409, 422):
            error = ERPValidationError(f"Request rejected: {text}", **kwargs)
        elif status >= 500:
            error = ERPConnectionError(f"ERP server error: {text}", **kwargs)
        else:
            error = ERPResponseError(f"Unexpected HTTP status: {text}", **kwargs)
        raise error
