import json
from datetime import date
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio

from smartx_rfid.erp import (
    BaseERP,
    Capability,
    ERPAuthenticationError,
    ERPConfigurationError,
    ERPConnectionError,
    ERPManager,
    ERPNotFoundError,
    ERPNotSupportedError,
    ERPRateLimitError,
    ERPValidationError,
    OmieERP,
    OrderFilters,
    OrderStatus,
    ProductFilters,
)

CREDS = {"app_key": "KEY", "app_secret": "SECRET"}

ORDER_RAW = {
    "pedido_venda_produto": {
        "cabecalho": {
            "codigo_pedido": 111,
            "numero_pedido": "000123",
            "codigo_cliente": 222,
            "etapa": "60",
            "data_previsao": "15/03/2025",
        },
        "det": [
            {
                "produto": {
                    "codigo_produto": 333,
                    "codigo": "SKU-1",
                    "descricao": "Tag RFID",
                    "quantidade": 2,
                    "valor_unitario": 1.5,
                    "valor_total": 3.0,
                }
            }
        ],
        "total_pedido": {"valor_total_pedido": 3.0},
        "infoCadastro": {"dInc": "01/03/2025", "hInc": "10:30:00", "faturado": "S"},
    }
}


class FakeOmie:
    """Records requests and answers using a per-call handler."""

    def __init__(self, handlers):
        self.handlers = handlers
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append({"url": str(request.url), **body})
        handler = self.handlers[body["call"]]
        if callable(handler):
            return handler(body)
        return httpx.Response(200, json=handler)


def make_erp(handlers, **kwargs):
    fake = FakeOmie(handlers)
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    kwargs.setdefault("include_customer_name", False)
    erp = ERPManager("omie", CREDS, http_client=client, max_retries=kwargs.pop("max_retries", 0), **kwargs)
    return erp, fake, client


@pytest_asyncio.fixture
async def order_erp():
    erp, fake, client = make_erp({"ConsultarPedido": ORDER_RAW})
    yield erp, fake
    await client.aclose()


class TestCredentials:
    def test_dict_and_string_forms(self):
        assert OmieERP.parse_credentials(CREDS) == CREDS
        assert OmieERP.parse_credentials("KEY:SECRET") == CREDS

    @pytest.mark.parametrize("value", ["", "only-key", "key:", ":secret", {"app_key": "x"}, {"token": "x"}, 123])
    def test_invalid(self, value):
        with pytest.raises(ERPConfigurationError):
            OmieERP.parse_credentials(value)

    def test_unknown_key_rejected(self):
        with pytest.raises(ERPConfigurationError, match="Unknown credentials"):
            OmieERP.parse_credentials({**CREDS, "extra": "1"})

    def test_repr_hides_secrets(self):
        assert "SECRET" not in repr(OmieERP(CREDS))


class TestManagerRegistry:
    def test_unknown_provider(self):
        with pytest.raises(ERPConfigurationError, match="Unknown ERP provider"):
            ERPManager("nope", "x")

    def test_provider_name_is_normalized(self):
        assert ERPManager(" OMIE ", CREDS).provider == "omie"
        assert "omie" in ERPManager.available_providers()

    def test_custom_provider(self):
        class Dummy(OmieERP):
            name = "dummy_erp"

        ERPManager.register_provider(Dummy)
        assert isinstance(ERPManager("dummy-erp", CREDS).adapter, Dummy)
        assert issubclass(ERPManager.get_provider_class("dummy_erp"), BaseERP)

    def test_capabilities(self):
        erp = ERPManager("omie", CREDS)
        assert erp.supports(Capability.STOCK)


