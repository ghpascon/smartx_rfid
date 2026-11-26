"""Standard exceptions raised by every ERP adapter.

Adapters must translate provider-specific failures into these types so callers
never need to know how a given ERP reports errors.
"""

from __future__ import annotations

from typing import Any


class ERPError(Exception):
    """Base class for all ERP errors."""

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        status_code: int | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.provider = provider
        self.status_code = status_code
        self.payload = payload

    def __str__(self) -> str:
        prefix = f"[{self.provider}] " if self.provider else ""
        status = f" (HTTP {self.status_code})" if self.status_code else ""
        return f"{prefix}{self.message}{status}"


class ERPConfigurationError(ERPError):
    """Invalid manager configuration (unknown provider, malformed credentials...)."""


class ERPAuthenticationError(ERPError):
    """Credentials were rejected by the ERP."""


class ERPNotFoundError(ERPError):
    """The requested record does not exist."""


class ERPRateLimitError(ERPError):
    """The ERP throttled or blocked the request."""

    def __init__(self, message: str, *, retry_after: float | None = None, **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.retry_after = retry_after


class ERPValidationError(ERPError):
    """The request was rejected because of invalid parameters/filters."""


class ERPNotSupportedError(ERPError):
    """The provider does not support the requested operation or filter."""


class ERPConnectionError(ERPError):
    """Network failure, timeout or unavailable ERP."""


class ERPResponseError(ERPError):
    """The ERP answered with an unexpected or unparsable payload."""
