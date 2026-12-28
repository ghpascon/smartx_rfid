"""Client endpoints for volatile XGRID boxes and pallets."""

from typing import Any, Literal
from urllib.parse import quote

from .endpoint_base import XgridEndpointMixin

VolumeType = Literal["box", "pallet"]
VolumeStatus = Literal["active", "dismantled", "all"]
VolumeCheckStatus = Literal["pending", "ok", "missing", "unexpected", "mismatch"]


class VolumesAPI(XgridEndpointMixin):
    """Create, query, check, and dismantle XGRID virtual volumes.

    Methods return the decoded JSON response from XGRID. For example, a box
    creation returns ``{"message": "Caixa criada", "volume": {"id": 71,
    "code": "CX-000123", "type": "box", "status": "active",
    "object_count": 2, "objects": [...]}}``. A list response contains
    ``items``, ``limit``, ``offset``, and the page ``count``.
    """

    async def create_box(self, code: str, epcs: list[str]) -> Any:
        """Create a box from registered object EPCs.

        Example response: ``{"message": "Caixa criada", "volume":
        {"id": 71, "code": "CX-000123", "type": "box", "status":
        "active", "object_count": 2, "objects": [...]}}``.
        """
        return await self._request("POST", "api/volumes/boxes", json={"code": code, "epcs": epcs})

    async def create_pallet(self, code: str, box_ids: list[int]) -> Any:
        """Create a pallet grouping active boxes by ID.

        Example response: ``{"message": "...", "volume":
        {"id": 80, "code": "PAL-000045", "type": "pallet",
        "status": "active", "box_count": 2, "boxes": [...]}}``.
        """
        return await self._request(
            "POST",
            "api/volumes/pallets",
            json={"code": code, "box_ids": box_ids},
        )

    async def get_volumes(
        self,
        *,
        volume_type: VolumeType | None = None,
        status: VolumeStatus = "active",
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Any:
        """List volumes with optional type, state, and code filters.

        Example response: ``{"items": [{"id": 71, "code": "CX-000123",
        "type": "box", "status": "active", "object_count": 2,
        "box_count": 0, "pallet_id": null, "objects": [], "boxes": [],
        "check_status": "pending"}], "limit": 100, "offset": 0,
        "count": 1}``.
        """
        return await self._request(
            "GET",
            "api/volumes",
            params=self._clean_params(
                {
                    "volume_type": volume_type,
                    "status": status,
                    "search": search,
                    "limit": limit,
                    "offset": offset,
                }
            ),
        )

    async def get_volume(self, volume_id: int) -> Any:
        """Get a volume and its current full contents by ID; response is ``{"volume": {...}}``."""
        return await self._request("GET", f"api/volumes/{volume_id}")

    async def get_volume_by_code(self, volume_code: str) -> Any:
        """Get a volume and its contents by code; response is ``{"volume": {...}}``."""
        encoded_code = quote(volume_code, safe="")
        return await self._request("GET", f"api/volumes/by-code/{encoded_code}")

    async def get_volume_events(self, volume_id: int) -> Any:
        """List volume check/dismantle events; response contains ``items`` in newest-first order."""
        return await self._request("GET", f"api/volumes/{volume_id}/events")

    async def get_volume_events_by_code(self, volume_code: str) -> Any:
        """List volume events by code; response contains ``items`` in newest-first order."""
        encoded_code = quote(volume_code, safe="")
        return await self._request("GET", f"api/volumes/by-code/{encoded_code}/events")

    async def check_volume(
        self,
        volume_id: int,
        tags: list[dict[str, Any]],
    ) -> Any:
        """Record an independent RFID check for a volume by ID.

        Example response: ``{"check": {"status": "ok", "expected_count": 2,
        "read_count": 2, "matched_count": 2, "missing_count": 0,
        "unexpected_count": 0, "event_id": 123}}``.
        """
        return await self._request(
            "POST",
            f"api/volumes/{volume_id}/check",
            json={"tags": tags},
        )

    async def check_volume_by_code(
        self,
        volume_code: str,
        tags: list[dict[str, Any]],
    ) -> Any:
        """Record an independent RFID check for a volume by code; response has a ``check`` summary."""
        encoded_code = quote(volume_code, safe="")
        return await self._request(
            "POST",
            f"api/volumes/by-code/{encoded_code}/check",
            json={"tags": tags},
        )

    async def check_virtual_box(self, device_serial_number: str, tags: list[dict[str, Any]]) -> Any:
        """Check a virtual box identified from reader tags using the configured XGRID action.

        The API finds the active box from the observed EPCs; no box ID or code is sent.
        """
        return await self._request(
            "POST",
            "api/devices/check_virtual_box",
            json={"device_serial_number": device_serial_number, "tags": tags},
        )

    async def dismantle_volume(self, volume_id: int, *, confirmed: bool) -> Any:
        """Dismantle a box or pallet by ID; response contains ``message`` and the dismantled ``volume``."""
        return await self._request(
            "POST",
            f"api/volumes/{volume_id}/dismantle",
            json={"confirmed": confirmed},
        )

    async def dismantle_volume_by_code(self, volume_code: str, *, confirmed: bool) -> Any:
        """Dismantle a box or pallet by code; response contains ``message`` and the dismantled ``volume``."""
        encoded_code = quote(volume_code, safe="")
        return await self._request(
            "POST",
            f"api/volumes/by-code/{encoded_code}/dismantle",
            json={"confirmed": confirmed},
        )
