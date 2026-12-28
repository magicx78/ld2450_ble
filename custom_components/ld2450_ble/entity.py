"""Base entity for the LD2450 BLE integration."""

from __future__ import annotations

from collections.abc import Awaitable

from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import LD2450BLECoordinator
from .ld2450_ble import DEVICE_EXCEPTIONS, LD2450BLE


class LD2450BLEEntity(CoordinatorEntity[LD2450BLECoordinator]):
    """Base entity that ties all platforms to one device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: LD2450BLECoordinator, key: str) -> None:
        """Initialise the entity with a stable unique id."""
        super().__init__(coordinator)
        address = coordinator.device.address
        self._attr_unique_id = f"{address}_{key}"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, address)},
            identifiers={(DOMAIN, address)},
            name=coordinator.config_entry.title,
            manufacturer="HiLink",
            model="LD2450",
            sw_version=coordinator.device.config.fw_ver or None,
        )

    @property
    def available(self) -> bool:
        """Return True only while the device is connected."""
        return self.coordinator.connected and super().available

    @property
    def device(self) -> LD2450BLE:
        """Shortcut to the BLE device handle."""
        return self.coordinator.device

    async def _async_send(self, command: Awaitable[None]) -> None:
        """Run a device command and report failures as a readable error."""
        try:
            await command
        except DEVICE_EXCEPTIONS as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err) or type(err).__name__},
            ) from err
        finally:
            self.coordinator.async_update_listeners()


class LD2450BLEDiagnosticEntity(LD2450BLEEntity):
    """Base for connectivity-diagnostic entities.

    Unlike the regular entities, these must stay available even when the
    device is offline so they can report the connection status.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """Diagnostic entities remain available regardless of connection."""
        return self.coordinator.last_update_success
