"""Minimal Bumble GATT server emulating Microbit More v2."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import BinaryIO

from bumble.core import UUID
from bumble.device import Connection, Device, DeviceConfiguration
from bumble.gatt import Characteristic, CharacteristicValue, Service
from bumble.hci import Address
from bumble.host import Host
from bumble.snoop import BtSnooper
from bumble.transport.common import TransportSink, TransportSource

from . import protocol
from .device_model import VirtualMicrobitModel

logger = logging.getLogger(__name__)


class VirtualMicrobitServer:
    """Bumble-backed virtual micro:bit peripheral implementing the MM_SERVICE GATT profile."""

    def __init__(
        self,
        name: str = "BBC micro:bit [dbg]",
        address: str = "F0:F1:F2:F3:F4:55",
        hardware: int = protocol.HardwareVersion.MICROBIT_V2,
        snoop_path: Path | None = None,
        model: VirtualMicrobitModel | None = None,
    ) -> None:
        self.name = name
        self.address = address
        self.model = model if model is not None else VirtualMicrobitModel(hardware=hardware)
        self.hardware = self.model.hardware
        self.snoop_path = snoop_path
        self.advertising_data = protocol.build_advertising_data(name)
        self.scan_response_data = protocol.build_scan_response_data()

        self.device: Device | None = None
        self._snoop_file: BinaryIO | None = None
        self.received_commands: list[bytes] = []
        self.read_counts: dict[str, int] = {
            "COMMAND": 0,
            "STATE": 0,
            "MOTION": 0,
            "ANALOG_0": 0,
            "ANALOG_1": 0,
            "ANALOG_2": 0,
        }

        self._build_gatt_service()

    def _build_gatt_service(self) -> None:
        self.command_ch = Characteristic(
            UUID(protocol.COMMAND_CH_UUID),
            (
                Characteristic.Properties.READ
                | Characteristic.Properties.WRITE
                | Characteristic.Properties.WRITE_WITHOUT_RESPONSE
            ),
            Characteristic.READABLE | Characteristic.WRITEABLE,
            CharacteristicValue(
                read=self._on_read_command,
                write=self._on_write_command,
            ),
        )
        self.state_ch = Characteristic(
            UUID(protocol.STATE_CH_UUID),
            Characteristic.Properties.READ,
            Characteristic.READABLE,
            CharacteristicValue(read=self._on_read_state),
        )
        self.motion_ch = Characteristic(
            UUID(protocol.MOTION_CH_UUID),
            Characteristic.Properties.READ,
            Characteristic.READABLE,
            CharacteristicValue(read=self._on_read_motion),
        )
        self.pin_event_ch = Characteristic(
            UUID(protocol.PIN_EVENT_CH_UUID),
            Characteristic.Properties.READ | Characteristic.Properties.NOTIFY,
            Characteristic.READABLE,
            bytes(protocol.NOTIFY_CH_SIZE),
        )
        self.action_event_ch = Characteristic(
            UUID(protocol.ACTION_EVENT_CH_UUID),
            Characteristic.Properties.READ | Characteristic.Properties.NOTIFY,
            Characteristic.READABLE,
            bytes(protocol.NOTIFY_CH_SIZE),
        )
        self.analog_in_chs = [
            Characteristic(
                UUID(uuid_str),
                Characteristic.Properties.READ,
                Characteristic.READABLE,
                CharacteristicValue(read=self._make_analog_reader(pin_idx)),
            )
            for pin_idx, uuid_str in enumerate(protocol.ANALOG_IN_CH_UUIDS)
        ]
        self.message_ch = Characteristic(
            UUID(protocol.MESSAGE_CH_UUID),
            Characteristic.Properties.READ | Characteristic.Properties.NOTIFY,
            Characteristic.READABLE,
            bytes(protocol.NOTIFY_CH_SIZE),
        )

        characteristics = [
            self.command_ch,
            self.state_ch,
            self.motion_ch,
            self.pin_event_ch,
            self.action_event_ch,
            *self.analog_in_chs,
        ]
        if self.hardware == protocol.HardwareVersion.MICROBIT_V2:
            characteristics.append(self.message_ch)

        self.service = Service(UUID(protocol.SERVICE_UUID), characteristics)

    def _make_config(self) -> DeviceConfiguration:
        return DeviceConfiguration(
            name=self.name,
            address=Address(self.address),
            advertising_data=self.advertising_data,
            scan_response_data=self.scan_response_data,
            advertising_interval_min=100,
            advertising_interval_max=100,
        )

    def attach_hci(self, hci_source: TransportSource, hci_sink: TransportSink) -> Device:
        """Bind the virtual GATT server to a physical or virtual HCI transport."""
        device = Device.from_config_with_hci(self._make_config(), hci_source, hci_sink)
        self._configure_device(device)
        return device

    def attach_host(self, host: Host) -> Device:
        """Bind the virtual GATT server to an existing Bumble Host (e.g. LocalLink)."""
        device = Device(config=self._make_config(), host=host)
        self._configure_device(device)
        return device

    def _configure_device(self, device: Device) -> None:
        self.device = device
        device.add_services([self.service])
        device.on("connection", self._on_connection)
        device.on("disconnection", self._on_disconnection)

    def _on_connection(self, connection: Connection) -> None:
        self.model.on_connected()
        logger.info("BLE connected: peer=%s handle=0x%04x", connection.peer_address, connection.handle)

    def _on_disconnection(self, connection: Connection, reason: int) -> None:
        logger.info(
            "BLE disconnected: peer=%s handle=0x%04x reason=0x%02x",
            connection.peer_address,
            connection.handle,
            reason,
        )

    def _on_read_command(self, connection: Connection) -> bytes:
        self.read_counts["COMMAND"] += 1
        resp = self.model.encode_config()
        logger.info(
            "READ COMMAND_CH (#%d) peer=%s hw=%s len=%d",
            self.read_counts["COMMAND"],
            connection.peer_address,
            self.hardware.name,
            len(resp),
        )
        return resp

    def _on_write_command(self, connection: Connection, value: bytes) -> None:
        payload = bytes(value)
        self.received_commands.append(payload)
        parsed = self.model.apply_command(payload)
        logger.info(
            "WRITE COMMAND_CH peer=%s group=%s sub=%s ok=%s len=%d details=%s",
            connection.peer_address,
            parsed.get("group"),
            parsed.get("subcommand"),
            parsed.get("ok"),
            len(payload),
            {
                k: v
                for k, v in parsed.items()
                if k not in ("group", "subcommand", "length", "hex", "ok")
            },
        )

    def _on_read_state(self, connection: Connection) -> bytes:
        self.read_counts["STATE"] += 1
        count = self.read_counts["STATE"]
        if count == 1 or count % 20 == 0:
            logger.info("READ STATE_CH (#%d) peer=%s", count, connection.peer_address)
        else:
            logger.debug("READ STATE_CH (#%d) peer=%s", count, connection.peer_address)
        return self.model.encode_state()

    def _on_read_motion(self, connection: Connection) -> bytes:
        self.read_counts["MOTION"] += 1
        count = self.read_counts["MOTION"]
        if count == 1 or count % 20 == 0:
            logger.info("READ MOTION_CH (#%d) peer=%s", count, connection.peer_address)
        else:
            logger.debug("READ MOTION_CH (#%d) peer=%s", count, connection.peer_address)
        return self.model.encode_motion()

    def _make_analog_reader(self, pin_idx: int):
        key = f"ANALOG_{pin_idx}"

        def _reader(connection: Connection) -> bytes:
            self.read_counts[key] += 1
            raw = self.model.encode_analog_in(pin_idx)
            val = protocol.unpack_analog_in(raw)
            logger.info(
                "READ ANALOG_IN_P%d (#%d) peer=%s value=%d",
                pin_idx,
                self.read_counts[key],
                connection.peer_address,
                val,
            )
            return raw

        return _reader

    async def start(self) -> None:
        """Enable snooping (if configured), power on the device, and start advertising."""
        if self.device is None:
            raise RuntimeError("Device is not attached. Call attach_hci() or attach_host() first.")

        if self.snoop_path is not None:
            self.snoop_path.parent.mkdir(parents=True, exist_ok=True)
            self._snoop_file = self.snoop_path.open("wb", buffering=0)
            self.device.host.snooper = BtSnooper(self._snoop_file)
            logger.info("BtSnooper recording to %s", self.snoop_path)

        await self.device.power_on()
        await self.device.start_advertising(
            auto_restart=True,
            advertising_data=self.advertising_data,
            scan_response_data=self.scan_response_data,
        )
        logger.info(
            "Advertising started: name=%r address=%s hw=%s",
            self.name,
            self.address,
            self.hardware.name,
        )

    async def stop(self) -> None:
        """Stop advertising and flush/close any open BtSnooper file."""
        if self.device is not None:
            try:
                await asyncio.wait_for(self.device.stop_advertising(), timeout=1.0)
            except Exception:
                logger.debug("Ignoring stop_advertising error during shutdown", exc_info=True)
        if self._snoop_file is not None:
            try:
                self._snoop_file.flush()
            finally:
                self._snoop_file.close()
                self._snoop_file = None

    async def notify_button_event(
        self,
        component_id: int,
        event_id: int,
        timestamp_ms: int | None = None,
    ) -> None:
        """Send an ACTION_EVENT_CH button notification to subscribed centrals."""
        if self.device is None:
            raise RuntimeError("Device is not attached.")
        ts = self.model.monotonic_timestamp_ms() if timestamp_ms is None else timestamp_ms
        payload = protocol.pack_button_event(component_id, event_id, ts)
        await self.device.notify_subscribers(self.action_event_ch, value=payload)

    async def notify_gesture_event(
        self,
        gesture_id: int,
        timestamp_ms: int | None = None,
    ) -> None:
        """Send an ACTION_EVENT_CH gesture notification to subscribed centrals."""
        if self.device is None:
            raise RuntimeError("Device is not attached.")
        ts = self.model.monotonic_timestamp_ms() if timestamp_ms is None else timestamp_ms
        payload = protocol.pack_gesture_event(gesture_id, ts)
        await self.device.notify_subscribers(self.action_event_ch, value=payload)

    async def notify_pin_event(
        self,
        pin_index: int,
        event_id: int,
        value: int | None = None,
    ) -> None:
        """Send a PIN_EVENT_CH notification to subscribed centrals."""
        if self.device is None:
            raise RuntimeError("Device is not attached.")
        val = self.model.monotonic_timestamp_ms() if value is None else value
        payload = protocol.pack_pin_event(pin_index, event_id, val)
        await self.device.notify_subscribers(self.pin_event_ch, value=payload)

    async def notify_data_number(self, label: str, value: float) -> None:
        """Send a MESSAGE_CH numeric notification (V2 only)."""
        if self.device is None:
            raise RuntimeError("Device is not attached.")
        payload = protocol.pack_data_number(label, value)
        await self.device.notify_subscribers(self.message_ch, value=payload)

    async def notify_data_text(self, label: str, text: str) -> None:
        """Send a MESSAGE_CH text notification (V2 only)."""
        if self.device is None:
            raise RuntimeError("Device is not attached.")
        payload = protocol.pack_data_text(label, text)
        await self.device.notify_subscribers(self.message_ch, value=payload)
