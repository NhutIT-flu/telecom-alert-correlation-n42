"""Read-only rule contract, independent of worker ownership and DB availability."""

from datetime import datetime, timezone
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from app.main import create_app
from app.api.rules import rule_store
from app.store.rule_read import RuleStoreUnavailable


class Store:
    def rules(self, limit, after):
        return [{"rule_key": "interface_link_flap", "name": "Link Flap", "enabled_revision": "1"}]

    def revisions(self, key, limit, after):
        return [self.detail(key, "1")] if key == "interface_link_flap" else None

    def detail(self, key, version):
        if key != "interface_link_flap" or version != "1":
            return None
        return dict(
            id=UUID(int=38),
            rule_key=key,
            version=version,
            name="Link Flap",
            handler_key="link_flap",
            handler_revision="1",
            definition={},
            alert_severity=4,
            enabled=True,
            activated_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
            created_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
        )


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_RULE_READ_API", "true")
    app = create_app()
    app.dependency_overrides[rule_store] = lambda: Store()
    yield TestClient(app)
    app.dependency_overrides.pop(rule_store, None)


def test_read_rules_and_detail(client):
    response = client.get("/api/v1/rules")
    assert response.status_code == 200
    assert response.json()["items"][0]["enabled_revision"] == "1"
    assert response.json()["has_more"] is False
    detail = client.get("/api/v1/rules/interface_link_flap/revisions/1")
    assert detail.status_code == 200
    assert detail.json()["definition"] == {}
    assert "runtime_version" not in detail.json()
    assert client.get("/api/v1/rules/interface_link_flap/revisions").status_code == 200


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "cursor=broken", "limit=true"])
def test_bad_page(client, query):
    assert client.get(f"/api/v1/rules?{query}").status_code == 422


def test_missing_and_unavailable(client):
    assert client.get("/api/v1/rules/missing/revisions").status_code == 404
    assert client.get("/api/v1/rules/interface_link_flap/revisions/2").status_code == 404

    class Unavailable(Store):
        def rules(self, limit, after):
            raise RuleStoreUnavailable()

    client.app.dependency_overrides[rule_store] = lambda: Unavailable()
    response = client.get("/api/v1/rules")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "RULE_STORE_UNAVAILABLE"


@pytest.mark.parametrize("method", ["post", "patch", "put", "delete"])
def test_no_write_api(client, method):
    assert getattr(client, method)("/api/v1/rules").status_code == 405
    assert getattr(client, method)("/api/v1/rules/interface_link_flap/revisions/1").status_code == 405
    assert getattr(client, method)("/api/v1/rules/interface_link_flap/revisions/1/activate").status_code == 404


def test_cursor_page_and_scope(client):
    class Pages(Store):
        def rules(self, limit, after):
            rows = [{"rule_key": key, "name": key, "enabled_revision": None} for key in ("a", "b", "c")]
            return [r for r in rows if after is None or r["rule_key"] > after[0]][: limit + 1]

    client.app.dependency_overrides[rule_store] = lambda: Pages()
    first = client.get("/api/v1/rules?limit=1").json()
    assert first["has_more"] is True
    second = client.get("/api/v1/rules", params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert second["items"][0]["rule_key"] == "b"
    assert (
        client.get("/api/v1/rules/interface_link_flap/revisions", params={"cursor": first["next_cursor"]}).status_code
        == 422
    )


def test_unconfigured_store_and_openapi_are_read_only(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_RULE_READ_API", "true")
    app = create_app()
    monkeypatch.delenv("N42_DATABASE_DSN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    response = TestClient(app).get("/api/v1/rules")
    assert response.status_code == 503
    paths = app.openapi()["paths"]
    rule_paths = {key: operations for key, operations in paths.items() if key.startswith("/api/v1/rules")}
    assert len(rule_paths) == 3
    assert all(set(operations) == {"get"} for operations in rule_paths.values())


def test_rule_read_api_is_not_registered_by_default(monkeypatch):
    monkeypatch.delenv("N42_ENABLE_RULE_READ_API", raising=False)
    application = create_app()
    assert TestClient(application).get("/api/v1/rules").status_code == 404
    assert not any(path.startswith("/api/v1/rules") for path in application.openapi()["paths"])
