"""Serialize OpenAPI form bodies for HTTPX without losing file content."""

from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter


def _form_items(data: Any):
    if isinstance(data, BaseModel):
        return (
            (
                field.serialization_alias
                or field.alias
                or (field.validation_alias if isinstance(field.validation_alias, str) else name),
                getattr(data, name),
            )
            for name, field in type(data).model_fields.items()
        )
    return data.items()


def _text(value: Any) -> str:
    if isinstance(value, Enum):
        return _text(value.value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _json_value(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return {name: _json_value(item) for name, item in _form_items(value) if item is not None}
    if isinstance(value, dict):
        return {name: _json_value(item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def serialize_multipart(data: Any, encodings: dict[str, dict[str, Any]]) -> list[tuple[str, Any]]:
    """Build repeated multipart parts, honoring per-property content types.

    Accept generated models or mappings. File values can be bytes, binary streams,
    or HTTPX file tuples (filename, content[, content_type[, headers]]).
    """
    parts: list[tuple[str, Any]] = []
    for name, value in _form_items(data):
        if value is None:
            continue
        encoding = encodings.get(name, {})
        for item in value if isinstance(value, list) else [value]:
            if item is None:
                continue
            content_type = encoding.get("content_type")
            if isinstance(item, tuple):
                # Preserve explicit filenames, content types and per-part headers.
                part = item
                if len(part) == 2 and content_type:
                    part = (*part, content_type)
            elif encoding.get("binary") or isinstance(item, bytes) or hasattr(item, "read"):
                filename = Path(str(getattr(item, "name", "upload"))).name
                part = (filename, item, content_type or "application/octet-stream")
            elif isinstance(item, (BaseModel, dict)) or (
                content_type
                and (
                    content_type.split(";", 1)[0].endswith("+json")
                    or content_type.split(";", 1)[0] == "application/json"
                )
            ):
                payload = TypeAdapter(Any).dump_json(_json_value(item), by_alias=True, exclude_none=True).decode()
                part = (None, payload, content_type or "application/json")
            else:
                part = (None, _text(item), content_type or "text/plain")
            parts.append((name, part))
    return parts


def serialize_form(data: Any, encodings: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Build URL-encoded form values, including arrays and exploded objects."""
    values: dict[str, Any] = {}
    for name, value in _form_items(data):
        if value is None:
            continue
        encoding = encodings.get(name, {})
        style = encoding.get("style", "form")
        explode = encoding.get("explode", style == "form")
        delimiter = {"spaceDelimited": " ", "pipeDelimited": "|"}.get(style, ",")
        if isinstance(value, BaseModel):
            value = dict(_form_items(value))
        if isinstance(value, dict):
            items = [(key, item) for key, item in value.items() if item is not None]
            if explode:
                values.update({key: _text(item) for key, item in items})
            else:
                values[name] = delimiter.join(_text(item) for pair in items for item in pair)
        elif isinstance(value, (list, tuple)):
            items = [_text(item) for item in value if item is not None]
            values[name] = items if explode else delimiter.join(items)
        else:
            values[name] = _text(value)
    return values
