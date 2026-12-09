import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

main = importlib.import_module("app.main")


@pytest.mark.parametrize("catalog_state", ["missing", "invalid"])
def test_api_startup_does_not_read_draft_rule_catalog(monkeypatch, catalog_state):
    original = Path.read_bytes
    reads = []

    def draft_bytes(path):
        if path.name == "rules.yaml":
            reads.append(path)
            if catalog_state == "missing":
                raise FileNotFoundError(path)
            return b'version: "invalid"\nrules: []\n'
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", draft_bytes)
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    application = main.FastAPI(lifespan=main.lifespan)
    application.include_router(main.health_router, prefix="/api")
    with TestClient(application) as client:
        assert client.get("/api/health").json()["status"] == "UP"
        assert not hasattr(application.state, "rule_configuration")
    assert reads == []
