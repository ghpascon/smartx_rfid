from typing import Any


class XgridEndpointMixin:
    """Shared request contract for Xgrid endpoint mixins."""

    @staticmethod
    def _clean_params(params: dict[str, Any]) -> dict[str, Any]:
        """Remove opcionais None para não enviá-los como query string vazia."""
        return {key: value for key, value in params.items() if value is not None}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        raise NotImplementedError("XgridEndpointMixin precisa ser usado com XgridManager")
