"""Test-suite wide fixtures."""

import pytest


@pytest.fixture(autouse=True)
def _own_dev_mode_file(monkeypatch, tmp_path):
    """Dev mode is a file in the server's data folder; the dev PC may have it switched on. Every test gets its own
    (absent, so off) file, so the PC's setting never changes what a test sees."""
    monkeypatch.setenv("DEV_MODE_FILE", str(tmp_path / "dev_mode.json"))
    yield
