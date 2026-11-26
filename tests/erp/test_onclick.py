import httpx
import pytest

from smartx_rfid.erp import (
    ERPAuthenticationError,
    ERPConfigurationError,
    ERPManager,
    ERPNotFoundError,
    ERPNotSupportedError,
    OnClickERP,
    OrderStatus,
)

URL = "https://onclick.example.com/api/"

ORDER_RAW = {
    "nrpedido": 1587,
    "nome": "ACME LTDA",
    "dtpedido": "2025-03-10T14:30:00",
    "statuspedido": 2,
    "iped": [
        {
            "codprod": 10,
            "produto_codauxiliar": "7891234567890",
            "descricao": "Camiseta",
            "qtde": 3,
            "basecalculo": "49.9",
        }
    ],
}


class FakeOnClick:
    def __init__(self, routes):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = request.url.path + (f"?{request.url.query.decode()}" if request.url.query else "")
        route = self.routes.get(key, httpx.Response(204))
        return route(request) if callable(route) else route


def make_erp(routes, **kwargs):
    fake = FakeOnClick(routes)
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    erp = ERPManager("onclick", "TOKEN", url=URL, http_client=client, max_retries=0, **kwargs)
    return erp, fake, client


class TestUrlOption:
    def test_url_is_mandatory_without_default(self):
        with pytest.raises(ERPConfigurationError, match="url"):
            ERPManager("onclick", "TOKEN")

    def test_default_url_used_when_provider_has_one(self):
        erp = ERPManager("omie", {"app_key": "k", "app_secret": "s"})
        assert erp.adapter.base_url == "https://app.omie.com.br/api/v1"

    def test_url_overrides_default_and_trailing_slash_is_removed(self):
        erp = ERPManager("omie", {"app_key": "k", "app_secret": "s"}, url="https://proxy.local/omie/")
        assert erp.adapter.base_url == "https://proxy.local/omie"
        assert ERPManager("onclick", "TOKEN", url=URL).adapter.base_url == "https://onclick.example.com/api"

    def test_provider_aliases(self):
        for name in ("onclick", "on_click", "On-Click"):
            assert isinstance(ERPManager(name, "TOKEN", url=URL).adapter, OnClickERP)
        assert "onclick" in ERPManager.available_providers()

    def test_token_only_credentials(self):
        assert OnClickERP.parse_credentials("TOKEN") == {"token": "TOKEN"}
        assert OnClickERP.parse_credentials({"token": "TOKEN"}) == {"token": "TOKEN"}
        with pytest.raises(ERPConfigurationError):
            OnClickERP.parse_credentials({"user": "x"})


class TestOnClick:
    @pytest.mark.asyncio
    async def test_order_standardized_and_raw(self):
        erp, fake, client = make_erp({"/api/pedido?nrpedido=1587": httpx.Response(200, json=ORDER_RAW)})

        order = await erp.get_order(1587)
        assert order.provider == "onclick" and order.id == "1587" and order.number == "1587"
        assert order.customer_name == "ACME LTDA"
        assert order.status == OrderStatus.UNKNOWN and order.status_raw == "2"
        assert order.created_at.year == 2025
        assert order.items[0].product_id == "10" and order.items[0].sku == "7891234567890"
        assert str(order.items[0].quantity) == "3" and str(order.items[0].unit_price) == "49.9"
        assert fake.requests[0].headers["Authorization"] == "Bearer TOKEN"

        assert await erp.get_raw_order("1587", by="number") == ORDER_RAW
        await client.aclose()

    @pytest.mark.asyncio
    async def test_order_not_found_on_204(self):
        erp, _, client = make_erp({})
        with pytest.raises(ERPNotFoundError):
            await erp.get_order("999")
        await client.aclose()

    @pytest.mark.asyncio
    async def test_product_by_id_and_by_aux_code(self):
        routes = {
            "/api/produto/10": httpx.Response(200, json={"codprod": 10, "descricao": "Camiseta"}),
            "/api/produto/codauxiliar/789": httpx.Response(200, json={"codprod": 10, "codauxiliar": "789"}),
        }
        erp, fake, client = make_erp(routes)
        assert (await erp.get_product(10)).name == "Camiseta"
        by_sku = await erp.get_product("789", by="sku")
        assert by_sku.id == "10" and by_sku.sku == "789"
        await client.aclose()

    @pytest.mark.asyncio
    async def test_identifier_is_url_quoted(self):
        erp, fake, client = make_erp({})
        with pytest.raises(ERPNotFoundError):
            await erp.get_product("../x", by="sku")
        assert fake.requests[0].url.raw_path.endswith(b"/produto/codauxiliar/..%2Fx")
        await client.aclose()

    @pytest.mark.asyncio
    async def test_ping_and_auth_error(self):
        erp, _, client = make_erp({"/api/": httpx.Response(200, text="ok")})
        assert await erp.ping() is True
        await client.aclose()

        erp, _, client = make_erp({"/api/": httpx.Response(401, text="no")})
        with pytest.raises(ERPAuthenticationError):
            await erp.ping()
        await client.aclose()

    @pytest.mark.asyncio
    async def test_unsupported_features(self):
        erp, _, client = make_erp({})
        for call in (erp.list_orders, erp.list_products, erp.list_customers):
            with pytest.raises(ERPNotSupportedError):
                await call()
        with pytest.raises(ERPNotSupportedError):
            await erp.get_customer("1")
        await client.aclose()

    @pytest.mark.asyncio
    async def test_request_escape_hatch(self):
        erp, _, client = make_erp({"/api/algo": httpx.Response(200, json={"ok": True})})
        assert await erp.request("get", "/algo") == {"ok": True}
        await client.aclose()
