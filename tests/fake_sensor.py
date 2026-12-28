"""An in-memory LD2450 that speaks the command protocol over a fake client."""

from __future__ import annotations

import asyncio
import struct
from typing import Any

from bleak import BleakError

DATA_FRAME = bytes.fromhex(
    "AAFF03000E034C84EC0064000000000000000000000000000000000055CC"
)


class FakeSensor:
    """The radar module; keeps its configuration across connections."""

    def __init__(self) -> None:
        self.mode = 2
        self.area = struct.pack("<H12h", 1, -1500, 0, 1500, 3000, *([0] * 8))
        self.silent = False  # True: never acknowledge anything
        self.reject: set[int] = set()
        self.ignore: set[int] = set()
        self.connect_errors: list[Exception] = []
        self.notify_error: Exception | None = None
        self.write_error_on: int | None = None
        self.commands: list[int] = []
        self.clients: list[FakeClient] = []
        self.connect_calls = 0

    @property
    def client(self) -> FakeClient:
        """The most recent client."""
        return self.clients[-1]

    async def establish_connection(
        self, _cls: Any, _device: Any, _name: str, disconnected_callback, **_kwargs: Any
    ) -> FakeClient:
        """Stand-in for ``bleak_retry_connector.establish_connection``."""
        self.connect_calls += 1
        await asyncio.sleep(0)
        if self.connect_errors:
            raise self.connect_errors.pop(0)
        self.clients.append(FakeClient(self, disconnected_callback))
        return self.client

    def answer(self, command: int, value: bytes) -> bytes | None:
        """Return the ACK frame for a command."""
        self.commands.append(command)
        if self.silent or command in self.ignore:
            return None
        payload = b""
        if command in self.reject:
            status = b"\x01\x00"
        else:
            status = b"\x00\x00"
            if command == 0xFF:
                payload = b"\x01\x00\x40\x00"
            elif command == 0xA0:
                payload = bytes.fromhex("0000040215191023")
            elif command == 0x91:
                payload = bytes([self.mode, 0])
            elif command == 0xC1:
                payload = self.area
            elif command == 0x80:
                self.mode = 1
            elif command == 0x90:
                self.mode = 2
            elif command == 0xC2:
                self.area = value
        body = bytes([command, 1]) + status + payload
        return (
            b"\xfd\xfc\xfb\xfa"
            + struct.pack("<H", len(body))
            + body
            + b"\x04\x03\x02\x01"
        )


class FakeClient:
    """Minimal BleakClient replacement."""

    def __init__(self, sensor: FakeSensor, disconnected_callback) -> None:
        self.sensor = sensor
        self.is_connected = True
        self._disconnected_callback = disconnected_callback
        self._notify = None
        self._received = b""

    async def start_notify(self, _char: str, handler) -> None:
        """Subscribe."""
        if self.sensor.notify_error is not None:
            raise self.sensor.notify_error
        self._notify = handler

    async def clear_cache(self) -> bool:
        """Clear the GATT cache."""
        return True

    async def write_gatt_char(self, _char: str, data: bytes, response: bool) -> None:
        """Receive a command and answer in two notifications."""
        is_start = data.startswith(b"\xfd\xfc\xfb\xfa")
        if not self.is_connected or (
            is_start and data[6] == self.sensor.write_error_on
        ):
            raise BleakError("write failed")
        if len(data) > 20:
            return  # does not fit the MTU: lost without an error
        self._received += data
        if not self._received.endswith(b"\x04\x03\x02\x01"):
            return
        data, self._received = self._received, b""
        if ack := self.sensor.answer(data[6], data[8:-4]):
            self.notify(ack[:7])
            self.notify(ack[7:])

    def notify(self, data: bytes) -> None:
        """Push a notification to the integration."""
        self._notify(None, bytearray(data))

    def drop(self) -> None:
        """Lose the connection."""
        if self.is_connected:
            self.is_connected = False
            self._disconnected_callback(self)

    async def disconnect(self) -> None:
        """Disconnect on request."""
        self.drop()
