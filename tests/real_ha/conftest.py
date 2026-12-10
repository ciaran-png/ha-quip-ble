"""pytest harness for tests/real_ha against a real Home Assistant core.

Needs homeassistant and pytest-homeassistant-custom-component installed.
The plain unittest run skips this folder (it has no __init__.py).
Run from the repository root:

    python -c "import homeassistant, sys, pytest; sys.exit(pytest.main(['-q', 'tests/real_ha']))"

Importing homeassistant first avoids an httpx import-order error in 2026.11.
"""

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def no_deprecated_calls(caplog):
    """Fail on any deprecation report Home Assistant logs for this integration."""
    yield
    hits = [
        r.getMessage()
        # caplog.records here would hold the teardown phase only.
        for r in caplog.get_records("setup") + caplog.get_records("call")
        if "quip_ble" in r.getMessage() and "deprecated" in r.getMessage()
    ]
    assert hits == [], hits
