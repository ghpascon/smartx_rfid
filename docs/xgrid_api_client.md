# Cliente XGRID: catálogo, objetos e codificação

`XgridManager` autentica as chamadas e expõe as rotas abaixo. As respostas são
retornadas como JSON bruto (`dict`, `list`, etc.), conforme a versão do servidor;
`XgridAPIError` preserva o corpo de erro. Os exemplos de resposta são
representativos, porque várias respostas no OpenAPI não têm schema detalhado.

```python
from smartx_rfid.xgrid import XgridManager, ObjectPayload

async with XgridManager(
    url="https://xgrid.exemplo.com",
    user="integracao",
    password="...",
) as xgrid:
    branches = await xgrid.get_branches(limit=100)
    locations = await xgrid.get_locations()
```

## Catálogo

Todos os limites são opcionais (limite 1–500; `offset` inicia em 0). Os métodos
retornam a lista ou o objeto devolvido diretamente pelo endpoint.

| Método                                                           | Argumentos                                                      | Rota                                                                                       |
| ---------------------------------------------------------------- | --------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| `get_branches(limit=100, offset=0, company_id=None)`             | Paginação e filtro opcional por ID de empresa, quando permitido | `GET /api/branches/get_branches`                                                           |
| `get_locations(limit=100, offset=0)`                             | Paginação                                                       | `GET /api/locations/get_locations`                                                         |
| `get_location_by_id(location_id)`                                | ID do local                                                     | `GET /api/locations/get_location_by_id/{location_id}`                                      |
| `get_location_by_name(name)`                                     | Nome do local                                                   | `GET /api/locations/get_locations_by_name/{name}`                                          |
| `get_categories(limit=100, offset=0)`                            | Paginação                                                       | `GET /api/categories/get_categories`                                                       |
| `get_category_by_id(category_id)` / `get_category_by_name(name)` | ID ou nome                                                      | `GET /api/categories/get_category_by_id/{category_id}` / `.../get_category_by_name/{name}` |
| `get_models(category_id=None, limit=100, offset=0)`              | Filtra modelos por categoria e pagina                           | `GET /api/models/get_models`                                                               |
| `get_model_by_id(model_id)`                                      | ID do modelo                                                    | `GET /api/models/get_model_by_id/{model_id}`                                               |
| `get_model_by_name(name)`                                        | Nome                                                            | `GET /api/models/get_model_by_name/{name}`                                                 |
| `get_model_by_sku(sku)`                                          | SKU                                                             | `GET /api/models/get_model_by_sku/{sku}`                                                   |
| `get_model_by_code(code)`                                        | SKU ou código auxiliar                                          | `GET /api/models/get_model_by_code/{code}`                                                 |
| `get_model_by_aux_code(code)`                                    | Código auxiliar                                                 | `GET /api/models/get_model_by_aux_code/{code}`                                             |

Exemplos aproximados de valores retornados:

```json
{ "id": 5, "name": "Principal", "description": null }
```

```json
{
  "id": 20,
  "name": "Camisa preta",
  "description": null,
  "sku": "CAM-01",
  "category_id": 3
}
```

## Objetos

### Consulta e filtros

`get_objects_page()` aceita filtros combináveis:

- `model_id`, `category_id`, `location_id`, `company_id`, `branch_id`, `status_id`: IDs opcionais.
- `no_status`: apenas objetos sem status (padrão `False`).
- `q`: busca textual opcional (máximo 128 caracteres).
- `unseen_days`: objetos não vistos há N dias (0–3650).
- `limit`: 1–200 (padrão 25); `offset`: paginação (padrão 0).

Exemplo:

```python
page = await xgrid.get_objects_page(
    category_id=3,
    location_id=10,
    q="patrimonio",
    no_status=False,
    limit=50,
    offset=0,
)
```

A resposta é JSON do servidor; um exemplo típico de página é:

```json
{
  "items": [
    {
      "id": 1,
      "model_id": 20,
      "base_location_id": 10,
      "unique_code": "PATRIMONIO-0001",
      "epc": "000000000000000000000001",
      "tid": null
    }
  ],
  "total": 1
}
```

