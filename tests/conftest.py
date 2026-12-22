"""Keep every test independent of the developer's instance and CLI profiles."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path: Path):
    for key in ("EZ_CODE_URL", "EZ_CODE_DAEMON_URL"):
        monkeypatch.delenv(key, raising=False)
    for key, name in (
        ("EZ_BENCH_DATA_DIR", "data"),
        ("EZ_BENCH_CONFIG_DIR", "config"),
        ("EZ_CODE_INSTANCE_ROOT", "ez-code"),
        ("HOME", "home"),
    ):
        monkeypatch.setenv(key, str(tmp_path / name))
