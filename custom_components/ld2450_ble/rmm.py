"""Radar Map Manager support: keep the entity registry in line with the option."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

COORDINATE_SUFFIXES = tuple(
    f"_target{target}_{axis}" for target in (1, 2, 3) for axis in ("x", "y")
)
COUNT_SUFFIX = "_presence_target_count"


@callback
def async_sync_rmm_entities(
    hass: HomeAssistant, entry: ConfigEntry, *, enabled: bool
) -> None:
    """Enable or disable the coordinate sensors of an already set-up device.

    Home Assistant applies ``entity_registry_enabled_default`` only when an
    entity is registered for the first time, so toggling the option later needs
    an explicit registry update. Entities disabled by the user stay disabled.
    """
    registry = er.async_get(hass)
    integration = er.RegistryEntryDisabler.INTEGRATION
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.unique_id.endswith(COUNT_SUFFIX):
            if not enabled:
                registry.async_remove(entity.entity_id)
        elif entity.unique_id.endswith(COORDINATE_SUFFIXES):
            if enabled and entity.disabled_by is integration:
                registry.async_update_entity(entity.entity_id, disabled_by=None)
            elif not enabled and entity.disabled_by is None:
                registry.async_update_entity(entity.entity_id, disabled_by=integration)
