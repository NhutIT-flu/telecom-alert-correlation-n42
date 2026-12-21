import asyncio
import hashlib
import time
from uuid import uuid4

import pytest

from app.pipeline.device_cache import DeviceRegistryCache


class Store:
    def __init__(self):
        self.enabled = True
        self.fail = False

    def load_all(self):
        if self.fail:
            raise OSError("registry unavailable")
        return [
            {
                "id": uuid4(),
                "hostname": "router-a",
                "source_metadata": {
                    "registry_schema_version": 1,
                    "status": "active" if self.enabled else "disabled",
                    "channels": ["api", "udp"],
                    "allowed_ips": ["127.0.0.1"],
                    "auth": {"token_sha256": hashlib.sha256(b"secret").hexdigest()},
                },
            }
        ]


def test_expired_registry_rejects_rest_token_and_udp_then_recovers():
    store = Store()
    cache = DeviceRegistryCache(store, refresh_seconds=5, max_stale_seconds=30)
    asyncio.run(cache.reload_from_db())
    assert cache.token_device("secret") is not None
    assert cache.authorize_udp("127.0.0.1")

    store.enabled = False
    store.fail = True
    with pytest.raises(OSError):
        asyncio.run(cache.reload_from_db())
    cache._last_success_monotonic = time.monotonic() - 31
    assert cache.token_device("secret") is None
    assert not cache.authorize_udp("127.0.0.1")
    assert cache.telemetry()["status"] == "expired"
    assert cache.rejected.snapshot()[0]["reason"] == "registry_snapshot_expired"

    store.fail = False
    asyncio.run(cache.reload_from_db())
    assert cache.token_device("secret").status == "disabled"
    assert not cache.authorize_udp("127.0.0.1")
    assert cache.telemetry()["status"] == "fresh"
