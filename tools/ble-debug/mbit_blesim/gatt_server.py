"""Bumble GATT server emulating Microbit More v2 with Chaos Engine and logging."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import time
from typing import Any, BinaryIO, TextIO

from bumble.core import UUID
from bumble.device import Connection, Device, DeviceConfiguration
from bumble.gatt import Characteristic, CharacteristicValue, Service
from bumble.hci import Address
from bumble.host import Host
from bumble.snoop import BtSnooper
from bumble.transport.common import TransportSink, TransportSource

from . import protocol
from .device_model import VirtualMicrobitModel
from .fault_injector import FaultInjector, resolve_scenario_path

logger = logging.getLogger(__name__)


class VirtualMicrobitServer:
    """Bumble-backed virtual micro:bit peripheral implementing the MM_SERVICE GATT profile."""

    def __init__(
        self,
        name: str = "BBC micro:bit [dbg]",
        address: str = "F0:F1:F2:F3:F4:55",
        hardware: int = protocol.HardwareVersion.MICROBIT_V2,
        snoop_path: Path | None = None,
        jsonl_path: Path | None = None,
        model: VirtualMicrobitModel | None = None,
        fault_injector: FaultInjector | None = None,
    ) -> None:
        self.name = name
        self.address = address
        self.model = model if model is not None else VirtualMicrobitModel(hardware=hardware)
        self.hardware = self.model.hardware
        self.fault_injector = fault_injector if fault_injector is not None else FaultInjector()
        self.snoop_path = snoop_path
        self.jsonl_path = jsonl_path
        self.advertising_data = protocol.build_advertising_data(name)
        self.scan_response_data = protocol.build_scan_response_data()

        self.device: Device | None = None
        self.active_connection: Connection | None = None
        self._disconnect_event = asyncio.Event()
        self._snoop_file: BinaryIO | None = None
        self._jsonl_file: TextIO | None = None
        self.received_commands: list[bytes] = []
        self.write_count: int = 0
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

        self._notify_characteristics: dict[str, Characteristic] = {
            "ACTION_EVENT": self.action_event_ch,
            "PIN_EVENT": self.pin_event_ch,
            "MESSAGE": self.message_ch,
        }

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

    def _write_jsonl(self, event_type: str, **payload: Any) -> None:
        entry = {
            "ts": round(time.time(), 6),
            "event": event_type,
            **payload,
        }
        if self._jsonl_file is not None:
            self._jsonl_file.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _on_connection(self, connection: Connection) -> None:
        self.active_connection = connection
        self._disconnect_event.clear()
        self.read_counts = {k: 0 for k in self.read_counts}
        self.write_count = 0
        self.fault_injector.reset_connection_counters()
        self.model.on_connected()
        self._write_jsonl(
            "connect",
            peer=str(connection.peer_address),
            handle=connection.handle,
        )
        self.fault_injector.record_external_event(
            "connect",
            peer=str(connection.peer_address),
        )
        logger.info("BLE connected: peer=%s handle=0x%04x", connection.peer_address, connection.handle)

        link_rule = self.fault_injector.profile.link
        if link_rule.conn_interval_min_ms is not None:
            asyncio.create_task(self._apply_initial_link_params(connection))

    async def _apply_initial_link_params(self, connection: Connection) -> None:
        await asyncio.sleep(0.5)
        if self.active_connection is not connection:
            return
        link = self.fault_injector.profile.link
        if link.conn_interval_min_ms is None:
            return
        max_ms = link.conn_interval_max_ms or link.conn_interval_min_ms
        await self.apply_link_parameters(
            conn_interval_min_ms=link.conn_interval_min_ms,
            conn_interval_max_ms=max_ms,
            max_latency=link.max_latency,
            supervision_timeout_ms=link.supervision_timeout_ms,
            use_l2cap=link.use_l2cap,
        )

    def _on_disconnection(self, connection: Connection, reason: int) -> None:
        if self.active_connection is connection:
            self.active_connection = None
        self._disconnect_event.set()
        self._write_jsonl(
            "disconnect",
            peer=str(connection.peer_address),
            handle=connection.handle,
            reason=reason,
        )
        self.fault_injector.record_external_event(
            "disconnect",
            peer=str(connection.peer_address),
            reason=reason,
        )
        logger.info(
            "BLE disconnected: peer=%s handle=0x%04x reason=0x%02x",
            connection.peer_address,
            connection.handle,
            reason,
        )

    def _maybe_schedule_disconnect(self, connection: Connection) -> None:
        total_reads = sum(self.read_counts.values())
        reason = self.fault_injector.check_disconnect(total_reads, self.write_count)
        if reason is not None:
            asyncio.create_task(self._delayed_disconnect(connection, reason))

    async def _delayed_disconnect(self, connection: Connection, reason: int) -> None:
        await asyncio.sleep(0.02)
        if self.active_connection is not connection:
            return
        logger.warning("Injecting HCI disconnect: peer=%s reason=0x%02x", connection.peer_address, reason)
        self._write_jsonl("fault_disconnect", peer=str(connection.peer_address), reason=reason)
        try:
            await connection.disconnect(reason)
        except Exception:
            logger.debug("Disconnect injection raised while disconnecting", exc_info=True)

    async def _handle_read(self, channel_name: str, connection: Connection, base_bytes: bytes) -> bytes:
        self.read_counts[channel_name] += 1
        count = self.read_counts[channel_name]
        self._maybe_schedule_disconnect(connection)
        data = await self.fault_injector.before_read(
            channel_name,
            base_bytes,
            cancel_event=self._disconnect_event,
        )
        self._write_jsonl(
            "read",
            channel=channel_name,
            count=count,
            length=len(data),
            hex=data.hex(),
        )
        return data

    async def _on_read_command(self, connection: Connection) -> bytes:
        resp = await self._handle_read("COMMAND", connection, self.model.encode_config())
        logger.info(
            "READ COMMAND_CH (#%d) peer=%s hw=%s len=%d",
            self.read_counts["COMMAND"],
            connection.peer_address,
            self.hardware.name,
            len(resp),
        )
        return resp

    async def _on_write_command(self, connection: Connection, value: bytes) -> None:
        payload = bytes(value)
        self.write_count += 1
        self.received_commands.append(payload)
        parsed_preview = protocol.parse_command(payload)
        self._maybe_schedule_disconnect(connection)
        should_apply, transformed = await self.fault_injector.before_write(payload, parsed_preview)
        if not should_apply:
            self._write_jsonl(
                "write_dropped",
                group=parsed_preview.get("group"),
                subcommand=parsed_preview.get("subcommand"),
                hex=payload.hex(),
            )
            logger.warning(
                "DROPPED WRITE COMMAND_CH peer=%s group=%s sub=%s len=%d",
                connection.peer_address,
                parsed_preview.get("group"),
                parsed_preview.get("subcommand"),
                len(payload),
            )
            return

        parsed = self.model.apply_command(transformed)
        details = {
            k: v
            for k, v in parsed.items()
            if k not in ("group", "subcommand", "length", "hex", "ok")
        }
        self._write_jsonl(
            "write",
            group=parsed.get("group"),
            subcommand=parsed.get("subcommand"),
            ok=parsed.get("ok"),
            details=details,
            hex=transformed.hex(),
        )
        logger.info(
            "WRITE COMMAND_CH peer=%s group=%s sub=%s ok=%s len=%d details=%s",
            connection.peer_address,
            parsed.get("group"),
            parsed.get("subcommand"),
            parsed.get("ok"),
            len(transformed),
            details,
        )

    async def _on_read_state(self, connection: Connection) -> bytes:
        data = await self._handle_read("STATE", connection, self.model.encode_state())
        count = self.read_counts["STATE"]
        if count == 1 or count % 20 == 0:
            logger.info("READ STATE_CH (#%d) peer=%s len=%d", count, connection.peer_address, len(data))
        else:
            logger.debug("READ STATE_CH (#%d) peer=%s len=%d", count, connection.peer_address, len(data))
        return data

    async def _on_read_motion(self, connection: Connection) -> bytes:
        data = await self._handle_read("MOTION", connection, self.model.encode_motion())
        count = self.read_counts["MOTION"]
        if count == 1 or count % 20 == 0:
            logger.info("READ MOTION_CH (#%d) peer=%s len=%d", count, connection.peer_address, len(data))
        else:
            logger.debug("READ MOTION_CH (#%d) peer=%s len=%d", count, connection.peer_address, len(data))
        return data

    def _make_analog_reader(self, pin_idx: int):
        key = f"ANALOG_{pin_idx}"

        async def _reader(connection: Connection) -> bytes:
            raw = await self._handle_read(key, connection, self.model.encode_analog_in(pin_idx))
            val = protocol.unpack_analog_in(raw) if len(raw) >= 2 else None
            logger.info(
                "READ ANALOG_IN_P%d (#%d) peer=%s value=%s len=%d",
                pin_idx,
                self.read_counts[key],
                connection.peer_address,
                val,
                len(raw),
            )
            return raw

        return _reader

    async def start(self) -> None:
        """Enable snooping/logging, power on the device, and start advertising."""
        if self.device is None:
            raise RuntimeError("Device is not attached. Call attach_hci() or attach_host() first.")

        if self.snoop_path is not None:
            self.snoop_path.parent.mkdir(parents=True, exist_ok=True)
            self._snoop_file = self.snoop_path.open("wb", buffering=0)
            self.device.host.snooper = BtSnooper(self._snoop_file)
            logger.info("BtSnooper recording to %s", self.snoop_path)

        if self.jsonl_path is not None:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            self._jsonl_file = self.jsonl_path.open("a", encoding="utf-8", buffering=1)
            logger.info("JSONL event log recording to %s", self.jsonl_path)

        await self.device.power_on()
        await self.device.start_advertising(
            auto_restart=True,
            advertising_data=self.advertising_data,
            scan_response_data=self.scan_response_data,
        )
        logger.info(
            "Advertising started: name=%r address=%s hw=%s scenario=%s",
            self.name,
            self.address,
            self.hardware.name,
            self.fault_injector.profile.name,
        )

    async def stop(self) -> None:
        """Stop advertising and flush/close any open log files."""
        self._disconnect_event.set()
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
        if self._jsonl_file is not None:
            try:
                self._jsonl_file.flush()
            finally:
                self._jsonl_file.close()
                self._jsonl_file = None

    async def _send_notify(
        self,
        channel_name: str,
        characteristic: Characteristic,
        payload: bytes,
    ) -> int:
        if self.device is None:
            raise RuntimeError("Device is not attached.")
        packets = await self.fault_injector.transform_notify(channel_name, payload)
        for pkt in packets:
            await self.device.notify_subscribers(characteristic, value=pkt)
            self._write_jsonl(
                "notify",
                channel=channel_name,
                length=len(pkt),
                hex=pkt.hex(),
            )
            logger.info("NOTIFY %s len=%d hex=%s", channel_name, len(pkt), pkt.hex())
        return len(packets)

    async def notify_raw(self, channel: str, payload: bytes) -> int:
        """Send an arbitrary byte payload on a notify-capable characteristic."""
        key = channel.upper()
        ch = self._notify_characteristics.get(key)
        if ch is None:
            raise ValueError(f"Unknown notify channel: {channel!r}")
        if key == "MESSAGE" and self.hardware != protocol.HardwareVersion.MICROBIT_V2:
            raise ValueError("MESSAGE channel is only available on MICROBIT_V2")
        return await self._send_notify(key, ch, bytes(payload))

    async def notify_burst(
        self,
        channel: str,
        payloads: list[bytes],
        interval_ms: float = 5.0,
    ) -> int:
        """Send a sequence of notifications separated by interval_ms."""
        sent = 0
        for idx, pkt in enumerate(payloads):
            sent += await self.notify_raw(channel, pkt)
            if interval_ms > 0 and idx + 1 < len(payloads):
                await asyncio.sleep(interval_ms / 1000.0)
        return sent

    async def notify_button_event(
        self,
        component_id: int,
        event_id: int,
        timestamp_ms: int | None = None,
    ) -> int:
        """Send an ACTION_EVENT_CH button notification to subscribed centrals."""
        ts = self.model.monotonic_timestamp_ms() if timestamp_ms is None else timestamp_ms
        payload = protocol.pack_button_event(component_id, event_id, ts)
        return await self._send_notify("ACTION_EVENT", self.action_event_ch, payload)

    async def notify_gesture_event(
        self,
        gesture_id: int,
        timestamp_ms: int | None = None,
    ) -> int:
        """Send an ACTION_EVENT_CH gesture notification to subscribed centrals."""
        ts = self.model.monotonic_timestamp_ms() if timestamp_ms is None else timestamp_ms
        payload = protocol.pack_gesture_event(gesture_id, ts)
        return await self._send_notify("ACTION_EVENT", self.action_event_ch, payload)

    async def notify_pin_event(
        self,
        pin_index: int,
        event_id: int,
        value: int | None = None,
    ) -> int:
        """Send a PIN_EVENT_CH notification to subscribed centrals."""
        val = self.model.monotonic_timestamp_ms() if value is None else value
        payload = protocol.pack_pin_event(pin_index, event_id, val)
        return await self._send_notify("PIN_EVENT", self.pin_event_ch, payload)

    async def notify_data_number(self, label: str, value: float) -> int:
        """Send a MESSAGE_CH numeric notification (V2 only)."""
        payload = protocol.pack_data_number(label, value)
        return await self._send_notify("MESSAGE", self.message_ch, payload)

    async def notify_data_text(self, label: str, text: str) -> int:
        """Send a MESSAGE_CH text notification (V2 only)."""
        payload = protocol.pack_data_text(label, text)
        return await self._send_notify("MESSAGE", self.message_ch, payload)

    async def apply_link_parameters(
        self,
        conn_interval_min_ms: float,
        conn_interval_max_ms: float,
        max_latency: int = 0,
        supervision_timeout_ms: float = 4000.0,
        use_l2cap: bool = True,
    ) -> bool:
        """Request BLE connection parameter update on the active connection."""
        conn = self.active_connection
        if conn is None:
            return False
        try:
            await conn.update_parameters(
                connection_interval_min=conn_interval_min_ms,
                connection_interval_max=conn_interval_max_ms,
                max_latency=max_latency,
                supervision_timeout=supervision_timeout_ms,
                use_l2cap=use_l2cap,
            )
            self._write_jsonl(
                "link_update",
                min_ms=conn_interval_min_ms,
                max_ms=conn_interval_max_ms,
                latency=max_latency,
                timeout_ms=supervision_timeout_ms,
                use_l2cap=use_l2cap,
            )
            self.fault_injector.record_external_event(
                "link_update",
                min_ms=conn_interval_min_ms,
                max_ms=conn_interval_max_ms,
            )
            logger.info(
                "Connection parameters updated: min=%.1fms max=%.1fms timeout=%.1fms",
                conn_interval_min_ms,
                conn_interval_max_ms,
                supervision_timeout_ms,
            )
            return True
        except Exception as exc:
            logger.warning("Connection parameter update failed: %s", exc)
            return False

    async def force_disconnect(self, reason: int = 0x13) -> bool:
        """Forcefully disconnect the active BLE peer."""
        conn = self.active_connection
        if conn is None:
            return False
        await conn.disconnect(reason)
        return True

    async def load_scenario(
        self,
        spec: str,
        scenarios_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Load a fault scenario by preset name or path and apply link params if connected."""
        path = resolve_scenario_path(spec, scenarios_dir=scenarios_dir)
        profile = self.fault_injector.load_file(path)
        self._write_jsonl("scenario_loaded", name=profile.name, path=str(path))
        if profile.link.conn_interval_min_ms is not None and self.active_connection is not None:
            await self.apply_link_parameters(
                conn_interval_min_ms=profile.link.conn_interval_min_ms,
                conn_interval_max_ms=profile.link.conn_interval_max_ms or profile.link.conn_interval_min_ms,
                max_latency=profile.link.max_latency,
                supervision_timeout_ms=profile.link.supervision_timeout_ms,
                use_l2cap=profile.link.use_l2cap,
            )
        return profile.to_dict()

    def status_summary(self) -> dict[str, Any]:
        """Return a JSON-serializable runtime status dictionary."""
        return {
            "name": self.name,
            "address": self.address,
            "hardware": self.hardware.name,
            "connected": self.active_connection is not None,
            "peer": str(self.active_connection.peer_address) if self.active_connection else None,
            "read_counts": dict(self.read_counts),
            "write_count": self.write_count,
            "scenario": self.fault_injector.profile.name,
            "faults": self.fault_injector.to_dict(),
            "fault_stats": self.fault_injector.stats(),
            "snoop_path": str(self.snoop_path) if self.snoop_path else None,
            "jsonl_path": str(self.jsonl_path) if self.jsonl_path else None,
        }
