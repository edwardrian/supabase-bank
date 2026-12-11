from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import main


def test_publish_tariff_requires_operator_and_reuses_conversion_on_retry(monkeypatch):
    repo = Mock()
    repo.has_tariff_document.side_effect = [False, True, True]
    repo.publish_tariff_reference.side_effect = [
        RuntimeError("reference write failed"),
        {"id": "december"},
        {"id": "january"},
    ]
    converter = Mock(return_value="## Página 1\n\nInmobiliario 8.80%")
    monkeypatch.setattr(main, "convert_pdf_to_markdown", converter)
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(
        tariff_publish_token=SecretStr("operator-token"),
    ))
    monkeypatch.setitem(main.app.dependency_overrides, main.get_supabase_repo, lambda: repo)

    client = TestClient(main.app)
    route = "/api/documents/bank-tariffs"
    params = {
        "bank": "Banco Internacional", "country": "Ecuador",
        "effective_month": "2026-12", "provenance": "Copia aportada",
    }
    pdf = b"%PDF-fixture"
    headers = {"Content-Type": "application/pdf"}
    assert client.post(route, params=params, headers=headers, content=pdf).status_code == 401
    repo.has_tariff_document.assert_not_called()

    headers["Authorization"] = "Bearer operator-token"
    assert client.post(route, params=params, headers=headers, content=pdf).status_code == 502
    response = client.post(route, params=params, headers=headers, content=pdf)
    assert response.status_code == 200
    assert response.json() == {"id": "december"}
    response = client.post(
        route, params={**params, "effective_month": "2027-01"}, headers=headers, content=pdf,
    )
    assert response.json() == {"id": "january"}

    converter.assert_called_once_with(bytearray(pdf))
    digest = sha256(pdf).hexdigest()
    repo.save_tariff_document.assert_called_once_with(digest, "local", pdf, converter.return_value, None)
    references = [call.args[0] for call in repo.publish_tariff_reference.call_args_list]
    assert references[0] == references[1]
    assert [ref["effective_month"] for ref in references] == ["2026-12-01", "2026-12-01", "2027-01-01"]
    assert all(ref["sha256"] == digest and ref["bank_key"] == "banco internacional" for ref in references)