Outras consultas:

- `get_object_by_id(object_id)` — procura pelo ID.
- `get_object_by_epc(epc)` — EPC de até 24 caracteres.
- `get_object_by_tid(tid)` — TID de até 24 caracteres.
- `get_object_by_unique_code(unique_code)` — Código único de até 100 caracteres.
- `get_objects_by_unique_codes(unique_codes)` — busca em lote; envia um array JSON plano e retorna objetos encontrados/visíveis.

```python
one = await xgrid.get_object_by_unique_code("PATRIMONIO-0001")
many = await xgrid.get_objects_by_unique_codes(["PATRIMONIO-0001", "PATRIMONIO-0002"])
```

### Cadastro e atualização

`ObjectPayload` é um `TypedDict` exportado pelo pacote. Os campos obrigatórios
são `model_id` e `base_location_id`; os demais são opcionais.

| Campo                              | Tipo/limite                                                                      |
| ---------------------------------- | -------------------------------------------------------------------------------- |
| `model_id`, `base_location_id`     | inteiro positivo, obrigatórios                                                   |
| `current_location_id`, `status_id` | inteiro positivo ou `None`                                                       |
| `unique_code`                      | texto ou `None`, até 100 caracteres; unicidade sem diferenciar caixa por empresa |
| `epc`, `tid`                       | texto ou `None`, até 24 caracteres                                               |
| `extra`                            | objeto JSON opcional                                                             |

```python
payload: ObjectPayload = {
    "model_id": 20,
    "base_location_id": 10,
    "unique_code": "PATRIMONIO-0001",
    "epc": "000000000000000000000001",
    "tid": None,
}

created = await xgrid.add_object(payload)
created_batch = await xgrid.add_objects_bulk([payload])
updated = await xgrid.update_object(object_id=1, payload=payload)
```

- `add_object(payload)` — `POST /api/objects/add_object`.
- `add_objects_bulk(objects)` — `POST /api/objects/add_bulk`; recebe lista de payloads.
- `update_object(object_id, payload)` — `PUT /api/objects/update_object/{object_id}`.
- `delete_object(object_id)` — `DELETE /api/objects/delete_object/{object_id}`; respeita permissões do usuário.

As respostas de criação/atualização são devolvidas sem transformação, no formato
retornado pelo servidor, por exemplo um objeto com `id`, `model_id`, `unique_code`,
`epc`, `tid` e dados de localização.

## Regras de codificação

- `get_encoding_types()` — enumera os tipos aceitos: `gtin`, `renner`, `rchlo`, `split`.
- `lookup_encoding_rule(code)` — resolve um código conforme as regras cadastradas.
- `get_encoding_rules(model_id=None, limit=200, offset=0)` — lista regras; limite 1–500.
- `add_encoding_rule(payload)` — cria uma regra.
- `update_encoding_rule(rule_id, payload)` — atualiza uma regra.
- `delete_encoding_rule(rule_id)` — remove uma regra.

`EncodingRuleCreatePayload` exige `code_type` (`sku` ou `auxiliary`), `code`,
`encoding_type` (um dos quatro tipos acima), `name` e `model_id`; `description`
é opcional. Para atualizar, `EncodingRulePayload` não recebe `model_id`, conforme
o schema da rota de atualização.

```python
rule = await xgrid.add_encoding_rule({
    "code_type": "sku",
    "code": "CAM-01",
    "encoding_type": "gtin",
    "name": "GTIN da camisa",
    "model_id": 20,
    "description": "SKU convertido em GTIN",
})
resolved = await xgrid.lookup_encoding_rule("CAM-01")
```

Um item de regra retornado pode ter a forma:

```json
{
  "id": 7,
  "code_type": "sku",
  "code": "CAM-01",
  "encoding_type": "gtin",
  "name": "GTIN da camisa",
  "model_id": 20
}
```

## Notas

- As rotas dependem de autenticação e das permissões configuradas no XGRID.
- Valores em segmentos de URL com texto (nomes, códigos, EPC/TID) são escapados
  antes do envio.
- Nenhuma rota de gerenciamento de empresas foi adicionada.
