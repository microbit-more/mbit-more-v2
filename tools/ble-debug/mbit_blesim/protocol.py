"""Microbit More v2 BLE GATT protocol constants and binary packet codecs."""

from __future__ import annotations

from enum import IntEnum
import struct
from typing import Any, Iterable

from bumble.core import AdvertisingData, UUID

SERVICE_UUID = "0b50f3e4-607f-4151-9091-7d008d6ffc5c"
COMMAND_CH_UUID = "0b500100-607f-4151-9091-7d008d6ffc5c"
STATE_CH_UUID = "0b500101-607f-4151-9091-7d008d6ffc5c"
MOTION_CH_UUID = "0b500102-607f-4151-9091-7d008d6ffc5c"
PIN_EVENT_CH_UUID = "0b500110-607f-4151-9091-7d008d6ffc5c"
ACTION_EVENT_CH_UUID = "0b500111-607f-4151-9091-7d008d6ffc5c"
ANALOG_IN_P0_CH_UUID = "0b500120-607f-4151-9091-7d008d6ffc5c"
ANALOG_IN_P1_CH_UUID = "0b500121-607f-4151-9091-7d008d6ffc5c"
ANALOG_IN_P2_CH_UUID = "0b500122-607f-4151-9091-7d008d6ffc5c"
MESSAGE_CH_UUID = "0b500130-607f-4151-9091-7d008d6ffc5c"

ANALOG_IN_CH_UUIDS = (
    ANALOG_IN_P0_CH_UUID,
    ANALOG_IN_P1_CH_UUID,
    ANALOG_IN_P2_CH_UUID,
)

GPIO_PINS = (0, 1, 2, 8, 12, 13, 14, 15, 16)

MAX_ADV_PAYLOAD_BYTES = 31
COMMAND_CH_SIZE = 20
STATE_CH_SIZE = 7
MOTION_CH_SIZE = 18
NOTIFY_CH_SIZE = 20
ANALOG_IN_CH_SIZE = 2
DATA_FORMAT_INDEX = 19
DATA_LABEL_SIZE = 8
DATA_TEXT_MAX_SIZE = 11


class HardwareVersion(IntEnum):
    MICROBIT_V1 = 1
    MICROBIT_V2 = 2


class ProtocolVersion(IntEnum):
    MBIT_MORE_V2 = 2


class CommunicationRoute(IntEnum):
    BLE = 0
    SERIAL = 1


class CommandGroup(IntEnum):
    CMD_CONFIG = 0x00
    CMD_PIN = 0x01
    CMD_DISPLAY = 0x02
    CMD_AUDIO = 0x03
    CMD_DATA = 0x04


class ConfigSubCommand(IntEnum):
    MIC = 0x01
    TOUCH = 0x02


class PinSubCommand(IntEnum):
    SET_OUTPUT = 0x01
    SET_PWM = 0x02
    SET_SERVO = 0x03
    SET_PULL = 0x04
    SET_EVENT = 0x05


class DisplaySubCommand(IntEnum):
    CLEAR = 0x00
    TEXT = 0x01
    PIXELS_0 = 0x02
    PIXELS_1 = 0x03


class AudioSubCommand(IntEnum):
    STOP_TONE = 0x00
    PLAY_TONE = 0x01


class DataSubCommand(IntEnum):
    NUMBER = 0x01
    TEXT = 0x02


class DataFormat(IntEnum):
    CONFIG = 0x10
    PIN_EVENT = 0x11
    ACTION_EVENT = 0x12
    DATA_NUMBER = 0x13
    DATA_TEXT = 0x14


class ActionEventType(IntEnum):
    BUTTON = 0x01
    GESTURE = 0x02


class ButtonComponentId(IntEnum):
    A = 1
    B = 2
    P0 = 100
    P1 = 101
    P2 = 102
    LOGO = 121


class ButtonStateBit(IntEnum):
    P0 = 24
    P1 = 25
    P2 = 26
    A = 27
    B = 28
    LOGO = 29


class ButtonEventId(IntEnum):
    DOWN = 1
    UP = 2
    CLICK = 3
    LONG_CLICK = 4
    HOLD = 5
    DOUBLE_CLICK = 6


