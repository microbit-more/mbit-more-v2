"""Unit tests for protocol codecs and VirtualMicrobitModel."""

from __future__ import annotations

import json
import struct

import pytest

from mbit_blesim import VirtualMicrobitModel, protocol


def _cmd(group: int, sub: int, payload: bytes = b"") -> bytes:
    return bytes([((group & 0x07) << 5) | (sub & 0x1F)]) + payload


def test_parse_command_all_groups_and_truncation():
    # Empty / unknown / truncated commands never raise
    assert protocol.parse_command(b"")["error"] == "empty"
    assert protocol.parse_command(bytes([0xE0]))["error"] == "unknown_group"
    assert protocol.parse_command(_cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_SERVO, b"\x00"))["error"] == "truncated"
    assert protocol.parse_command(_cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.PIXELS_0, b"\x00" * 10))["error"] == "truncated"
    assert protocol.parse_command(_cmd(protocol.CommandGroup.CMD_DATA, protocol.DataSubCommand.NUMBER, b"lbl"))["error"] == "truncated"

    # Valid TEXT command
    parsed_text = protocol.parse_command(
        _cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.TEXT, bytes([12]) + b"ABC\x00")
    )
    assert parsed_text["ok"] is True
    assert parsed_text["delay_ms"] == 120
    assert parsed_text["text"] == "ABC"

    # Valid PLAY_TONE command
    parsed_tone = protocol.parse_command(
        _cmd(protocol.CommandGroup.CMD_AUDIO, protocol.AudioSubCommand.PLAY_TONE, struct.pack("<IB", 2273, 128))
    )
    assert parsed_tone["ok"] is True
    assert parsed_tone["period_us"] == 2273
    assert parsed_tone["volume"] == 128
    assert parsed_tone["frequency_hz"] == pytest.approx(1_000_000.0 / 2273)


def test_mic_and_touch_gating_and_pin_command_clears_touch():
    model = VirtualMicrobitModel(hardware=protocol.HardwareVersion.MICROBIT_V2)
    model.set_sensors(sound_level=200)
    model.set_button("P0", True)
    model.set_button("LOGO", True)

    # Mic disabled and P0 not in touch mode initially
    st0 = protocol.unpack_state(model.encode_state())
    assert st0["sound_level"] == 0
    assert st0["button_state"]["P0"] is False
    assert st0["button_state"]["LOGO"] is True

    # Enable mic & P0 touch mode
    model.apply_command(_cmd(protocol.CommandGroup.CMD_CONFIG, protocol.ConfigSubCommand.MIC, bytes([1])))
    model.apply_command(_cmd(protocol.CommandGroup.CMD_CONFIG, protocol.ConfigSubCommand.TOUCH, bytes([0, 1])))
    st1 = protocol.unpack_state(model.encode_state())
    assert st1["sound_level"] == 200
    assert st1["button_state"]["P0"] is True

    # Sending CMD_PIN on P0 clears touch_mode (mirrors MbitMoreDevice.cpp)
    model.apply_command(_cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_OUTPUT, bytes([0, 1])))
    assert model.pins[0].touch_mode is False
    assert model.pins[0].mode == "OUTPUT"
    assert model.pins[0].digital_out == 1
    st2 = protocol.unpack_state(model.encode_state())
    assert st2["button_state"]["P0"] is False


def test_display_shadow_buffer_and_clear():
    model = VirtualMicrobitModel()
    rows0 = bytes([1, 2, 3, 4, 5] * 3)
    rows1 = bytes([6, 7, 8, 9, 10] * 2)

    model.apply_command(_cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.PIXELS_0, rows0))
    assert model.display.pixels == [[0] * 5 for _ in range(5)]

    model.apply_command(_cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.PIXELS_1, rows1))
    assert model.display.pixels[0] == [1, 2, 3, 4, 5]
    assert model.display.pixels[3] == [6, 7, 8, 9, 10]
    assert model.display.pixels[4] == [6, 7, 8, 9, 10]

    model.apply_command(_cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.CLEAR))
    assert model.display.pixels == [[0] * 5 for _ in range(5)]


