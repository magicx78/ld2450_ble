"""Print the packages the installed Home Assistant pins for Bluetooth.

The test harness does not install the requirements of built-in integrations, and
their newest releases do not always fit the Home Assistant version under test.
Usage: pip install $(python scripts/ha_requirements.py)
"""

import json
from importlib.util import find_spec
from pathlib import Path

COMPONENTS = ("bluetooth", "bluetooth_adapters", "hassio", "usb")

root = Path(find_spec("homeassistant").submodule_search_locations[0], "components")
requirements: set[str] = set()
for component in COMPONENTS:
    manifest = json.loads((root / component / "manifest.json").read_text())
    requirements.update(manifest.get("requirements", []))
print(" ".join(sorted(requirements)))