class GestureId(IntEnum):
    TILT_UP = 1
    TILT_DOWN = 2
    TILT_LEFT = 3
    TILT_RIGHT = 4
    FACE_UP = 5
    FACE_DOWN = 6
    FREEFALL = 7
    G3 = 8
    G6 = 9
    G8 = 10
    SHAKE = 11


class PinEventId(IntEnum):
    RISE = 2
    FALL = 3
    PULSE_HIGH = 4
    PULSE_LOW = 5


class PullMode(IntEnum):
    NONE = 0
    DOWN = 1
    UP = 2


class PinEventType(IntEnum):
    NONE = 0
    ON_EDGE = 1
    ON_PULSE = 2
    ON_TOUCH = 3


def build_advertising_data(name: str = "BBC micro:bit [dbg]") -> bytes:
    """Build legacy ADV_IND payload (Flags + Complete Local Name <= 31 bytes)."""
    name_bytes = name.encode("utf-8")
    payload = bytes(
        AdvertisingData(
            [
                (AdvertisingData.FLAGS, bytes([0x06])),
                (AdvertisingData.COMPLETE_LOCAL_NAME, name_bytes),
            ]
        )
    )
    if len(payload) > MAX_ADV_PAYLOAD_BYTES:
        raise ValueError(
            f"Advertising data exceeds {MAX_ADV_PAYLOAD_BYTES} bytes "
            f"({len(payload)} bytes) for name={name!r}"
        )
    return payload


def build_scan_response_data(service_uuid: str = SERVICE_UUID) -> bytes:
    """Build SCAN_RSP payload containing the 128-bit Microbit More Service UUID."""
    payload = bytes(
        AdvertisingData(
            [
                (
                    AdvertisingData.COMPLETE_LIST_OF_128_BIT_SERVICE_CLASS_UUIDS,
                    UUID(service_uuid).to_bytes(),
                )
            ]
        )
    )
    if len(payload) > MAX_ADV_PAYLOAD_BYTES:
        raise ValueError(
            f"Scan response data exceeds {MAX_ADV_PAYLOAD_BYTES} bytes ({len(payload)} bytes)"
        )
    return payload


def pack_config_response(
    hardware: int = HardwareVersion.MICROBIT_V2,
    protocol: int = ProtocolVersion.MBIT_MORE_V2,
    route: int = CommunicationRoute.BLE,
) -> bytes:
    """Build 20-byte COMMAND_CH initial read response."""
    buf = bytearray(COMMAND_CH_SIZE)
    buf[0] = hardware & 0xFF
    buf[1] = protocol & 0xFF
    buf[2] = route & 0xFF
    return bytes(buf)


def pack_state(
    gpio_high: Iterable[int] = (),
    buttons_pressed: Iterable[str] = (),
    light_level: int = 128,
    temperature_c: int = 20,
    sound_level: int = 0,
) -> bytes:
    """Build 7-byte STATE_CH payload matching MbitMoreDevice::updateState."""
    bitmap = 0
    for pin in gpio_high:
        if 0 <= pin <= 23:
            bitmap |= 1 << pin
    button_map = {
        "P0": ButtonStateBit.P0,
        "P1": ButtonStateBit.P1,
        "P2": ButtonStateBit.P2,
        "A": ButtonStateBit.A,
        "B": ButtonStateBit.B,
        "LOGO": ButtonStateBit.LOGO,
    }
    for name in buttons_pressed:
        bit = button_map.get(name.upper())
        if bit is not None:
            bitmap |= 1 << int(bit)
    temp_encoded = max(0, min(255, temperature_c + 128))
    return struct.pack(
        "<IBBB",
        bitmap & 0xFFFFFFFF,
        max(0, min(255, light_level)),
        temp_encoded,
        max(0, min(255, sound_level)),
    )


