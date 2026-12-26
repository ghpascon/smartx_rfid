from typing import Any, Literal, NotRequired, TypedDict


EncodingCodeType = Literal["sku", "auxiliary"]
EncodingType = Literal["gtin", "renner", "rchlo", "split"]


class ObjectPayload(TypedDict):
    """Payload aceito por add_object, add_objects_bulk e update_object."""

    model_id: int
    base_location_id: int
    current_location_id: NotRequired[int | None]
    status_id: NotRequired[int | None]
    unique_code: NotRequired[str | None]
    epc: NotRequired[str | None]
    tid: NotRequired[str | None]
    extra: NotRequired[dict[str, Any]]


class EncodingRuleCreatePayload(TypedDict):
    """Payload para criar uma regra de codificação."""

    code_type: EncodingCodeType
    code: str
    encoding_type: EncodingType
    name: str
    model_id: int
    description: NotRequired[str | None]


class EncodingRulePayload(TypedDict):
    """Payload para atualizar uma regra de codificação."""

    code_type: EncodingCodeType
    code: str
    encoding_type: EncodingType
    name: str
    description: NotRequired[str | None]
