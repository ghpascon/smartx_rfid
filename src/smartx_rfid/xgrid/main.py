import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import time
from typing import Any
import logging
from urllib.parse import quote
import httpx
from fastapi.encoders import jsonable_encoder
from .catalog import CatalogAPI
from .encoding_rules import EncodingRulesAPI
from .objects import ObjectsAPI
from .volumes import VolumesAPI
from .xbridge import Xbridge, XbridgeConfig
from smartx_rfid.license import LicenseManager

logger = logging.getLogger(__name__)


class XgridAPIError(httpx.HTTPStatusError):
    """HTTP error returned by Xgrid, with the response body available as data."""

    def __init__(self, response: httpx.Response):
        try:
            self.error_data: Any = response.json()
        except (ValueError, UnicodeDecodeError):
            self.error_data = response.text.strip() or None

        self.status_code = response.status_code
        error_message = self.error_data
        if isinstance(self.error_data, dict):
            error_message = (
                self.error_data.get("error")
                or self.error_data.get("detail")
                or self.error_data.get("message")
                or self.error_data
            )
        if not isinstance(error_message, str):
            error_message = json.dumps(error_message, ensure_ascii=False, default=str)
        self.message = error_message or response.reason_phrase or "Erro sem detalhes"

        summary = self.message
        conflicts = self.error_data.get("conflicts") if isinstance(self.error_data, dict) else None
        if isinstance(conflicts, list):
            summary += f" ({len(conflicts)} conflito(s))"
        if len(summary) > 500:
            summary = f"{summary[:500]}... (truncated)"

        super().__init__(
            f"Xgrid API returned HTTP {self.status_code}: {summary}",
            request=response.request,
            response=response,
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready error body while preserving fields from Xgrid."""
        if isinstance(self.error_data, dict):
            return {**self.error_data, "status_code": self.status_code}
        return {
            "status_code": self.status_code,
            "error": self.message,
            "details": self.error_data,
        }


class XgridManager(CatalogAPI, ObjectsAPI, EncodingRulesAPI, VolumesAPI):
    def __init__(
        self,
        url: str,
        user: str,
        password: str,
        *,
        timeout: float = 30.0,
        xbridge_config: XbridgeConfig | None = None,
        payload_max_retries: int = 2,
        payload_retry_backoff: float = 0.5,
    ):
        if payload_max_retries < 0:
            raise ValueError("payload_max_retries não pode ser negativo")
        if payload_retry_backoff < 0:
            raise ValueError("payload_retry_backoff não pode ser negativo")
        self.url = url.rstrip("/")
        self.user = user
        self.password = password
        self.payload_max_retries = payload_max_retries
        self.payload_retry_backoff = payload_retry_backoff
        self.xbridge_config = xbridge_config

        self._client = httpx.AsyncClient(base_url=f"{self.url}/", timeout=timeout)
        self._auth_lock = asyncio.Lock()
        self._token: str | None = None
        self._token_expires_at: datetime | None = None
        self._auth_content: dict[str, Any] | None = None
        self._master_access_denied = False
        self._xbridge = (
            Xbridge(
                config=xbridge_config,
                send_tags=self._send_xbridge_tags,
                send_keepalive=self._send_xbridge_keepalive,
                retry_delay=payload_retry_backoff,
            )
            if xbridge_config is not None
            else None
        )
        self._xbridge_start_task: asyncio.Task[None] | None = None
        if self._xbridge is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                # Construction often happens before asyncio.run(). The first async
                # entry point or an explicit start_xbridge() will retry startup.
                logger.debug("Xbridge startup deferred: no running event loop")
            else:
                try:
                    task = loop.create_task(self._xbridge.start())
                    task.add_done_callback(self._on_xbridge_start_done)
                    self._xbridge_start_task = task
                except Exception:
                    logger.exception("Could not schedule Xbridge startup; startup remains available explicitly")

    @staticmethod
    def _on_xbridge_start_done(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "Automatic Xbridge startup failed; call start_xbridge() to retry",
                exc_info=(type(error), error, error.__traceback__),
            )

    async def __aenter__(self) -> "XgridManager":
        await self.start_xbridge()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        logger.info("Closing Xgrid manager: url=%s", self.url)
        if self._xbridge is not None:
            await self._xbridge.close()
        await self._client.aclose()

    @staticmethod
    def _parse_expiration(value: Any) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            expiration = value
        elif isinstance(value, (int, float)):
            expiration = datetime.fromtimestamp(value, tz=timezone.utc)
        elif isinstance(value, str):
            try:
                expiration = datetime.fromtimestamp(float(value), tz=timezone.utc)
            except ValueError:
                try:
                    expiration = datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    expiration = parsedate_to_datetime(value)
        else:
            raise TypeError("expires_at precisa ser datetime, timestamp ou string de data válida")

        if expiration.tzinfo is None:
            expiration = expiration.replace(tzinfo=timezone.utc)
        return expiration.astimezone(timezone.utc)

    def _token_is_valid(self) -> bool:
        if not self._token:
            return False
        if self._token_expires_at is None:
            return True
        return datetime.now(timezone.utc) < self._token_expires_at

    async def _authenticate(self) -> str:
        logger.info("Xgrid login attempt: url=%s user=%s", self.url, self.user)
        started_at = time.perf_counter()
        try:
            response = await self._client.post(
                "api/auth/login",
                json={"username": self.user, "password": self.password},
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            logger.error(
                "Xgrid login rejected: user=%s status=%d error=%s elapsed=%.3fs",
                self.user,
                exc.response.status_code,
                XgridAPIError(exc.response).message,
                time.perf_counter() - started_at,
            )
            raise XgridAPIError(exc.response) from exc
        except httpx.RequestError as exc:
            logger.error(
                "Xgrid login transport failure: url=%s user=%s error=%s: %s",
                self.url,
                self.user,
                type(exc).__name__,
                exc,
            )
            raise

        payload = response.json()
        content = payload.get("content", payload) if isinstance(payload, dict) else None
        if not isinstance(content, dict):
            logger.error("Xgrid login returned an invalid response: user=%s", self.user)
            raise ValueError("Resposta de autenticação inválida: esperado um objeto content")

        role = content.get("role")
        if isinstance(role, str) and role.strip().casefold() == "master":
            self._master_access_denied = True
            self._invalidate_token()
            logger.error("Xgrid access denied: user=%s has role 'master'", self.user)
            raise PermissionError("Usuários com role 'master' não têm acesso ao Xgrid")

        token = content.get("token")
        if not isinstance(token, str) or not token:
            logger.error("Xgrid login response has no valid token: user=%s", self.user)
            raise ValueError("Resposta de autenticação não contém um token válido")

        self._token = token
        self._token_expires_at = self._parse_expiration(content.get("expires_at"))
        self._auth_content = content
        logger.info(
            "Xgrid login successful: user=%s expires_at=%s elapsed=%.3fs",
            self.user,
            self._token_expires_at.isoformat() if self._token_expires_at else "never",
            time.perf_counter() - started_at,
        )
        return token

    async def auth(self) -> str:
        """Authenticate explicitly and cache the returned token.

        The API response can be either the content object directly or an object
        containing ``content`` with ``username``, ``token`` and ``expires_at``.
        """
        self._raise_if_master_access_denied()
        async with self._auth_lock:
            self._raise_if_master_access_denied()
            return await self._authenticate()

    async def ensure_token(self) -> str:
        """Return a usable token, re-authenticating before it expires."""
        self._raise_if_master_access_denied()
        if self._token_is_valid():
            assert self._token is not None
            return self._token
        if self._token:
            logger.info("Xgrid token expired; re-authenticating")
        async with self._auth_lock:
            self._raise_if_master_access_denied()
            if self._token_is_valid():
                assert self._token is not None
                return self._token
            return await self._authenticate()

    def _raise_if_master_access_denied(self) -> None:
        if self._master_access_denied:
            raise PermissionError("Acesso ao Xgrid bloqueado: o usuário autenticado possui role 'master'")

    def _invalidate_token(self, token: str | None = None) -> None:
        # A failed request must not erase a newer token installed by another task.
        if token is None or token == self._token:
            if self._token:
                logger.info("Xgrid token invalidated")
            self._token = None
            self._token_expires_at = None
            self._auth_content = None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        **kwargs: Any,
    ) -> Any:
        token = await self.ensure_token()
        headers = dict(kwargs.pop("headers", {}) or {})
        headers["Authorization"] = f"Bearer {token}"

        try:
            response = await self._client.request(
                method,
                path.lstrip("/"),
                params=params,
                json=jsonable_encoder(json),
                headers=headers,
                **kwargs,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            response_body = exc.response.text.strip()
            if not response_body:
                response_body = "<empty>"
            elif len(response_body) > 1000:
                response_body = f"{response_body[:1000]}... (truncated)"
            if 400 <= exc.response.status_code < 500:
                logger.warning(
                    "Xgrid request failed with HTTP %d: %s %s response=%s",
                    exc.response.status_code,
                    method,
                    path,
                    response_body,
                )
                if exc.response.status_code == httpx.codes.UNAUTHORIZED:
                    self._invalidate_token(token)
            raise XgridAPIError(exc.response) from exc

        if response.status_code == httpx.codes.NO_CONTENT or not response.content:
            return None
        return response.json()

    async def _request_with_retries(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        """Retry transient transport, 429, and server failures for Xbridge payloads."""
        attempts = self.payload_max_retries + 1
        for attempt in range(1, attempts + 1):
            try:
                return await self._request(method, path, params=params, json=json)
            except httpx.HTTPStatusError as exc:
                retryable = exc.response.status_code == 429 or exc.response.status_code >= 500
                if not retryable or attempt == attempts:
                    raise
                logger.warning(
                    "Xbridge request received HTTP %s (attempt %d/%d)",
                    exc.response.status_code,
                    attempt,
                    attempts,
                )
            except httpx.RequestError:
                if attempt == attempts:
                    raise
                logger.warning("Xbridge request transport failure (attempt %d/%d)", attempt, attempts, exc_info=True)

            await asyncio.sleep(self.payload_retry_backoff * attempt)
        raise RuntimeError("Xbridge retry loop terminou sem resultado")

    # Test auth
    async def test_auth(self) -> bool:
        return await self._request("GET", "api/auth/me")

    # RFID CONFERENCES
    async def get_conference_expected(self, conference_id: str) -> Any:
        """Busca os produtos e as quantidades esperadas para uma conferência.

        Use antes de iniciar a coleta. A API responde 409 se a conferência já
        estiver concluída e 404 se ela não existir na empresa do usuário.

        Exemplo de retorno:
        {
            "conference_id": "1001",
            "mode": "gtin",
            "status": "sku_mismatch",
            "products": [
                {
                    "product_code": "07841772221218",
                    "expected_quantity": 10,
                    "model": {
                        "name": "Camisa preta",
                        "description": "camisa preta m",
                        "sku": "Smtx4321$",
                        "matched_by": "codigo_auxiliar",
                    },
                    "status": "missing",
                },
                {
                    "product_code": "80614141123458",
                    "expected_quantity": 10,
                    "model": None,
                    "status": "missing",
                }
            ],
        }
        """
        encoded_id = quote(conference_id, safe="")
        return await self._request("GET", f"api/conferences/{encoded_id}/expected")

    async def submit_conference_readings(
        self,
        conference_id: str,
        tags: list[dict[str, Any]],
    ) -> Any:
        """Envia as tags lidas como uma lista de objetos.

        Envie a lista completa coletada nesta tentativa; o payload enviado terá
        o formato ``{"tags": [{...}]}``. A lista substitui leituras anteriores,
        não é acumulada com elas. Use uma lista vazia (``[]``) para registrar
        uma tentativa sem etiquetas.
        """
        encoded_id = quote(conference_id, safe="")
        return await self._request(
            "POST",
            f"api/conferences/{encoded_id}/readings",
            json={"tags": tags},
        )

    # XBRIDGE ENDPOINTS
    async def _send_xbridge_tags(self, tags: list[dict[str, Any]]) -> Any:
        await self.ensure_token()
        started_at = time.perf_counter()
        tag_count = len(tags)
        logger.info("Sending Xbridge tag batch: tags=%d", tag_count)
        try:
            result = await self._request_with_retries("POST", "api/xbridge/tags", json=tags)
        except httpx.HTTPStatusError as exc:
            elapsed = time.perf_counter() - started_at
            response_body = exc.response.text[:1000]
            logger.error(
                "Xbridge tag batch rejected: status=%d tags=%d elapsed=%.3fs response=%s",
                exc.response.status_code,
                tag_count,
                elapsed,
                response_body,
            )
            raise
        except Exception:
            elapsed = time.perf_counter() - started_at
            logger.error("Xbridge tag batch failed: tags=%d elapsed=%.3fs", tag_count, elapsed, exc_info=True)
            raise

        elapsed = time.perf_counter() - started_at
        logger.info("Xbridge tag batch sent successfully: tags=%d elapsed=%.3fs result=%s", tag_count, elapsed, result)
        return result

    async def _send_xbridge_keepalive(self, device_data: Any) -> Any:
        await self.ensure_token()
        data = {"devices": device_data, "hardware_id": LicenseManager.get_hardware_id()}
        device_count = len(device_data) if isinstance(device_data, list) else None
        started_at = time.perf_counter()
        logger.info(
            "Sending Xbridge keepalive: devices=%d",
            device_count if device_count is not None else 1,
        )
        try:
            result = await self._request_with_retries("POST", "api/xbridge/keepalive", json=data)
        except Exception:
            elapsed = time.perf_counter() - started_at
            logger.exception(
                "Xbridge keepalive failed: devices=%d elapsed=%.3fs",
                device_count if device_count is not None else 1,
                elapsed,
            )
            raise

        elapsed = time.perf_counter() - started_at
        logger.info(
            "Xbridge keepalive sent successfully: devices=%d elapsed=%.3fs result=%s",
            device_count if device_count is not None else 1,
            elapsed,
            result,
        )
        return result

    async def xbridge_tags(self, tags: list[dict[str, Any]] | dict[str, Any]) -> Any:
        """Queue tags for batching, or send them immediately without Xbridge config.

        Set ``XbridgeConfig(send_tags=False)`` to disable automatic tag uploads;
        in that mode this method returns ``False`` without authenticating or sending.
        """
        if self.xbridge_config is not None and not self.xbridge_config.send_tags:
            logger.info("Xbridge tag upload skipped: send_tags=False")
            return False
        normalized = [tags] if isinstance(tags, dict) else tags
        if not isinstance(normalized, list) or not all(isinstance(tag, dict) for tag in normalized):
            raise TypeError("tags precisa ser um dict ou uma lista de dicts")
        normalized = Xbridge.serialize_tags(normalized)
        await self.ensure_token()
        if self._xbridge is not None:
            return await self._xbridge.add_tags(normalized)
        return await self._send_xbridge_tags(normalized)

    async def flush_xbridge_tags(self) -> bool:
        """Force-send queued Xbridge tags; returns False if delivery keeps failing."""
        if self._xbridge is None:
            return True
        return await self._xbridge.flush()

    async def start_xbridge(self) -> None:
        """Start configured workers, retrying automatic startup failures.

        Safe to call repeatedly. This is also the required fallback when this
        manager was constructed before the asyncio event loop was started.
        """
        if self._xbridge is None:
            return

        task = self._xbridge_start_task
        self._xbridge_start_task = None
        if task is not None:
            try:
                await task
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Automatic Xbridge startup failed; retrying directly")

        await self._xbridge.start()
