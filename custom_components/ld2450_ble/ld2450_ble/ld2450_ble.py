"""Async BLE engine for the HLK-LD2450 mmWave radar.

Talks to the sensor over its FFF1 (notify) / FFF2 (write) characteristics via
``bleak`` 3.x and ``bleak-retry-connector``. Works behind an ESPHome Bluetooth
proxy: the :class:`BLEDevice` is refreshed from advertisements by the HA side
through :meth:`set_ble_device_and_advertisement_data`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import struct
from collections.abc import AsyncIterator, Callable
from dataclasses import replace

from bleak import BleakError
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakCharacteristicNotFoundError
from bleak_retry_connector import (
    BLEAK_RETRY_EXCEPTIONS as BLEAK_EXCEPTIONS,
)
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    establish_connection,
)

from .const import (
    ACK_TIMEOUT,
    CHARACTERISTIC_NOTIFY,
    CHARACTERISTIC_WRITE,
    CMD_ENABLE_CONFIG,
    CMD_END_CONFIG,
    CMD_HEADER,
    CMD_MULTI_TARGET,
    CMD_QUERY_AREA,
    CMD_QUERY_TARGET_MODE,
    CMD_QUERY_VERSION,
    CMD_RESTART,
    CMD_SINGLE_TARGET,
    CMD_TAIL,
    COMMAND_DELAY,
    DATA_TIMEOUT,
    DEFAULT_ATTEMPTS,
    FRAME_HEADER,
    FRAME_LENGTH,
    FRAME_TAIL,
    MAX_ACK_PAYLOAD,
    MULTI_TARGET_MODE,
    RECONNECT_MAX_DELAY,
    RECONNECT_MIN_DELAY,
    WRITE_CHUNK_SIZE,
)
from .exceptions import (
    CharacteristicMissingError,
    CommandRejectedError,
    DeviceStoppedError,
    LD2450BLEError,
)
from .models import (
    LD2450BLEConfig,
    LD2450BLEState,
    parse_area_config,
    parse_firmware_version,
    parse_target_frame,
    parse_target_mode,
)

_LOGGER = logging.getLogger(__name__)

# Everything a connect or a command can raise when the device misbehaves.
DEVICE_EXCEPTIONS = (*BLEAK_EXCEPTIONS, LD2450BLEError)

# Re-export for callers (config flow / __init__).
__all__ = [
    "BLEAK_EXCEPTIONS",
    "DEVICE_EXCEPTIONS",
    "LD2450BLE",
    "LD2450BLEConfig",
    "LD2450BLEState",
]


class LD2450BLE:
    """Connection manager and protocol handler for an LD2450 over BLE."""

    def __init__(
        self,
        ble_device: BLEDevice,
        advertisement_data: AdvertisementData | None = None,
    ) -> None:
        """Initialise the engine with a discovered BLE device."""
        self._ble_device = ble_device
        self._advertisement_data = advertisement_data
        self._client: BleakClientWithServiceCache | None = None
        self._connect_lock = asyncio.Lock()
        self._operation_lock = asyncio.Lock()
        self._buffer = bytearray()
        self._state = LD2450BLEState()
        self._config = LD2450BLEConfig(target_mode=MULTI_TARGET_MODE)
        self._stopped = False
        self._reconnect_task: asyncio.Task[None] | None = None
        self._advertisement_seen = asyncio.Event()
        self._watchdog: asyncio.TimerHandle | None = None
        self._last_data = 0.0
        # Command byte we are waiting on, and the future its ACK resolves.
        self._pending_ack: tuple[int, asyncio.Future[bytes]] | None = None
        self._callbacks: list[Callable[[], None]] = []
        self._disconnected_callbacks: list[Callable[[], None]] = []
        self._loop = asyncio.get_running_loop()

    # ------------------------------------------------------------------ props

    @property
    def name(self) -> str:
        """Return a human friendly name for the device."""
        return self._ble_device.name or self._ble_device.address

    @property
    def address(self) -> str:
        """Return the device's Bluetooth address."""
        return self._ble_device.address

    @property
    def rssi(self) -> int | None:
        """Return the last known RSSI, if available."""
        if self._advertisement_data:
            return self._advertisement_data.rssi
        return None

    @property
    def state(self) -> LD2450BLEState:
        """Return the latest decoded target state."""
        return self._state

    @property
    def config(self) -> LD2450BLEConfig:
        """Return the current device configuration."""
        return self._config

    @property
    def is_connected(self) -> bool:
        """Return True if a BLE connection is currently established."""
        return self._client is not None and self._client.is_connected

    # ------------------------------------------------------------- callbacks

    def register_callback(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register a callback fired whenever new target data was decoded."""
        self._callbacks.append(callback)

        def _unregister() -> None:
            self._callbacks.remove(callback)

        return _unregister

    def register_disconnected_callback(
        self, callback: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a callback fired when the device disconnects."""
        self._disconnected_callbacks.append(callback)

        def _unregister() -> None:
            self._disconnected_callbacks.remove(callback)

        return _unregister

    def _fire_callbacks(self) -> None:
        for callback in tuple(self._callbacks):
            callback()

    def _fire_disconnected_callbacks(self) -> None:
        for callback in tuple(self._disconnected_callbacks):
            callback()

    def set_ble_device_and_advertisement_data(
        self, ble_device: BLEDevice, advertisement_data: AdvertisementData
    ) -> None:
        """Update the cached BLE device/advertisement (from HA's BT manager)."""
        self._ble_device = ble_device
        self._advertisement_data = advertisement_data
        # The device is reachable again: cut a pending reconnect delay short.
        self._advertisement_seen.set()

    # -------------------------------------------------------------- lifecycle

    async def initialise(self) -> None:
        """Connect, subscribe to notifications and read the configuration."""
        await self._ensure_connected()
        await self._read_config()

    async def stop(self) -> None:
        """Disconnect for good; the instance cannot be reused afterwards."""
        _LOGGER.debug("%s: Stopping", self.name)
        self._stopped = True
        self._cancel_watchdog()
        if (task := self._reconnect_task) is not None:
            self._reconnect_task = None
            task.cancel()
            await asyncio.wait([task])
        async with self._connect_lock:
            client, self._client = self._client, None
            if client is not None:
                await self._disconnect_client(client)

    async def _disconnect_client(self, client: BleakClientWithServiceCache) -> None:
        """Disconnect a client, ignoring errors from an already dead link."""
        try:
            await client.disconnect()
        except BLEAK_EXCEPTIONS as err:
            _LOGGER.debug("%s: Error while disconnecting: %s", self.name, err)

    async def _ensure_connected(self) -> None:
        """Ensure a live connection with notifications running."""
        async with self._connect_lock:
            if self._stopped:
                raise DeviceStoppedError("Device is stopped")
            if self.is_connected:
                return
            _LOGGER.debug("%s: Connecting", self.name)
            client = await establish_connection(
                BleakClientWithServiceCache,
                self._ble_device,
                self.name,
                disconnected_callback=self._disconnected,
                max_attempts=DEFAULT_ATTEMPTS,
                use_services_cache=True,
                ble_device_callback=lambda: self._ble_device,
            )
            self._buffer.clear()
            try:
                await self._subscribe(client)
                if self._stopped:
                    raise DeviceStoppedError("Device was stopped while connecting")
                if not client.is_connected:
                    raise BleakError("Connection lost while subscribing")
            except BaseException:
                # Includes cancellation: never leave a half set-up connection
                # behind, it would occupy the sensor's only BLE slot.
                await self._disconnect_client(client)
                raise
            _LOGGER.debug("%s: Connected", self.name)
            self._client = client
            self._last_data = self._loop.time()
            self._arm_watchdog(DATA_TIMEOUT)

    async def _subscribe(self, client: BleakClientWithServiceCache) -> None:
        """Start notifications on the data characteristic."""
        try:
            await client.start_notify(CHARACTERISTIC_NOTIFY, self._notification_handler)
        except (BleakCharacteristicNotFoundError, KeyError, ValueError) as err:
            # The cached GATT table may be outdated; re-read it next time.
            with contextlib.suppress(*BLEAK_EXCEPTIONS):
                await client.clear_cache()
            raise CharacteristicMissingError(
                f"{CHARACTERISTIC_NOTIFY} characteristic missing"
            ) from err

    def _disconnected(self, client: BleakClientWithServiceCache) -> None:
        """Handle a dropped connection."""
        if client is not self._client:
            # Deliberate disconnect, or a connection that was already replaced.
            _LOGGER.debug("%s: Ignoring disconnect of old connection", self.name)
            return
        self._connection_lost()

    def _connection_lost(
        self, stale_client: BleakClientWithServiceCache | None = None
    ) -> None:
        """Forget the current connection and start reconnecting."""
        _LOGGER.debug("%s: Connection lost, scheduling reconnect", self.name)
        self._client = None
        self._cancel_watchdog()
        self._fire_disconnected_callbacks()
        if self._stopped or (
            self._reconnect_task is not None and not self._reconnect_task.done()
        ):
            return
        self._reconnect_task = self._loop.create_task(
            self._reconnect(stale_client), name="ld2450_ble reconnect"
        )

    async def _reconnect(
        self, stale_client: BleakClientWithServiceCache | None = None
    ) -> None:
        """Retry with backoff until the connection is back or we are stopped.

        A new advertisement ends the wait early, so a sensor that was unpowered
        for hours is picked up again within seconds.
        """
        if stale_client is not None:
            await self._disconnect_client(stale_client)
        delay = RECONNECT_MIN_DELAY
        while not self._stopped:
            try:
                await self._ensure_connected()
                await self._read_config()
            except DEVICE_EXCEPTIONS as err:
                _LOGGER.debug("%s: Reconnect failed: %s", self.name, err)
            except Exception:
                _LOGGER.exception("%s: Unexpected error on reconnect", self.name)
            if self.is_connected:
                return
            self._advertisement_seen.clear()
            await asyncio.sleep(RECONNECT_MIN_DELAY)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(delay - RECONNECT_MIN_DELAY):
                    await self._advertisement_seen.wait()
            delay = min(delay * 2, RECONNECT_MAX_DELAY)

    # ------------------------------------------------------------- watchdog

    def _arm_watchdog(self, delay: float) -> None:
        self._cancel_watchdog()
        self._watchdog = self._loop.call_later(delay, self._check_data)

    def _cancel_watchdog(self) -> None:
        if self._watchdog is not None:
            self._watchdog.cancel()
            self._watchdog = None

    def _check_data(self) -> None:
        """Recycle a connection that is up but no longer delivers data."""
        self._watchdog = None
        remaining = self._last_data + DATA_TIMEOUT - self._loop.time()
        if remaining > 0:
            self._arm_watchdog(remaining)
            return
        _LOGGER.debug("%s: No data for %s s, reconnecting", self.name, DATA_TIMEOUT)
        self._connection_lost(self._client)

    # --------------------------------------------------------------- notify

    def _notification_handler(
        self, _sender: BleakGATTCharacteristic, data: bytearray
    ) -> None:
        """Handle a GATT notification, extracting data and ACK frames."""
        self._buffer += data
        updated = False
        while True:
            starts = [
                idx
                for header in (FRAME_HEADER, CMD_HEADER)
                if (idx := self._buffer.find(header)) != -1
            ]
            if not starts:
                # Keep a possible partial header tail, drop the rest.
                if len(self._buffer) >= len(FRAME_HEADER):
                    del self._buffer[: -(len(FRAME_HEADER) - 1)]
                break
            del self._buffer[: min(starts)]
            is_ack = self._buffer.startswith(CMD_HEADER)
            if is_ack:
                if len(self._buffer) < 6:
                    break
                payload_length = int.from_bytes(self._buffer[4:6], "little")
                if payload_length > MAX_ACK_PAYLOAD:
                    del self._buffer[:1]
                    continue
                length = payload_length + 10
            else:
                length = FRAME_LENGTH
            if len(self._buffer) < length:
                break
            frame = bytes(self._buffer[:length])
            if not frame.endswith(CMD_TAIL if is_ack else FRAME_TAIL):
                # Header matched but tail did not: resync past this header.
                del self._buffer[:1]
                continue
            del self._buffer[:length]
            if is_ack:
                self._handle_ack(frame[6:-4])
            elif (state := parse_target_frame(frame)) is not None:
                self._state = state
                updated = True
        if updated:
            self._last_data = self._loop.time()
            self._fire_callbacks()

    def _handle_ack(self, body: bytes) -> None:
        """Resolve the pending command: cmd, 0x01, status (2), payload."""
        if self._pending_ack is None or len(body) < 4 or body[1] != 0x01:
            return
        command, future = self._pending_ack
        if body[0] != command or future.done():
            return
        if body[2] or body[3]:
            future.set_exception(
                CommandRejectedError(f"Command 0x{command:02X} was rejected")
            )
        else:
            future.set_result(body[4:])

    # -------------------------------------------------------------- commands

    async def _write(self, command: bytes) -> None:
        """Write a command, split to fit the smallest BLE packet.

        The module forwards the bytes to its UART, so the parts join up again.
        A frame longer than one packet would be dropped silently.
        """
        for start in range(0, len(command), WRITE_CHUNK_SIZE):
            if self._client is None:
                raise BleakError("Not connected")
            await self._client.write_gatt_char(
                CHARACTERISTIC_WRITE,
                command[start : start + WRITE_CHUNK_SIZE],
                response=False,
            )

    async def _command(self, command: bytes) -> bytes | None:
        """Send one command and return its ACK payload.

        Returns ``None`` if the sensor stays silent. Raises
        :class:`CommandRejectedError` if it reports a failure.
        """
        future: asyncio.Future[bytes] = self._loop.create_future()
        self._pending_ack = (command[6], future)
        try:
            await self._write(command)
            async with asyncio.timeout(ACK_TIMEOUT):
                return await future
        except TimeoutError:
            _LOGGER.debug("%s: No ACK for 0x%02X", self.name, command[6])
            return None
        finally:
            self._pending_ack = None

    @contextlib.asynccontextmanager
    async def _config_mode(self) -> AsyncIterator[bool]:
        """Hold the sensor in config mode; yields whether it acknowledged.

        The sensor sends no target data in config mode, so it must be left
        again even if a command in between failed.
        """
        async with self._operation_lock:
            await self._ensure_connected()
            try:
                acknowledged = await self._command(CMD_ENABLE_CONFIG) is not None
                await asyncio.sleep(COMMAND_DELAY)
                yield acknowledged
                await asyncio.sleep(COMMAND_DELAY)
            finally:
                if self.is_connected:
                    await self._write(CMD_END_CONFIG)

    async def _read_config(self) -> None:
        """Read firmware, tracking mode and area filter from the sensor.

        Best effort: a sensor that does not answer keeps the last known values.
        """
        try:
            async with self._config_mode() as acknowledged:
                if not acknowledged:
                    return
                version = await self._command(CMD_QUERY_VERSION)
                mode = await self._command(CMD_QUERY_TARGET_MODE)
                area = await self._command(CMD_QUERY_AREA)
        except DEVICE_EXCEPTIONS as err:
            _LOGGER.debug("%s: Reading the configuration failed: %s", self.name, err)
            return
        config = self._config
        if version and (fw_ver := parse_firmware_version(version)):
            config = replace(config, fw_ver=fw_ver)
        if mode and (target_mode := parse_target_mode(mode)):
            config = replace(config, target_mode=target_mode)
        if area and (parsed := parse_area_config(area)):
            config = replace(config, area_mode=parsed[0], area_vertices=parsed[1])
        self._config = config

    async def _send_config_command(self, command: bytes) -> None:
        """Send a write command inside the enable/end-config handshake."""
        async with self._config_mode() as acknowledged:
            if await self._command(command) is None:
                if acknowledged:
                    raise CommandRejectedError(
                        f"Command 0x{command[6]:02X} was not acknowledged"
                    )
                _LOGGER.warning(
                    "%s: Sensor did not acknowledge command 0x%02X; "
                    "the setting may not have been applied",
                    self.name,
                    command[6],
                )

    async def async_set_target_mode(self, mode: int) -> None:
        """Switch between single- and multi-target tracking."""
        command = CMD_MULTI_TARGET if mode == MULTI_TARGET_MODE else CMD_SINGLE_TARGET
        await self._send_config_command(command)
        self._config = replace(self._config, target_mode=mode)

    async def async_set_area(self, mode: int, vertices: tuple[int, ...]) -> None:
        """Configure the area filter (mode + 3 regions of two vertices)."""
        await self._send_config_command(self._build_area_command(mode, vertices))
        self._config = replace(
            self._config, area_mode=mode, area_vertices=tuple(vertices)
        )

    async def async_reboot(self) -> None:
        """Restart the sensor module.

        The sensor drops the connection and leaves config mode by itself, so
        no end-config command follows.
        """
        async with self._operation_lock:
            await self._ensure_connected()
            await self._command(CMD_ENABLE_CONFIG)
            await asyncio.sleep(COMMAND_DELAY)
            await self._command(CMD_RESTART)

    @staticmethod
    def _build_area_command(mode: int, vertices: tuple[int, ...]) -> bytes:
        """Build the area-filter command frame for command word 0x00C2."""
        body = b"\xc2\x00" + struct.pack("<H12h", mode, *vertices)
        return CMD_HEADER + struct.pack("<H", len(body)) + body + CMD_TAIL
