"""N42-16-DDL-RECOVERY-01: opt-in real TimescaleDB partial bootstrap drill."""

import os

import pytest

from tools.verify_n42_16_recovery import verify


@pytest.mark.skipif(os.environ.get("N42_RUN_DDL_RECOVERY") != "1", reason="Requires disposable Docker lab")
def test_partial_ddl_failure_and_recovery(tmp_path):
    result = verify(tmp_path / "recovery")
    assert result["result"] == "PASS"