class TestOrders:
    @pytest.mark.asyncio
    async def test_standardized_order(self, order_erp):
        erp, fake = order_erp
        order = await erp.get_order(111)

        assert order.provider == "omie"
        assert order.id == "111" and order.number == "000123"
        assert order.status == OrderStatus.INVOICED and order.status_raw == "60"
        assert order.total == Decimal("3.0")
        assert order.items[0].sku == "SKU-1" and order.items[0].quantity == Decimal("2")
        assert order.expected_date == date(2025, 3, 15)
        assert order.created_at.hour == 10

        sent = fake.requests[0]
        assert sent["url"] == "https://app.omie.com.br/api/v1/produtos/pedido/"
        assert sent["call"] == "ConsultarPedido"
        assert sent["app_key"] == "KEY" and sent["app_secret"] == "SECRET"
        assert sent["param"] == [{"codigo_pedido": 111}]

    @pytest.mark.asyncio
    async def test_raw_is_untouched_and_by_number(self, order_erp):
        erp, fake = order_erp
        raw = await erp.get_raw_order("000123", by="number")
        assert raw == ORDER_RAW
        assert fake.requests[0]["param"] == [{"numero_pedido": "000123"}]

    @pytest.mark.asyncio
    async def test_non_numeric_id_is_validation_error(self, order_erp):
        erp, _ = order_erp
        with pytest.raises(ERPValidationError):
            await erp.get_order("abc")

    @pytest.mark.asyncio
    async def test_canceled_status(self):
        raw = json.loads(json.dumps(ORDER_RAW))
        raw["pedido_venda_produto"]["infoCadastro"]["cancelado"] = "S"
        erp, _, client = make_erp({"ConsultarPedido": raw})
        assert (await erp.get_order(1)).status == OrderStatus.CANCELED
        await client.aclose()

    @pytest.mark.asyncio
    async def test_list_orders_filters_and_pagination(self):
        def handler(body):
            page = body["param"][0]["pagina"]
            return httpx.Response(
                200,
                json={
                    "pagina": page,
                    "total_de_paginas": 2,
                    "total_de_registros": 3,
                    "pedido_venda_produto": [ORDER_RAW["pedido_venda_produto"]],
                },
            )

        erp, fake, client = make_erp({"ListarPedidos": handler})
        page = await erp.list_orders(
            OrderFilters(created_from=date(2025, 3, 1), created_to=date(2025, 3, 31)), page_size=500
        )

        assert page.has_more and page.total_items == 3 and len(page.items) == 1
        params = fake.requests[0]["param"][0]
        assert params["registros_por_pagina"] == 100  # capped to Omie max
        assert params["filtrar_por_data_de"] == "01/03/2025"
        assert params["filtrar_por_data_ate"] == "31/03/2025"
        assert params["filtrar_apenas_inclusao"] == "S"

        collected = [o async for o in erp.iter_orders()]
        assert len(collected) == 2
        await client.aclose()

    @pytest.mark.asyncio
    async def test_conflicting_period_filters(self):
        erp, _, client = make_erp({})
        with pytest.raises(ERPNotSupportedError):
            await erp.list_orders(OrderFilters(created_from=date(2025, 1, 1), updated_from=date(2025, 1, 1)))
        await client.aclose()

    @pytest.mark.asyncio
    async def test_empty_result_fault_becomes_empty_page(self):
        fault = {"faultstring": "ERROR: Não existem registros para a página [1]!", "faultcode": "SOAP-ENV:Client-5113"}
        erp, _, client = make_erp({"ListarPedidos": fault})
        page = await erp.list_orders()
        assert page.items == [] and not page.has_more
        await client.aclose()


class TestProductsCustomersStock:
    @pytest.mark.asyncio
    async def test_product_by_sku(self):
        raw = {
            "codigo_produto": 9,
            "codigo": "ABC",
            "descricao": "Etiqueta",
            "valor_unitario": 10.25,
            "inativo": "N",
            "ean": "789",
        }
        erp, fake, client = make_erp({"ConsultarProduto": raw})
        product = await erp.get_product("ABC", by="sku")
        assert product.id == "9" and product.sku == "ABC" and product.price == Decimal("10.25")
        assert product.active is True and product.barcode == "789"
        assert fake.requests[0]["param"] == [{"codigo": "ABC"}]
        await client.aclose()

    @pytest.mark.asyncio
    async def test_list_products_active_filter(self):
        body = {"pagina": 1, "total_de_paginas": 1, "total_de_registros": 0, "produto_servico_cadastro": []}
        erp, fake, client = make_erp({"ListarProdutos": body})
        page = await erp.list_products(ProductFilters(active=True))
        assert page.items == []
        assert fake.requests[0]["param"][0]["inativo"] == "N"
        await client.aclose()

    @pytest.mark.asyncio
    async def test_customer_by_document_tries_formatted_value(self):
        def handler(body):
            doc = body["param"][0]["clientesFiltro"]["cnpj_cpf"]
            items = [{"codigo_cliente_omie": 5, "razao_social": "ACME", "cnpj_cpf": doc}] if "/" in doc else []
            return httpx.Response(200, json={"pagina": 1, "total_de_paginas": 1, "clientes_cadastro": items})

        erp, fake, client = make_erp({"ListarClientes": handler})
        customer = await erp.get_customer("12345678000190", by="document")
        assert customer.id == "5" and customer.document == "12.345.678/0001-90"
        assert len(fake.requests) == 2
        await client.aclose()

    @pytest.mark.asyncio
    async def test_customer_document_not_found(self):
        body = {"pagina": 1, "total_de_paginas": 1, "clientes_cadastro": []}
        erp, _, client = make_erp({"ListarClientes": body})
        with pytest.raises(ERPNotFoundError):
            await erp.get_customer("00000000000", by="document")
        await client.aclose()

    @pytest.mark.asyncio
    async def test_stock(self):
        body = {
            "dDataPosicao": "10/03/2025",
            "produtos": [{"nCodProd": 9, "cCodigo": "ABC", "fisico": 10, "reservado": 2, "nSaldo": 8}],
        }
        erp, _, client = make_erp({"ListarPosEstoque": body})
        stock = await erp.get_stock(9)
        assert stock.available == Decimal("8") and stock.physical == Decimal("10")
        assert stock.as_of == date(2025, 3, 10)
        await client.aclose()