def pack_motion(
    pitch_mrad: int = 0,
    roll_mrad: int = 0,
    ax: int = 0,
    ay: int = 0,
    az: int = -1024,
    compass_heading: int = 0,
    mx: int = 0,
    my: int = 0,
    mz: int = 0,
) -> bytes:
    """Build 18-byte MOTION_CH payload matching MbitMoreDevice::updateMotion."""
    return struct.pack(
        "<hhhhhHhhh",
        pitch_mrad,
        roll_mrad,
        ax,
        ay,
        az,
        compass_heading % 360,
        mx,
        my,
        mz,
    )


def pack_analog_in(value: int) -> bytes:
    """Build 2-byte ANALOG_IN_CH payload (0..1023)."""
    clamped = max(0, min(1023, int(value)))
    return struct.pack("<H", clamped)


def pack_button_event(
    component_id: int,
    event_id: int,
    timestamp_ms: int,
) -> bytes:
    """Build 20-byte ACTION_EVENT_CH button notification."""
    buf = bytearray(NOTIFY_CH_SIZE)
    buf[0] = ActionEventType.BUTTON
    struct.pack_into("<HBI", buf, 1, component_id, event_id, timestamp_ms & 0xFFFFFFFF)
    buf[DATA_FORMAT_INDEX] = DataFormat.ACTION_EVENT
    return bytes(buf)


def pack_gesture_event(gesture_id: int, timestamp_ms: int) -> bytes:
    """Build 20-byte ACTION_EVENT_CH gesture notification."""
    buf = bytearray(NOTIFY_CH_SIZE)
    buf[0] = ActionEventType.GESTURE
    struct.pack_into("<BI", buf, 1, gesture_id, timestamp_ms & 0xFFFFFFFF)
    buf[DATA_FORMAT_INDEX] = DataFormat.ACTION_EVENT
    return bytes(buf)


def pack_pin_event(pin_index: int, event_id: int, value: int) -> bytes:
    """Build 20-byte PIN_EVENT_CH notification."""
    buf = bytearray(NOTIFY_CH_SIZE)
    struct.pack_into("<BBI", buf, 0, pin_index & 0xFF, event_id & 0xFF, value & 0xFFFFFFFF)
    buf[DATA_FORMAT_INDEX] = DataFormat.PIN_EVENT
    return bytes(buf)


def _encode_label(label: str) -> bytes:
    encoded = label.encode("ascii", errors="replace")[:DATA_LABEL_SIZE]
    return encoded.ljust(DATA_LABEL_SIZE, b"\x00")


def pack_data_number(label: str, value: float) -> bytes:
    """Build 20-byte MESSAGE_CH numeric notification."""
    buf = bytearray(NOTIFY_CH_SIZE)
    buf[0:DATA_LABEL_SIZE] = _encode_label(label)
    struct.pack_into("<f", buf, DATA_LABEL_SIZE, float(value))
    buf[DATA_FORMAT_INDEX] = DataFormat.DATA_NUMBER
    return bytes(buf)


def pack_data_text(label: str, text: str) -> bytes:
    """Build 20-byte MESSAGE_CH text notification."""
    buf = bytearray(NOTIFY_CH_SIZE)
    buf[0:DATA_LABEL_SIZE] = _encode_label(label)
    encoded_text = text.encode("ascii", errors="replace")[:DATA_TEXT_MAX_SIZE]
    buf[DATA_LABEL_SIZE : DATA_LABEL_SIZE + len(encoded_text)] = encoded_text
    buf[DATA_FORMAT_INDEX] = DataFormat.DATA_TEXT
    return bytes(buf)


_SUBCOMMAND_ENUMS = {
    CommandGroup.CMD_CONFIG: ConfigSubCommand,
    CommandGroup.CMD_PIN: PinSubCommand,
    CommandGroup.CMD_DISPLAY: DisplaySubCommand,
    CommandGroup.CMD_AUDIO: AudioSubCommand,
    CommandGroup.CMD_DATA: DataSubCommand,
}


