from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pypdf import PdfWriter

from app import main
from app.auth import get_supabase_repo
from app.models import AuthenticatedUser
from app.services import llamaparse

ROUTE = "/api/documents/pdf-to-markdown?provider=llamaparse"
HEADERS = {"Authorization": "Bearer test-session", "Content-Type": "application/pdf"}


@pytest.fixture
def client(monkeypatch):
    repo = SimpleNamespace(verify_jwt=lambda _: AuthenticatedUser(id="test", email="test@example.com"))
    monkeypatch.setitem(main.app.dependency_overrides, get_supabase_repo, lambda: repo)
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(llama_cloud_api_key=SecretStr("test-key")))
    return TestClient(main.app)


@pytest.fixture
def pdf():
    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=400, height=400)
    writer.add_blank_page(width=400, height=400)
    writer.write(output)
    return output.getvalue()


def mock_vendor(monkeypatch, handler):
    client_class = httpx.AsyncClient
    monkeypatch.setattr(
        llamaparse.httpx, "AsyncClient",
        lambda **kwargs: client_class(transport=httpx.MockTransport(handler), **kwargs),
    )
    monkeypatch.setattr(llamaparse, "POLL_INTERVAL_SECONDS", 0)


def test_llamaparse_download_keeps_pages_and_billing(monkeypatch, client, pdf):
    statuses = iter(["RUNNING", "COMPLETED"])
    table = '<table><tr><th colspan="2">Tasa de interés</th></tr></table>'

    def vendor(request):
        assert request.headers["authorization"] == "Bearer test-key"
        if request.method == "POST":
            assert str(request.url) == f"{llamaparse.BASE_URL}/upload"
            assert request.headers["content-type"].startswith("multipart/form-data;")
            assert b'name="configuration"' in request.content
            assert b'"tier": "agentic"' in request.content
            assert b'"languages": ["es", "en"]' in request.content
            assert pdf in request.content
            return httpx.Response(200, json={"id": "job-123", "status": "PENDING"})
        assert str(request.url).split("?")[0] == f"{llamaparse.BASE_URL}/job-123"
        assert request.url.params["expand"] == "markdown,usage"
        status = next(statuses)
        if status == "RUNNING":
            return httpx.Response(200, json={"job": {"status": status}})
        return httpx.Response(200, json={
            "job": {"status": status, "usage": {"credits": 20.0}},
            "markdown": {"pages": [
                {"page_number": 2, "success": False, "error": "test failure"},
                {"page_number": 1, "success": True, "markdown": table, "footer": "* Valores referenciales"},
            ]},
        })

    mock_vendor(monkeypatch, vendor)
    response = client.post(ROUTE, headers=HEADERS, content=pdf)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert response.headers["x-llamaparse-job-id"] == "job-123"
    assert response.headers["x-llamaparse-credits"] == "20.0"
    assert response.headers["server-timing"].startswith("pdf;dur=")
    assert response.text == (
        f"## Página 1\n\n{table}\n\n* Valores referenciales\n\n"
        "## Página 2\n\n> LlamaParse no pudo extraer el contenido de esta página.\n"
    )


@pytest.mark.parametrize(("error", "expected"), [(httpx.ReadTimeout, 504), (httpx.ConnectError, 502)])
def test_llamaparse_network_error(monkeypatch, client, pdf, error, expected):
    def vendor(request):
        raise error("test failure", request=request)

    mock_vendor(monkeypatch, vendor)
    assert client.post(ROUTE, headers=HEADERS, content=pdf).status_code == expected


def test_llamaparse_validates_before_upload(monkeypatch, client):
    def vendor(request):
        pytest.fail("invalid PDFs must not be sent to LlamaParse")

    mock_vendor(monkeypatch, vendor)
    assert client.post(ROUTE, headers=HEADERS, content=b"invalid").status_code == 422
