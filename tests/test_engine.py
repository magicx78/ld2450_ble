"""Tests for the BLE engine against a simulated sensor."""

from __future__ import annotations

import asyncio

import pytest
from bleak import BleakError

from custom_components.ld2450_ble.ld2450_ble import (
    LD2450BLE,
    CharacteristicMissingError,
    CommandRejectedError,
    DeviceStoppedError,
)
from custom_components.ld2450_ble.ld2450_ble import ld2450_ble as engine

from .conftest import make_advertisement, make_ble_device
from .fake_sensor import DATA_FRAME, FakeSensor


@pytest.fixture
async def device(sensor: FakeSensor):
    """An engine that is stopped on teardown."""
    dev = LD2450BLE(make_ble_device())
    yield dev
    await dev.stop()


async def _until(condition) -> None:
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.005)


async def test_reads_config_on_connect(device: LD2450BLE, sensor: FakeSensor) -> None:
    """The UI starts with what is stored on the sensor, not with defaults."""
    sensor.mode = 1
    await device.initialise()
    assert device.config.fw_ver == "V2.04.23101915"
    assert device.config.target_mode == 1
    assert device.config.area_mode == 1
    assert device.config.area_vertices[:4] == (-1500, 0, 1500, 3000)
    assert sensor.commands == [0xFF, 0xA0, 0x91, 0xC1, 0xFE]


async def test_silent_sensor_still_connects(
    device: LD2450BLE, sensor: FakeSensor
) -> None:
    """A module that never acknowledges keeps working with default config."""
    sensor.silent = True
    await device.initialise()
    assert device.is_connected
    await device.async_set_target_mode(1)
    assert device.config.target_mode == 1


async def test_reconnect_keeps_trying(device: LD2450BLE, sensor: FakeSensor) -> None:
    """Several failed rounds must not end the reconnect attempts."""
    await device.initialise()
    sensor.connect_errors = [BleakError("gone")] * 4
    drops: list[int] = []
    device.register_disconnected_callback(lambda: drops.append(1))
    sensor.client.drop()
    await _until(lambda: device.is_connected)
    assert sensor.connect_calls == 6
    assert drops == [1]


async def test_advertisement_ends_backoff(
    device: LD2450BLE, sensor: FakeSensor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A returning sensor is picked up without waiting for the full delay."""
    monkeypatch.setattr(engine, "RECONNECT_MAX_DELAY", 60)
    await device.initialise()
    monkeypatch.setattr(engine, "RECONNECT_MIN_DELAY", 0)
    real_timeout = asyncio.timeout
    monkeypatch.setattr(
        engine.asyncio, "timeout", lambda d: real_timeout(60 if d == 0 else d)
    )
    sensor.connect_errors = [BleakError("gone")]
    sensor.client.drop()
    await _until(lambda: sensor.connect_calls == 2)
    await asyncio.sleep(0.02)
    assert not device.is_connected
    device.set_ble_device_and_advertisement_data(
        make_ble_device(), make_advertisement()
    )
    await _until(lambda: device.is_connected)


async def test_silent_connection_is_recycled(
    device: LD2450BLE, sensor: FakeSensor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A connection without data is dropped and re-established."""
    monkeypatch.setattr(engine, "DATA_TIMEOUT", 0.05)
    await device.initialise()
    first = sensor.client
    await _until(lambda: len(sensor.clients) > 1)
    assert not first.is_connected


async def test_stop_cancels_reconnect(device: LD2450BLE, sensor: FakeSensor) -> None:
    """No connection may come back after stop (e.g. entry unloaded)."""
    await device.initialise()
    sensor.connect_errors = [BleakError("gone")]
    sensor.client.drop()
    await asyncio.sleep(0.005)
    await device.stop()
    calls = sensor.connect_calls
    await asyncio.sleep(0.1)
    assert sensor.connect_calls == calls
    assert not device.is_connected
    with pytest.raises(DeviceStoppedError):
        await device.async_reboot()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (KeyError("fff1"), CharacteristicMissingError),
        (BleakError("notify"), BleakError),
    ],
)
async def test_failed_subscribe_frees_connection(
    device: LD2450BLE, sensor: FakeSensor, error: Exception, expected: type
) -> None:
    """A half set-up connection must not be left occupying the sensor."""
    sensor.notify_error = error
    with pytest.raises(expected):
        await device.initialise()
    assert not sensor.client.is_connected
    assert not device.is_connected


async def test_rejected_command(device: LD2450BLE, sensor: FakeSensor) -> None:
    """A rejection is raised, config mode is left and state is unchanged."""
    await device.initialise()
    sensor.reject = {0x80}
    with pytest.raises(CommandRejectedError):
        await device.async_set_target_mode(1)
    assert device.config.target_mode == 2
    assert sensor.commands[-1] == 0xFE


async def test_unconfirmed_command(device: LD2450BLE, sensor: FakeSensor) -> None:
    """A sensor that normally answers but ignores a write is an error."""
    await device.initialise()
    sensor.ignore = {0xC2}
    with pytest.raises(CommandRejectedError):
        await device.async_set_area(2, (0,) * 12)
    assert device.config.area_mode == 1
    assert sensor.commands[-1] == 0xFE


async def test_area_survives_reconnect(device: LD2450BLE, sensor: FakeSensor) -> None:
    """The area command exceeds one BLE packet and must arrive complete."""
    await device.initialise()
    vertices = (-1000, 0, 1500, 2000, *([0] * 7), -300)
    await device.async_set_area(2, vertices)
    sensor.client.drop()
    await _until(lambda: device.is_connected and sensor.commands[-1] == 0xFE)
    assert device.config.area_mode == 2
    assert device.config.area_vertices == vertices


async def test_failed_write_leaves_config_mode(
    device: LD2450BLE, sensor: FakeSensor
) -> None:
    """The sensor sends no data in config mode, so it must always be left."""
    await device.initialise()
    sensor.write_error_on = 0xC2
    with pytest.raises(BleakError):
        await device.async_set_area(1, (0,) * 12)
    assert sensor.commands[-1] == 0xFE


async def test_reboot_sends_no_end_config(
    device: LD2450BLE, sensor: FakeSensor
) -> None:
    """The module restarts right away and cannot take another command."""
    await device.initialise()
    sensor.commands.clear()
    await device.async_reboot()
    assert sensor.commands == [0xFF, 0xA3]


async def test_fragmented_and_corrupt_stream(
    device: LD2450BLE, sensor: FakeSensor
) -> None:
    """Frames are found across notification borders and after garbage."""
    await device.initialise()
    updates: list[int] = []
    device.register_callback(lambda: updates.append(1))
    # Garbage, an ACK header with an absurd length, then a split data frame.
    sensor.client.notify(b"\x01\x02\xfd\xfc\xfb\xfa\xff\xff" + DATA_FRAME[:11])
    assert not updates
    sensor.client.notify(DATA_FRAME[11:])
    assert updates == [1]
    assert device.state.targets[0].x == -782