def decode_command_summary(data: bytes) -> dict[str, object]:
    """Decode a COMMAND_CH write payload into a human-readable summary dictionary."""
    if not data:
        return {"group": "EMPTY", "subcommand": None, "hex": ""}

    cmd_byte = data[0]
    group_val = cmd_byte >> 5
    sub_val = cmd_byte & 0x1F

    try:
        group = CommandGroup(group_val)
        group_name = group.name
        sub_enum = _SUBCOMMAND_ENUMS.get(group)
        if sub_enum is not None:
            try:
                sub_name: str | int = sub_enum(sub_val).name
            except ValueError:
                sub_name = f"0x{sub_val:02x}"
        else:
            sub_name = f"0x{sub_val:02x}"
    except ValueError:
        group_name = f"UNKNOWN(0x{group_val:02x})"
        sub_name = f"0x{sub_val:02x}"

    return {
        "group": group_name,
        "subcommand": sub_name,
        "length": len(data),
        "hex": bytes(data).hex(),
    }


def _err(summary: dict[str, object], reason: str, **extra: Any) -> dict[str, Any]:
    return {**summary, "ok": False, "error": reason, **extra}


def parse_command(data: bytes) -> dict[str, Any]:
    """Parse a COMMAND_CH write payload into structured fields without raising."""
    raw = bytes(data)
    summary = decode_command_summary(raw)
    if not raw:
        return _err(summary, "empty")

    group_val = raw[0] >> 5
    sub_val = raw[0] & 0x1F
    try:
        group = CommandGroup(group_val)
    except ValueError:
        return _err(summary, "unknown_group")

    if group == CommandGroup.CMD_CONFIG:
        if sub_val == ConfigSubCommand.MIC:
            if len(raw) < 2:
                return _err(summary, "truncated", expected_min=2)
            return {**summary, "ok": True, "use": raw[1] == 1}
        if sub_val == ConfigSubCommand.TOUCH:
            if len(raw) < 3:
                return _err(summary, "truncated", expected_min=3)
            return {**summary, "ok": True, "pin": raw[1], "enable": raw[2] == 1}
        return _err(summary, "unknown_subcommand")

    if group == CommandGroup.CMD_PIN:
        if sub_val == PinSubCommand.SET_OUTPUT:
            if len(raw) < 3:
                return _err(summary, "truncated", expected_min=3)
            return {**summary, "ok": True, "pin": raw[1], "level": 1 if raw[2] else 0}
        if sub_val == PinSubCommand.SET_PWM:
            if len(raw) < 4:
                return _err(summary, "truncated", expected_min=4)
            (value,) = struct.unpack_from("<H", raw, 2)
            return {**summary, "ok": True, "pin": raw[1], "value": value}
        if sub_val == PinSubCommand.SET_SERVO:
            if len(raw) < 8:
                return _err(summary, "truncated", expected_min=8)
            angle, rng, center = struct.unpack_from("<HHH", raw, 2)
            return {**summary, "ok": True, "pin": raw[1], "angle": angle, "range": rng, "center": center}
        if sub_val == PinSubCommand.SET_PULL:
            if len(raw) < 3:
                return _err(summary, "truncated", expected_min=3)
            try:
                pull = PullMode(raw[2])
            except ValueError:
                return _err(summary, "invalid_pull_mode", pin=raw[1], pull_raw=raw[2])
            return {**summary, "ok": True, "pin": raw[1], "pull": pull}
        if sub_val == PinSubCommand.SET_EVENT:
            if len(raw) < 3:
                return _err(summary, "truncated", expected_min=3)
            try:
                event_type = PinEventType(raw[2])
            except ValueError:
                return _err(summary, "invalid_event_type", pin=raw[1], event_type_raw=raw[2])
            return {**summary, "ok": True, "pin": raw[1], "event_type": event_type}
        return _err(summary, "unknown_subcommand")

    if group == CommandGroup.CMD_DISPLAY:
        if sub_val == DisplaySubCommand.CLEAR:
            return {**summary, "ok": True}
        if sub_val == DisplaySubCommand.TEXT:
            if len(raw) < 2:
                return _err(summary, "truncated", expected_min=2)
            delay_ms = raw[1] * 10
            text_bytes = raw[2:].split(b"\x00", 1)[0]
            text = text_bytes.decode("ascii", errors="replace")
            return {**summary, "ok": True, "delay_ms": delay_ms, "text": text}
        if sub_val == DisplaySubCommand.PIXELS_0:
            if len(raw) < 16:
                return _err(summary, "truncated", expected_min=16)
            rows = [list(raw[1 + i * 5 : 6 + i * 5]) for i in range(3)]
            return {**summary, "ok": True, "rows": rows}
        if sub_val == DisplaySubCommand.PIXELS_1:
            if len(raw) < 11:
                return _err(summary, "truncated", expected_min=11)
            rows = [list(raw[1 + i * 5 : 6 + i * 5]) for i in range(2)]
            return {**summary, "ok": True, "rows": rows}
        return _err(summary, "unknown_subcommand")

    if group == CommandGroup.CMD_AUDIO:
        if sub_val == AudioSubCommand.STOP_TONE:
            return {**summary, "ok": True}
        if sub_val == AudioSubCommand.PLAY_TONE:
            if len(raw) < 6:
                return _err(summary, "truncated", expected_min=6)
            (period_us,) = struct.unpack_from("<I", raw, 1)
            volume = raw[5]
            freq_hz = (1_000_000.0 / period_us) if period_us > 0 else 0.0
            return {**summary, "ok": True, "period_us": period_us, "volume": volume, "frequency_hz": freq_hz}
        return _err(summary, "unknown_subcommand")

    if group == CommandGroup.CMD_DATA:
        if sub_val == DataSubCommand.NUMBER:
            if len(raw) < 13:
                return _err(summary, "truncated", expected_min=13)
            label = raw[1:9].split(b"\x00", 1)[0].decode("ascii", errors="replace")
            (value,) = struct.unpack_from("<f", raw, 9)
            return {**summary, "ok": True, "data_type": "number", "label": label, "value": value}
        if sub_val == DataSubCommand.TEXT:
            if len(raw) < 9:
                return _err(summary, "truncated", expected_min=9)
            label = raw[1:9].split(b"\x00", 1)[0].decode("ascii", errors="replace")
            content = raw[9:20].split(b"\x00", 1)[0].decode("ascii", errors="replace")
            return {**summary, "ok": True, "data_type": "text", "label": label, "value": content}
        return _err(summary, "unknown_subcommand")

    return _err(summary, "unknown_group")