class TestErrors:
    @pytest.mark.parametrize(
        ("fault", "error"),
        [
            ("Pedido não cadastrado para o Código [1]!", ERPNotFoundError),
            ("ERROR: Application Key não informada", ERPAuthenticationError),
            ("API redundante: aguarde", ERPRateLimitError),
            ("Tag [xyz] inválida", ERPValidationError),
        ],
    )
    @pytest.mark.asyncio
    async def test_fault_mapping(self, fault, error):
        erp, _, client = make_erp({"ConsultarPedido": {"faultstring": fault, "faultcode": "SOAP-ENV:Client-1"}})
        with pytest.raises(error) as exc:
            await erp.get_raw_order(1)
        assert exc.value.provider == "omie"
        await client.aclose()

    @pytest.mark.asyncio
    async def test_http_401(self):
        erp, _, client = make_erp({"ConsultarPedido": lambda body: httpx.Response(401, text="denied")})
        with pytest.raises(ERPAuthenticationError):
            await erp.get_raw_order(1)
        await client.aclose()

    @pytest.mark.asyncio
    async def test_retry_on_transient_status(self, monkeypatch):
        async def no_sleep(_):
            return None

        monkeypatch.setattr("smartx_rfid.erp.http.asyncio.sleep", no_sleep)
        attempts = {"n": 0}

        def handler(body):
            attempts["n"] += 1
            if attempts["n"] < 3:
                return httpx.Response(503, text="busy")
            return httpx.Response(200, json=ORDER_RAW)

        erp, _, client = make_erp({"ConsultarPedido": handler}, max_retries=3)
        assert (await erp.get_order(111)).id == "111"
        assert attempts["n"] == 3
        await client.aclose()

    @pytest.mark.asyncio
    async def test_connection_error_after_retries(self, monkeypatch):
        async def no_sleep(_):
            return None

        monkeypatch.setattr("smartx_rfid.erp.http.asyncio.sleep", no_sleep)

        def handler(body):
            raise httpx.ConnectError("boom")

        erp, _, client = make_erp({"ConsultarPedido": handler}, max_retries=1)
        with pytest.raises(ERPConnectionError):
            await erp.get_order(1)
        await client.aclose()


class TestCustomerName:
    @pytest.mark.asyncio
    async def test_name_is_filled_and_cached(self):
        customer = {"codigo_cliente_omie": 222, "razao_social": "ACME LTDA", "nome_fantasia": "Acme"}
        erp, fake, client = make_erp(
            {"ConsultarPedido": ORDER_RAW, "ConsultarCliente": customer}, include_customer_name=True
        )

        order = await erp.get_order(111)
        assert order.customer_id == "222" and order.customer_name == "ACME LTDA"
        assert [r["call"] for r in fake.requests] == ["ConsultarPedido", "ConsultarCliente"]
        assert fake.requests[1]["param"] == [{"codigo_cliente_omie": 222}]

        await erp.get_order(111)  # customer comes from the cache
        assert [r["call"] for r in fake.requests].count("ConsultarCliente") == 1
        await client.aclose()

    @pytest.mark.asyncio
    async def test_list_fetches_each_customer_once(self):
        orders = [ORDER_RAW["pedido_venda_produto"]] * 3
        body = {"pagina": 1, "total_de_paginas": 1, "pedido_venda_produto": orders}
        customer = {"codigo_cliente_omie": 222, "nome_fantasia": "Acme"}
        erp, fake, client = make_erp({"ListarPedidos": body, "ConsultarCliente": customer}, include_customer_name=True)

        page = await erp.list_orders()
        assert [o.customer_name for o in page.items] == ["Acme"] * 3  # falls back to trade name
        assert [r["call"] for r in fake.requests].count("ConsultarCliente") == 1
        await client.aclose()

    @pytest.mark.asyncio
    async def test_disabled(self):
        erp, fake, client = make_erp({"ConsultarPedido": ORDER_RAW}, include_customer_name=False)
        order = await erp.get_order(111)
        assert order.customer_name is None
        assert len(fake.requests) == 1
        await client.aclose()

    @pytest.mark.asyncio
    async def test_lookup_failure_does_not_break_order(self):
        fault = {"faultstring": "Cliente não cadastrado para o Código [222]!", "faultcode": "SOAP-ENV:Client-1"}
        erp, _, client = make_erp({"ConsultarPedido": ORDER_RAW, "ConsultarCliente": fault}, include_customer_name=True)
        order = await erp.get_order(111)
        assert order.id == "111" and order.customer_name is None
        await client.aclose()


class TestProviderSpecific:
    @pytest.mark.asyncio
    async def test_call_forwarded_through_manager(self):
        erp, fake, client = make_erp({"ListarEtapasFaturamento": {"cadastros": []}, "Custom": {"ok": True}})
        assert await erp.list_order_stages() == {"cadastros": []}
        assert await erp.call("financas/contareceber", "Custom", {"a": 1}) == {"ok": True}
        assert fake.requests[-1]["url"].endswith("/financas/contareceber/")
        with pytest.raises(AttributeError):
            erp.does_not_exist
        await client.aclose()
