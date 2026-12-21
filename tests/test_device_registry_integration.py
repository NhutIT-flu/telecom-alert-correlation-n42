import hashlib

import pytest

from app.schemas.device_registry import DeviceCreateRequest, DeviceUpdateRequest
from app.store.device_registry import DeviceRegistryStore, DeviceConflictError
from tests.test_postgres_correlation_integration import isolated_db as _isolated_db


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def test_create_rotate_soft_disable_and_ip_reclaim(isolated_db):
    store = DeviceRegistryStore(connection=isolated_db)
    row, token = store.create(DeviceCreateRequest(hostname="router-a", allowed_ips=["127.0.0.1"]), "prototype-admin")
    assert token.startswith("n42_dev_") and len(token) == 51
    assert row["source_metadata"]["auth"]["token_sha256"] == hashlib.sha256(token.encode()).hexdigest()
    with pytest.raises(DeviceConflictError):
        store.create(DeviceCreateRequest(hostname="router-b", allowed_ips=["127.0.0.1"]), "prototype-admin")
    store.update(row["id"], DeviceUpdateRequest(status="disabled"), "prototype-admin")
    other, _ = store.create(DeviceCreateRequest(hostname="router-b", allowed_ips=["127.0.0.1"]), "prototype-admin")
    with pytest.raises(DeviceConflictError):
        store.update(row["id"], DeviceUpdateRequest(status="active"), "prototype-admin")
    rotated, next_token = store.rotate(other["id"], "prototype-admin")
    assert next_token != token
    assert rotated["source_metadata"]["auth"]["token_sha256"] == hashlib.sha256(next_token.encode()).hexdigest()
    assert len(store.load_all()) == 2


def test_patch_validates_resulting_channel_ip_combination(isolated_db):
    store = DeviceRegistryStore(connection=isolated_db)
    row, _ = store.create(DeviceCreateRequest(hostname="api-only", channels=["api"]), "prototype-admin")
    with pytest.raises(ValueError):
        store.update(row["id"], DeviceUpdateRequest(channels=["udp"]), "prototype-admin")
    assert store.get(row["id"])["source_metadata"]["channels"] == ["api"]
