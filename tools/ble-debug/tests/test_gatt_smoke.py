"""Smoke tests for VirtualMicrobitServer using Bumble LocalLink."""

from __future__ import annotations

import asyncio
from pathlib import Path
import struct
from types import SimpleNamespace

from bumble.controller import Controller
from bumble.core import AdvertisingData, UUID
from bumble.device import Device, Peer
from bumble.host import Host
from bumble.link import LocalLink
import pytest

from mbit_blesim import protocol
from mbit_blesim.cli import (
    MICROBIT_USB_PID,
    MICROBIT_USB_VID,
    build_serial_transport_spec,
    discover_microbit_port,
)
from mbit_blesim.gatt_server import VirtualMicrobitServer


async def _start_pair(
    *,
    hardware: int = protocol.HardwareVersion.MICROBIT_V2,
    snoop_path: Path | None = None,
):
    link = LocalLink()
    periph_ctrl = Controller("periph", link=link)
    central_ctrl = Controller("central", link=link)

    periph_host = Host(periph_ctrl, periph_ctrl)
    central_host = Host(central_ctrl, central_ctrl)

    server = VirtualMicrobitServer(
        name="BBC micro:bit [dbg]",
        address="F0:F1:F2:F3:F4:55",
        hardware=hardware,
        snoop_path=snoop_path,
    )
    server.attach_host(periph_host)

    central = Device(name="ScratchCentral", address="F0:F1:F2:F3:F4:66", host=central_host)
    await server.start()
    await central.power_on()
    return server, central


def test_advertising_and_scan_response_fit_31_bytes():
    adv = protocol.build_advertising_data("BBC micro:bit [dbg]")
    scan_rsp = protocol.build_scan_response_data()

    assert len(adv) <= protocol.MAX_ADV_PAYLOAD_BYTES
    assert len(scan_rsp) <= protocol.MAX_ADV_PAYLOAD_BYTES

    parsed_adv = AdvertisingData.from_bytes(adv)
    assert parsed_adv.get(AdvertisingData.COMPLETE_LOCAL_NAME) == "BBC micro:bit [dbg]"

    parsed_rsp = AdvertisingData.from_bytes(scan_rsp)
    uuids = parsed_rsp.get(AdvertisingData.COMPLETE_LIST_OF_128_BIT_SERVICE_CLASS_UUIDS)
    assert uuids == [UUID(protocol.SERVICE_UUID)]

    with pytest.raises(ValueError):
        protocol.build_advertising_data("BBC micro:bit [way-too-long-device-name]")


def test_discover_microbit_port_and_transport_spec():
    ports = [
        SimpleNamespace(device="/dev/tty.Bluetooth-Incoming-Port", vid=None, pid=None),
        SimpleNamespace(
            device="/dev/tty.usbmodem1102",
            vid=MICROBIT_USB_VID,
            pid=MICROBIT_USB_PID,
        ),
    ]
    port = discover_microbit_port(ports)
    assert port == "/dev/cu.usbmodem1102"
    assert build_serial_transport_spec(port) == "serial:/dev/cu.usbmodem1102,115200"
    assert discover_microbit_port(ports[:1]) is None


