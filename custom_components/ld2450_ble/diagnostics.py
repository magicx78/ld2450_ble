"""Diagnostics support for the LD2450 BLE integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .models import LD2450BLEConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: LD2450BLEConfigEntry
) -> dict[str, Any]:
    """Return diagnostics; deliberately without the Bluetooth address."""
    if entry.state is not ConfigEntryState.LOADED:
        return {"options": dict(entry.options), "entry_state": entry.state.value}
    device = entry.runtime_data.device
    coordinator = entry.runtime_data.coordinator
    return {
        "options": dict(entry.options),
        "connection": {
            "state": coordinator.connection_state,
            "rssi": device.rssi,
            "last_seen": coordinator.last_seen,
            "last_disconnect": coordinator.last_disconnect,
            "disconnect_count": coordinator.disconnect_count,
            "reconnect_count": coordinator.reconnect_count,
            "online_duration": coordinator.online_duration,
            "offline_duration": coordinator.offline_duration,
        },
        "config": asdict(device.config),
        "targets": [asdict(target) for target in device.state.targets],
    }
