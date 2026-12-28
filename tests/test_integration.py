"""End-to-end tests: Home Assistant entities on a simulated sensor."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ld2450_ble.const import (
    CONF_ENABLE_RMM,
    DOMAIN,
    STALE_TIMEOUT,
    UPDATE_DEBOUNCE,
)
from custom_components.ld2450_ble.diagnostics import async_get_config_entry_diagnostics

from .conftest import ADDRESS, NAME, make_ble_device
from .fake_sensor import DATA_FRAME, FakeSensor


@pytest.fixture
async def entry(hass: HomeAssistant, sensor: FakeSensor):
    """A loaded config entry, unloaded on teardown."""
    hass.config.components.add("bluetooth_adapters")
    mock_entry = MockConfigEntry(
        domain=DOMAIN, title=NAME, unique_id=ADDRESS, data={CONF_ADDRESS: ADDRESS}
    )
    mock_entry.add_to_hass(hass)
    pkg = "custom_components.ld2450_ble"
    bluetooth = "homeassistant.components.bluetooth"
    with (
        patch(f"{pkg}.close_stale_connections_by_address", AsyncMock()),
        patch(
            f"{bluetooth}.async_ble_device_from_address",
            return_value=make_ble_device(),
        ),
        patch(f"{bluetooth}.async_register_callback", return_value=lambda: None),
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()
        yield mock_entry
        if mock_entry.state is ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(mock_entry.entry_id)
        assert not sensor.client.is_connected


async def _push(hass: HomeAssistant, sensor: FakeSensor) -> None:
    sensor.client.notify(DATA_FRAME)
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=UPDATE_DEBOUNCE + 0.5)
    )
    await hass.async_block_till_done()


def _entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{ADDRESS}_{key}"
    )
    assert entity_id is not None
    return entity_id


async def test_entities_follow_data(
    hass: HomeAssistant, entry: MockConfigEntry, sensor: FakeSensor
) -> None:
    """Pushed frames reach the entities; stale data makes them unavailable."""
    presence = _entity_id(hass, "binary_sensor", "any_presence")
    connected = _entity_id(hass, "binary_sensor", "ble_connected")
    assert hass.states.get(presence).state == STATE_UNAVAILABLE

    await _push(hass, sensor)
    assert hass.states.get(presence).state == "on"
    assert hass.states.get(connected).state == "on"
    area_mode = _entity_id(hass, "select", "area_mode")
    assert hass.states.get(area_mode).state == "monitor"

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=STALE_TIMEOUT + 5)
    )
    await hass.async_block_till_done()
    assert hass.states.get(presence).state == STATE_UNAVAILABLE


async def test_failed_command_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, sensor: FakeSensor
) -> None:
    """A rejected command surfaces as an error; the switch keeps its state."""
    await _push(hass, sensor)
    sensor.reject = {0x80}
    switch = _entity_id(hass, "switch", "multi_target")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": switch}, blocking=True
        )
    assert hass.states.get(switch).state == "on"

    sensor.reject = set()
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch}, blocking=True
    )
    assert hass.states.get(switch).state == "off"
    assert sensor.mode == 1


async def test_last_seen_is_not_written_per_packet(
    hass: HomeAssistant, entry: MockConfigEntry, sensor: FakeSensor
) -> None:
    """High-frequency diagnostics must not flood the recorder."""
    last_seen = _entity_id(hass, "sensor", "last_seen")
    await _push(hass, sensor)
    first = hass.states.get(last_seen).state
    await _push(hass, sensor)
    await _push(hass, sensor)
    assert hass.states.get(last_seen).state == first


async def test_rmm_option_on_existing_entry(
    hass: HomeAssistant, entry: MockConfigEntry, sensor: FakeSensor
) -> None:
    """Toggling the option works after the entities were first registered."""
    registry = er.async_get(hass)
    x = _entity_id(hass, "sensor", "target1_x")
    y = _entity_id(hass, "sensor", "target1_y")
    registry.async_update_entity(y, disabled_by=er.RegistryEntryDisabler.USER)
    assert registry.async_get(x).disabled_by is er.RegistryEntryDisabler.INTEGRATION

    async def _toggle(value: bool) -> None:
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(
            flow["flow_id"], {CONF_ENABLE_RMM: value}
        )
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED

    await _toggle(True)
    assert registry.async_get(x).disabled_by is None
    assert registry.async_get(y).disabled_by is er.RegistryEntryDisabler.USER
    count = _entity_id(hass, "sensor", "presence_target_count")
    await _push(hass, sensor)
    assert hass.states.get(x).state == "-782"
    assert hass.states.get(count).state == "1"

    await _toggle(False)
    assert registry.async_get(x).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert registry.async_get(count) is None


async def test_diagnostics_hide_the_address(
    hass: HomeAssistant, entry: MockConfigEntry, sensor: FakeSensor
) -> None:
    """The download holds state and config, but no Bluetooth address."""
    await _push(hass, sensor)
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["config"]["fw_ver"] == "V2.04.23101915"
    assert data["connection"]["state"] == "connected"
    assert ADDRESS not in json.dumps(data, default=str)


async def test_missing_characteristic_retries(
    hass: HomeAssistant, entry: MockConfigEntry, sensor: FakeSensor
) -> None:
    """A failed setup is retried and leaves no connection behind."""
    sensor.notify_error = KeyError("fff1")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not sensor.client.is_connected
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["entry_state"] == "setup_retry"