async def test_v2_advertising_discovery_read_write_notify_and_btsnoop(tmp_path: Path):
    snoop_path = tmp_path / "test.btsnoop"
    server, central = await _start_pair(
        hardware=protocol.HardwareVersion.MICROBIT_V2,
        snoop_path=snoop_path,
    )
    expected_analogs = (123, 456, 789)
    for idx, val in enumerate(expected_analogs):
        server.model.set_analog_in(idx, val)

    seen_adv = asyncio.get_running_loop().create_future()

    @central.on("advertisement")
    def _on_adv(adv):
        local_name = adv.data.get(AdvertisingData.COMPLETE_LOCAL_NAME)
        if local_name == "BBC micro:bit [dbg]":
            if not seen_adv.done():
                seen_adv.set_result(adv)

    try:
        # Verify the HCI controller received both ADV_IND and SCAN_RSP payloads.
        periph_ctrl = server.device.host.controller
        if periph_ctrl.advertising_sets:
            adv_set = next(iter(periph_ctrl.advertising_sets.values()))
            assert bytes(adv_set.data) == server.advertising_data
            assert bytes(adv_set.scan_response_data) == server.scan_response_data
        else:
            assert periph_ctrl.le_legacy_advertiser.advertising_data == server.advertising_data
            assert periph_ctrl.le_legacy_advertiser.scan_response_data == server.scan_response_data

        await central.start_scanning(active=True)
        adv = await asyncio.wait_for(seen_adv, timeout=5.0)
        await central.stop_scanning()

        connection = await asyncio.wait_for(central.connect(adv.address), timeout=5.0)
        peer = Peer(connection)
        services = await peer.discover_services([UUID(protocol.SERVICE_UUID)])
        assert len(services) == 1

        chars = await peer.discover_characteristics(service=services[0])
        by_uuid = {str(ch.uuid).lower(): ch for ch in chars}
        expected_uuids = {
            protocol.COMMAND_CH_UUID,
            protocol.STATE_CH_UUID,
            protocol.MOTION_CH_UUID,
            protocol.PIN_EVENT_CH_UUID,
            protocol.ACTION_EVENT_CH_UUID,
            *protocol.ANALOG_IN_CH_UUIDS,
            protocol.MESSAGE_CH_UUID,
        }
        assert set(by_uuid.keys()) == expected_uuids

        # COMMAND_CH initial config read
        cmd_cfg = await peer.read_value(by_uuid[protocol.COMMAND_CH_UUID])
        assert len(cmd_cfg) == protocol.COMMAND_CH_SIZE
        assert list(cmd_cfg[:3]) == [2, 2, 0]

        # STATE_CH read (7 bytes)
        state_bytes = await peer.read_value(by_uuid[protocol.STATE_CH_UUID])
        assert len(state_bytes) == protocol.STATE_CH_SIZE
        gpio, light, temp_enc, sound = struct.unpack("<IBBB", state_bytes)
        assert gpio == 0
        assert light == 128
        assert temp_enc - 128 == 20
        assert sound == 0

        # MOTION_CH read (18 bytes)
        motion_bytes = await peer.read_value(by_uuid[protocol.MOTION_CH_UUID])
        assert len(motion_bytes) == protocol.MOTION_CH_SIZE
        unpacked_motion = struct.unpack("<hhhhhHhhh", motion_bytes)
        assert unpacked_motion[4] == -1024  # az

        # ANALOG_IN_CH[0..2] read (2 bytes each)
        for idx, ch_uuid in enumerate(protocol.ANALOG_IN_CH_UUIDS):
            raw = await peer.read_value(by_uuid[ch_uuid])
            assert len(raw) == protocol.ANALOG_IN_CH_SIZE
            assert struct.unpack("<H", raw)[0] == expected_analogs[idx]

        # Write Without Response & Write With Response
        cmd_text = bytes([(protocol.CommandGroup.CMD_DISPLAY << 5) | protocol.DisplaySubCommand.TEXT, 10]) + b"HI\x00"
        cmd_pin = bytes([(protocol.CommandGroup.CMD_PIN << 5) | protocol.PinSubCommand.SET_OUTPUT, 0, 1])
        await peer.write_value(by_uuid[protocol.COMMAND_CH_UUID], cmd_text, with_response=False)
        await peer.write_value(by_uuid[protocol.COMMAND_CH_UUID], cmd_pin, with_response=True)
        await asyncio.sleep(0.05)
        assert server.received_commands == [cmd_text, cmd_pin]

        # Notifications: ACTION_EVENT_CH, PIN_EVENT_CH, MESSAGE_CH
        action_q: asyncio.Queue[bytes] = asyncio.Queue()
        pin_q: asyncio.Queue[bytes] = asyncio.Queue()
        msg_q: asyncio.Queue[bytes] = asyncio.Queue()

        await peer.subscribe(by_uuid[protocol.ACTION_EVENT_CH_UUID], action_q.put_nowait)
        await peer.subscribe(by_uuid[protocol.PIN_EVENT_CH_UUID], pin_q.put_nowait)
        await peer.subscribe(by_uuid[protocol.MESSAGE_CH_UUID], msg_q.put_nowait)

        await server.notify_button_event(
            protocol.ButtonComponentId.A,
            protocol.ButtonEventId.CLICK,
            timestamp_ms=12345,
        )
        action_pkt = await asyncio.wait_for(action_q.get(), timeout=2.0)
        assert len(action_pkt) == 20
        assert action_pkt[19] == protocol.DataFormat.ACTION_EVENT
        assert action_pkt[0] == protocol.ActionEventType.BUTTON
        assert struct.unpack_from("<HBI", action_pkt, 1) == (1, 3, 12345)

        await server.notify_pin_event(0, protocol.PinEventId.RISE, value=999)
        pin_pkt = await asyncio.wait_for(pin_q.get(), timeout=2.0)
        assert len(pin_pkt) == 20
        assert pin_pkt[19] == protocol.DataFormat.PIN_EVENT
        assert struct.unpack_from("<BBI", pin_pkt, 0) == (0, protocol.PinEventId.RISE, 999)

        await server.notify_data_number("temp", 23.5)
        num_pkt = await asyncio.wait_for(msg_q.get(), timeout=2.0)
        assert len(num_pkt) == 20
        assert num_pkt[19] == protocol.DataFormat.DATA_NUMBER
        assert num_pkt[:8].rstrip(b"\x00") == b"temp"
        assert struct.unpack_from("<f", num_pkt, 8)[0] == pytest.approx(23.5)

        await server.notify_data_text("msg", "hello")
        txt_pkt = await asyncio.wait_for(msg_q.get(), timeout=2.0)
        assert len(txt_pkt) == 20
        assert txt_pkt[19] == protocol.DataFormat.DATA_TEXT
        assert txt_pkt[:8].rstrip(b"\x00") == b"msg"
        assert txt_pkt[8:19].rstrip(b"\x00") == b"hello"

        await connection.disconnect()
    finally:
        await server.stop()

    snoop_bytes = snoop_path.read_bytes()
    assert snoop_bytes[:8] == b"btsnoop\x00"
    assert len(snoop_bytes) > 16


