"""End-to-end Bumble LocalLink tests exercising all Microbit More v2 block flows."""

from __future__ import annotations

import asyncio
import struct

from bumble.controller import Controller
from bumble.core import AdvertisingData, UUID
from bumble.device import Device, Peer
from bumble.host import Host
from bumble.link import LocalLink
import pytest

from mbit_blesim import VirtualMicrobitServer, protocol


def _cmd(group: int, sub: int, payload: bytes = b"") -> bytes:
    return bytes([((group & 0x07) << 5) | (sub & 0x1F)]) + payload


async def _connect_v2():
    link = LocalLink()
    periph_ctrl = Controller("periph", link=link)
    central_ctrl = Controller("central", link=link)
    server = VirtualMicrobitServer(
        name="BBC micro:bit [dbg]",
        address="F0:F1:F2:F3:F4:55",
        hardware=protocol.HardwareVersion.MICROBIT_V2,
    )
    server.attach_host(Host(periph_ctrl, periph_ctrl))
    central = Device(name="ScratchVM", address="F0:F1:F2:F3:F4:66", host=Host(central_ctrl, central_ctrl))

    await server.start()
    await central.power_on()

    seen = asyncio.get_running_loop().create_future()

    @central.on("advertisement")
    def _on_adv(adv):
        if adv.data.get(AdvertisingData.COMPLETE_LOCAL_NAME) == "BBC micro:bit [dbg]":
            if not seen.done():
                seen.set_result(adv)

    await central.start_scanning(active=True)
    adv = await asyncio.wait_for(seen, timeout=5.0)
    await central.stop_scanning()

    connection = await asyncio.wait_for(central.connect(adv.address), timeout=5.0)
    peer = Peer(connection)
    services = await peer.discover_services([UUID(protocol.SERVICE_UUID)])
    chars = await peer.discover_characteristics(service=services[0])
    by_uuid = {str(ch.uuid).lower(): ch for ch in chars}
    return server, connection, peer, by_uuid