def unpack_state(data: bytes) -> dict[str, Any]:
    """Unpack a 7-byte STATE_CH payload."""
    if len(data) < STATE_CH_SIZE:
        raise ValueError(f"STATE_CH requires at least {STATE_CH_SIZE} bytes, got {len(data)}")
    bitmap, light_level, temp_encoded, sound_level = struct.unpack_from("<IBBB", data, 0)
    digital_level = {pin: (bitmap >> pin) & 1 for pin in GPIO_PINS}
    button_state = {
        bit.name: bool((bitmap >> int(bit)) & 1)
        for bit in ButtonStateBit
    }
    return {
        "digital_level": digital_level,
        "button_state": button_state,
        "light_level": light_level,
        "temperature_c": temp_encoded - 128,
        "sound_level": sound_level,
    }


def unpack_motion(data: bytes) -> dict[str, Any]:
    """Unpack an 18-byte MOTION_CH payload."""
    if len(data) < MOTION_CH_SIZE:
        raise ValueError(f"MOTION_CH requires at least {MOTION_CH_SIZE} bytes, got {len(data)}")
    pitch_mrad, roll_mrad, ax, ay, az, compass_heading, mx, my, mz = struct.unpack_from("<hhhhhHhhh", data, 0)
    return {
        "pitch_mrad": pitch_mrad,
        "roll_mrad": roll_mrad,
        "ax": ax,
        "ay": ay,
        "az": az,
        "compass_heading": compass_heading,
        "mx": mx,
        "my": my,
        "mz": mz,
    }


def unpack_analog_in(data: bytes) -> int:
    """Unpack a 2-byte ANALOG_IN_CH payload."""
    if len(data) < ANALOG_IN_CH_SIZE:
        raise ValueError(f"ANALOG_IN_CH requires at least {ANALOG_IN_CH_SIZE} bytes, got {len(data)}")
    (value,) = struct.unpack_from("<H", data, 0)
    return value