async def test_v1_profile_omits_message_characteristic():
    server, central = await _start_pair(hardware=protocol.HardwareVersion.MICROBIT_V1)
    seen_adv = asyncio.get_running_loop().create_future()

    @central.on("advertisement")
    def _on_adv(adv):
        if adv.data.get(AdvertisingData.COMPLETE_LOCAL_NAME) == "BBC micro:bit [dbg]":
            if not seen_adv.done():
                seen_adv.set_result(adv)

    try:
        await central.start_scanning(active=True)
        adv = await asyncio.wait_for(seen_adv, timeout=5.0)
        await central.stop_scanning()

        connection = await asyncio.wait_for(central.connect(adv.address), timeout=5.0)
        peer = Peer(connection)
        services = await peer.discover_services([UUID(protocol.SERVICE_UUID)])
        chars = await peer.discover_characteristics(service=services[0])
        by_uuid = {str(ch.uuid).lower(): ch for ch in chars}

        assert len(by_uuid) == 8
        assert protocol.MESSAGE_CH_UUID not in by_uuid

        cmd_cfg = await peer.read_value(by_uuid[protocol.COMMAND_CH_UUID])
        assert list(cmd_cfg[:3]) == [1, 2, 0]

        await connection.disconnect()
    finally:
        await server.stop()