async def test_full_scratch_blocks_e2e():
    server, connection, peer, by_uuid = await _connect_v2()
    cmd_ch = by_uuid[protocol.COMMAND_CH_UUID]
    state_ch = by_uuid[protocol.STATE_CH_UUID]
    motion_ch = by_uuid[protocol.MOTION_CH_UUID]

    try:
        # 1. Sensors: light, temp, mic gating, gpio, button, motion, analog_in
        server.model.set_sensors(light_level=200, temperature_c=27, sound_level=180)
        server.model.set_digital_in(12, 1)
        server.model.set_button("A", True)
        server.model.set_motion(pitch_mrad=500, roll_mrad=-500, ax=100, ay=-200, az=1024, compass_heading=135, mx=10, my=20, mz=-30)
        server.model.set_analog_in(0, 512)
        server.model.set_analog_in(1, 1023)
        server.model.set_analog_in(2, 17)

        st = protocol.unpack_state(await peer.read_value(state_ch))
        assert st["light_level"] == 200
        assert st["temperature_c"] == 27
        assert st["sound_level"] == 0  # mic not yet enabled
        assert st["digital_level"][12] == 1
        assert st["button_state"]["A"] is True

        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_CONFIG, protocol.ConfigSubCommand.MIC, bytes([1])),
            with_response=False,
        )
        await asyncio.sleep(0.03)
        st_mic = protocol.unpack_state(await peer.read_value(state_ch))
        assert st_mic["sound_level"] == 180

        motion = protocol.unpack_motion(await peer.read_value(motion_ch))
        assert motion["compass_heading"] == 135
        assert motion["az"] == 1024

        for pin_idx, expected in ((0, 512), (1, 1023), (2, 17)):
            raw = await peer.read_value(by_uuid[protocol.ANALOG_IN_CH_UUIDS[pin_idx]])
            assert protocol.unpack_analog_in(raw) == expected

        # 2. LED Display: PIXELS_0 -> PIXELS_1 -> TEXT -> CLEAR
        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.PIXELS_0, bytes([255] * 15)),
            with_response=False,
        )
        await asyncio.sleep(0.03)
        assert server.model.display.pixels == [[0] * 5 for _ in range(5)]

        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.PIXELS_1, bytes([128] * 10)),
            with_response=False,
        )
        await asyncio.sleep(0.03)
        assert server.model.display.pixels[0] == [255] * 5
        assert server.model.display.pixels[4] == [128] * 5

        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.TEXT, bytes([12]) + b"HELLO\x00"),
            with_response=False,
        )
        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.CLEAR),
            with_response=False,
        )
        await asyncio.sleep(0.03)
        assert server.model.display.last_text == "HELLO"
        assert server.model.display.last_text_delay_ms == 120
        assert server.model.display.pixels == [[0] * 5 for _ in range(5)]

        # 3. Pins: OUTPUT, PWM, SERVO, PULL, TOUCH, SET_EVENT + PIN_EVENT_CH notify
        await peer.write_value(cmd_ch, _cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_OUTPUT, bytes([8, 1])), with_response=False)
        await peer.write_value(cmd_ch, _cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_PWM, bytes([1]) + struct.pack("<H", 700)), with_response=False)
        await peer.write_value(cmd_ch, _cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_SERVO, bytes([2]) + struct.pack("<HHH", 45, 0, 0)), with_response=False)
        await peer.write_value(cmd_ch, _cmd(protocol.CommandGroup.CMD_CONFIG, protocol.ConfigSubCommand.TOUCH, bytes([0, 1])), with_response=False)
        await peer.write_value(cmd_ch, _cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_EVENT, bytes([16, protocol.PinEventType.ON_EDGE])), with_response=False)
        await asyncio.sleep(0.05)

        assert server.model.pins[8].digital_out == 1
        assert server.model.pins[1].pwm_value == 700
        assert server.model.pins[2].servo_angle == 45
        assert server.model.pins[0].touch_mode is True
        assert server.model.can_emit_pin_event(16, protocol.PinEventId.RISE) is True

        # 4. Audio: PLAY_TONE -> STOP_TONE
        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_AUDIO, protocol.AudioSubCommand.PLAY_TONE, struct.pack("<IB", 2273, 255)),
            with_response=False,
        )
        await asyncio.sleep(0.03)
        assert server.model.audio.playing is True

        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_AUDIO, protocol.AudioSubCommand.STOP_TONE),
            with_response=False,
        )
        await asyncio.sleep(0.03)
        assert server.model.audio.playing is False

        # 5. Labeled Data & Event Notifications (with monotonic timestamps)
        action_q: asyncio.Queue[bytes] = asyncio.Queue()
        pin_q: asyncio.Queue[bytes] = asyncio.Queue()
        msg_q: asyncio.Queue[bytes] = asyncio.Queue()

        await peer.subscribe(by_uuid[protocol.ACTION_EVENT_CH_UUID], action_q.put_nowait)
        await peer.subscribe(by_uuid[protocol.PIN_EVENT_CH_UUID], pin_q.put_nowait)
        await peer.subscribe(by_uuid[protocol.MESSAGE_CH_UUID], msg_q.put_nowait)

        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_DATA, protocol.DataSubCommand.NUMBER, b"count\x00\x00\x00" + struct.pack("<f", 99.25)),
            with_response=False,
        )
        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_DATA, protocol.DataSubCommand.TEXT, b"mode\x00\x00\x00\x00" + b"run"),
            with_response=False,
        )
        await asyncio.sleep(0.03)
        assert server.model.received_data["count"]["value"] == pytest.approx(99.25)
        assert server.model.received_data["mode"]["value"] == "run"

        await server.notify_button_event(protocol.ButtonComponentId.A, protocol.ButtonEventId.DOWN)
        await server.notify_button_event(protocol.ButtonComponentId.A, protocol.ButtonEventId.CLICK)
        await server.notify_gesture_event(protocol.GestureId.SHAKE)
        await server.notify_pin_event(16, protocol.PinEventId.RISE)
        await server.notify_data_number("temp", 27.5)
        await server.notify_data_text("status", "ok")

        ev1 = await asyncio.wait_for(action_q.get(), timeout=2.0)
        ev2 = await asyncio.wait_for(action_q.get(), timeout=2.0)
        ev3 = await asyncio.wait_for(action_q.get(), timeout=2.0)
        pin_ev = await asyncio.wait_for(pin_q.get(), timeout=2.0)
        msg1 = await asyncio.wait_for(msg_q.get(), timeout=2.0)
        msg2 = await asyncio.wait_for(msg_q.get(), timeout=2.0)

        ts1 = struct.unpack_from("<I", ev1, 4)[0]
        ts2 = struct.unpack_from("<I", ev2, 4)[0]
        ts3 = struct.unpack_from("<I", ev3, 2)[0]
        assert ts1 < ts2 < ts3
        assert ev3[1] == protocol.GestureId.SHAKE
        assert pin_ev[0] == 16
        assert pin_ev[1] == protocol.PinEventId.RISE
        assert struct.unpack_from("<f", msg1, 8)[0] == pytest.approx(27.5)
        assert msg2[8:19].rstrip(b"\x00") == b"ok"

        await connection.disconnect()
    finally:
        await server.stop()