def test_pin_pwm_servo_pull_and_events():
    model = VirtualMicrobitModel(hardware=protocol.HardwareVersion.MICROBIT_V2)

    model.apply_command(_cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_PWM, bytes([1]) + struct.pack("<H", 1024)))
    assert model.pins[1].mode == "PWM"
    assert model.pins[1].pwm_value == 1022

    model.apply_command(_cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_SERVO, bytes([2]) + struct.pack("<HHH", 90, 0, 0)))
    assert model.pins[2].mode == "SERVO"
    assert model.pins[2].servo_angle == 90
    assert model.pins[2].servo_range == 2000
    assert model.pins[2].servo_center == 1500

    model.apply_command(_cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_PULL, bytes([8, protocol.PullMode.DOWN])))
    assert model.pins[8].mode == "INPUT"
    assert model.pins[8].pull == protocol.PullMode.DOWN
    model.set_digital_in(8, 1)
    assert protocol.unpack_state(model.encode_state())["digital_level"][8] == 1

    model.apply_command(_cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_EVENT, bytes([8, protocol.PinEventType.ON_EDGE])))
    assert model.can_emit_pin_event(8, protocol.PinEventId.RISE) is True
    assert model.can_emit_pin_event(8, protocol.PinEventId.PULSE_HIGH) is False


def test_audio_data_and_v1_differences():
    v2 = VirtualMicrobitModel(hardware=protocol.HardwareVersion.MICROBIT_V2)
    v2.apply_command(_cmd(protocol.CommandGroup.CMD_AUDIO, protocol.AudioSubCommand.PLAY_TONE, struct.pack("<IB", 2000, 100)))
    assert v2.audio.playing is True
    v2.apply_command(_cmd(protocol.CommandGroup.CMD_AUDIO, protocol.AudioSubCommand.PLAY_TONE, struct.pack("<IB", 2000, 0)))
    assert v2.audio.playing is False

    v2.apply_command(_cmd(protocol.CommandGroup.CMD_AUDIO, protocol.AudioSubCommand.PLAY_TONE, struct.pack("<IB", 1000, 80)))
    v2.apply_command(_cmd(protocol.CommandGroup.CMD_AUDIO, protocol.AudioSubCommand.STOP_TONE))
    assert v2.audio.playing is False

    label = b"score".ljust(8, b"\x00")
    v2.apply_command(_cmd(protocol.CommandGroup.CMD_DATA, protocol.DataSubCommand.NUMBER, label + struct.pack("<f", 42.5)))
    v2.apply_command(_cmd(protocol.CommandGroup.CMD_DATA, protocol.DataSubCommand.TEXT, b"name\x00\x00\x00\x00" + b"mbit"))
    assert v2.received_data["score"]["value"] == pytest.approx(42.5)
    assert v2.received_data["name"]["value"] == "mbit"

    # V1 ignores MIC, LOGO, CMD_DATA, and clamps PWM at 1021
    v1 = VirtualMicrobitModel(hardware=protocol.HardwareVersion.MICROBIT_V1)
    v1.set_sensors(sound_level=255, temperature_c=-10)
    v1.set_button("LOGO", True)
    v1.apply_command(_cmd(protocol.CommandGroup.CMD_CONFIG, protocol.ConfigSubCommand.MIC, bytes([1])))
    v1.apply_command(_cmd(protocol.CommandGroup.CMD_PIN, protocol.PinSubCommand.SET_PWM, bytes([0]) + struct.pack("<H", 1024)))
    v1.apply_command(_cmd(protocol.CommandGroup.CMD_DATA, protocol.DataSubCommand.NUMBER, label + struct.pack("<f", 1.0)))

    assert v1.mic_enabled is False
    assert v1.pins[0].pwm_value == 1021
    assert v1.received_data == {}
    st_v1 = protocol.unpack_state(v1.encode_state())
    assert st_v1["sound_level"] == 0
    assert st_v1["button_state"]["LOGO"] is False
    assert st_v1["temperature_c"] == -10


def test_motion_roundtrip_and_json_snapshot():
    model = VirtualMicrobitModel()
    model.set_motion(
        pitch_mrad=350,
        roll_mrad=-250,
        ax=-512,
        ay=256,
        az=1024,
        compass_heading=370,
        mx=-40,
        my=15,
        mz=99,
    )
    motion = protocol.unpack_motion(model.encode_motion())
    assert motion["pitch_mrad"] == 350
    assert motion["roll_mrad"] == -250
    assert motion["ax"] == -512
    assert motion["ay"] == 256
    assert motion["az"] == 1024
    assert motion["compass_heading"] == 10
    assert motion["mz"] == 99

    snap_json = json.dumps(model.snapshot())
    assert '"MICROBIT_V2"' in snap_json
