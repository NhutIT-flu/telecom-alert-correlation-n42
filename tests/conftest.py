"""Explicit profile approval for synthetic BGP fixtures, never application defaults."""

import pytest


@pytest.fixture(autouse=True)
def bgp_lab_test_devices(request, monkeypatch):
    if request.node.path.name.startswith("test_bgp") or request.node.path.name == "test_rule_completeness_postgres.py":
        monkeypatch.setenv(
            "N42_BGP_LAB_DEVICE_IDS",
            "00000000-0000-0000-0000-000000000001,00000000-0000-4000-8000-000000000001",
        )
