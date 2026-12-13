"""Common utils"""

import json
from datetime import datetime
from types import SimpleNamespace

from pytest_homeassistant_custom_component.common import load_fixture


def load_backups(fixture="backups.json"):
    """Load a fixture as objects shaped like aiohasupervisor Backup models."""
    raw = json.loads(load_fixture(fixture))["data"]["backups"]
    return [
        SimpleNamespace(slug=b["slug"], date=datetime.fromisoformat(b["date"]))
        for b in raw
    ]
