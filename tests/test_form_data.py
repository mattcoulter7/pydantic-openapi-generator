import asyncio
import importlib
import json
import sys
from email.parser import BytesParser
from email.policy import default
from io import BytesIO
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import pytest

from pydantic_openapi_generator.generate_data import generate_data


@pytest.fixture(params=[("3.0.3", False), ("3.0.3", True), ("3.1.0", False), ("3.1.0", True)])
def form_package(request, tmp_path):
    version, inline_schema = request.param
    upload_schema = {
        "type": "object",
        "properties": {
            "file": {"type": "string", "format": "binary"},
            "attachments": {"type": "array", "items": {"type": "string", "format": "binary"}},
            "requestMetadata": {"$ref": "#/components/schemas/Metadata"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "active": {"type": "boolean"},
            "display-name": {"type": "string"},
            "omitted": {"type": "string"},
        },
    }
    form_schema = {
        "type": "object",
        "properties": {
            "tags": {"type": "array", "items": {"type": "string"}},
            "codes": {"type": "array", "items": {"type": "integer"}},
            "active": {"type": "boolean"},
            "display-name": {"type": "string"},
            "address": {"type": "object"},
            "omitted": {"type": "string"},
        },
    }
    upload_body = {
        "content": {
            "multipart/form-data": {
                "schema": upload_schema if inline_schema else {"$ref": "#/components/schemas/Upload"},
                "encoding": {"requestMetadata": {"contentType": "application/json"}},
            }
        }
    }
    spec = {
        "openapi": version,
        "info": {"title": "Forms", "version": "1"},
        "servers": [{"url": "https://test.invalid"}],
        "paths": {
            "/upload": {
                "post": {
                    "operationId": "upload",
                    "requestBody": upload_body if inline_schema else {"$ref": "#/components/requestBodies/UploadBody"},
                    "responses": {"202": {"description": "Accepted"}},
                }
            },
            "/form": {
                "post": {
                    "operationId": "submit",
                    "requestBody": {
                        "content": {
                            "application/x-www-form-urlencoded": {
                                "schema": form_schema if inline_schema else {"$ref": "#/components/schemas/Form"},
                                "encoding": {"codes": {"style": "pipeDelimited", "explode": False}},
                            }
                        }
                    },
                    "responses": {"204": {"description": "Submitted"}},
                }
            },
        },
        "components": {
            "requestBodies": {"UploadBody": upload_body},
            "schemas": {
                "Upload": upload_schema,
                "Form": form_schema,
                "Metadata": {
                    "type": "object",
                    "properties": {"display-title": {"type": "string"}, "omitted": {"type": "string"}},
                },
            },
        },
    }
    package_name = f"forms_{uuid4().hex}"
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec))
    generate_data(spec_path, tmp_path / package_name)
    sys.path.insert(0, str(tmp_path))
    try:
        yield package_name, inline_schema
    finally:
        sys.path.remove(str(tmp_path))
        for name in list(sys.modules):
            if name == package_name or name.startswith(f"{package_name}."):
                sys.modules.pop(name)


def _client(package_name, use_async):
    module = importlib.import_module(f"{package_name}.clients")
    return module.AsyncClient() if use_async else module.SyncClient()


def _send(client, use_async, operation, data):
    result = getattr(client, operation)(data=data)
    return asyncio.run(result) if use_async else result


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("use_model", [False, True])
def test_generated_multipart_serializes_models_files_and_encodings(form_package, respx_mock, use_async, use_model):
    package_name, inline_schema = form_package
    models = importlib.import_module(f"{package_name}.models")
    binary = b"%PDF-1.4\x00\xff"
    data = {
        "file": binary if use_model else ("letter.pdf", BytesIO(binary), "application/pdf", {"X-Part": "custom"}),
        "attachments": [binary] if use_model else [("one.bin", binary), ("two.bin", BytesIO(binary))],
        "requestMetadata": models.Metadata(display_title="Letter"),
        "tags": ["one", "two"],
        "active": False,
        "display-name": "a name",
        "omitted": None,
    }
    if use_model and not inline_schema:
        data = models.Upload.model_validate(data)
    route = respx_mock.post("https://test.invalid/upload").respond(202)
    assert _send(_client(package_name, use_async), use_async, "upload", data) is None
    request = route.calls.last.request
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    message = BytesParser(policy=default).parsebytes(
        f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode() + request.content
    )
    parts = {}
    for part in message.iter_parts():
        parts.setdefault(part.get_param("name", header="content-disposition"), []).append(part)
    assert parts["file"][0].get_payload(decode=True) == binary
    assert parts["file"][0].get_content_type() == ("application/octet-stream" if use_model else "application/pdf")
    if not use_model:
        assert parts["file"][0].get_filename() == "letter.pdf"
        assert parts["file"][0]["X-Part"] == "custom"
    assert len(parts["attachments"]) == (1 if use_model else 2)
    assert all(part.get_payload(decode=True) == binary for part in parts["attachments"])
    assert parts["requestMetadata"][0].get_content_type() == "application/json"
    assert parts["requestMetadata"][0].get_filename() is None
    assert json.loads(parts["requestMetadata"][0].get_payload(decode=True)) == {"display-title": "Letter"}
    assert [part.get_payload(decode=True) for part in parts["tags"]] == [b"one", b"two"]
    assert parts["active"][0].get_payload(decode=True) == b"false"
    assert parts["display-name"][0].get_payload(decode=True) == b"a name"
    assert "omitted" not in parts


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("use_model", [False, True])
def test_generated_urlencoded_forms_honor_arrays_aliases_and_encodings(form_package, respx_mock, use_async, use_model):
    package_name, inline_schema = form_package
    data = {
        "tags": ["one", "two"],
        "codes": [1, 2],
        "active": False,
        "display-name": "a name & more",
        "address": {"city": "Melbourne", "country": "AU"},
        "omitted": None,
    }
    if use_model and not inline_schema:
        models = importlib.import_module(f"{package_name}.models")
        data = models.Form.model_validate(data)
    route = respx_mock.post("https://test.invalid/form").respond(204)
    assert _send(_client(package_name, use_async), use_async, "submit", data) is None
    request = route.calls.last.request
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(request.content.decode()) == {
        "tags": ["one", "two"],
        "codes": ["1|2"],
        "active": ["false"],
        "display-name": ["a name & more"],
        "city": ["Melbourne"],
        "country": ["AU"],
    }
