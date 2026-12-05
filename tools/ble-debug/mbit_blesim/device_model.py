"""Stateful virtual micro:bit model faithful to pxt-mbit-more-v2."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import time
from typing import Any

from . import protocol

TOUCH_PINS = (0, 1, 2)
BUTTON_NAMES = ("A", "B", "LOGO", "P0", "P1", "P2")


@dataclass
class PinState:
    pin_index: int
    mode: str = "INPUT"
    pull: protocol.PullMode = protocol.PullMode.NONE
    digital_in: int = 0
    digital_out: int = 0
    pwm_value: int = 0
    servo_angle: int = 0
    servo_range: int = 2000
    servo_center: int = 1500
    analog_in: int = 0
    event_type: protocol.PinEventType = protocol.PinEventType.NONE
    touch_mode: bool = False


@dataclass
class DisplayState:
    shadow_pixels: list[list[int]] = field(default_factory=lambda: [[0] * 5 for _ in range(5)])
    pixels: list[list[int]] = field(default_factory=lambda: [[0] * 5 for _ in range(5)])
    last_text: str | None = None
    last_text_delay_ms: int = 0


@dataclass
class AudioState:
    playing: bool = False
    period_us: int = 0
    frequency_hz: float = 0.0
    volume: int = 0


@dataclass
class SensorState:
    light_level: int = 128
    temperature_c: int = 20
    sound_level: int = 0
    pitch_mrad: int = 0
    roll_mrad: int = 0
    ax: int = 0
    ay: int = 0
    az: int = -1024
    compass_heading: int = 0
    mx: int = 0
    my: int = 0
    mz: int = 0


class VirtualMicrobitModel:
    """In-memory state machine mirroring MbitMoreDevice behavior for V1/V2."""

    def __init__(
        self,
        hardware: int = protocol.HardwareVersion.MICROBIT_V2,
    ) -> None:
        self.hardware = protocol.HardwareVersion(hardware)
        self.pins: dict[int, PinState] = {
            pin: PinState(pin_index=pin) for pin in protocol.GPIO_PINS
        }
        self.display = DisplayState()
        self.audio = AudioState()
        self.sensors = SensorState()
        self.mic_enabled: bool = False
        self.buttons_pressed: dict[str, bool] = {name: False for name in BUTTON_NAMES}
        self.received_data: dict[str, dict[str, Any]] = {}
        self.command_history: list[dict[str, Any]] = []
        self._start_ns = time.monotonic_ns()
        self._last_ts_ms = 0
        self.initialize_config()

    def initialize_config(self) -> None:
        """Apply MbitMoreDevice::initializeConfig (P0..P2 pull-up + input)."""
        for pin in TOUCH_PINS:
            state = self.pins[pin]
            state.mode = "INPUT"
            state.pull = protocol.PullMode.UP
            state.touch_mode = False

    def on_connected(self) -> None:
        """Reset connection-scoped pin defaults matching MbitMoreDevice::onBLEConnected."""
        self.initialize_config()

    def monotonic_timestamp_ms(self) -> int:
        """Return a strictly increasing millisecond timestamp for event notifications."""
        elapsed_ms = (time.monotonic_ns() - self._start_ns) // 1_000_000
        ts = max(int(elapsed_ms), self._last_ts_ms + 1)
        self._last_ts_ms = ts
        return ts

    def apply_command(self, data: bytes) -> dict[str, Any]:
        """Decode and apply a COMMAND_CH write payload to the virtual device state."""
        parsed = protocol.parse_command(data)
        self.command_history.append(parsed)
        if not parsed.get("ok"):
            return parsed

        group = parsed["group"]
        sub = parsed["subcommand"]

        if group == "CMD_CONFIG":
            if sub == "MIC":
                if self.hardware == protocol.HardwareVersion.MICROBIT_V2:
                    self.mic_enabled = bool(parsed["use"])
            elif sub == "TOUCH":
                pin = parsed["pin"]
                if pin in TOUCH_PINS:
                    enable = bool(parsed["enable"])
                    pin_state = self.pins[pin]
                    pin_state.touch_mode = enable
                    if enable:
                        pin_state.mode = "TOUCH"

        elif group == "CMD_PIN":
            pin = parsed["pin"]
            pin_state = self.pins.get(pin)
            if pin_state is not None:
                if sub == "SET_PULL":
                    pin_state.mode = "INPUT"
                    pin_state.pull = parsed["pull"]
                elif sub == "SET_OUTPUT":
                    pin_state.mode = "OUTPUT"
                    pin_state.digital_out = parsed["level"]
                elif sub == "SET_PWM":
                    pin_state.mode = "PWM"
                    max_pwm = 1022 if self.hardware == protocol.HardwareVersion.MICROBIT_V2 else 1021
                    pin_state.pwm_value = min(int(parsed["value"]), max_pwm)
                elif sub == "SET_SERVO":
                    pin_state.mode = "SERVO"
                    pin_state.servo_angle = int(parsed["angle"])
                    pin_state.servo_range = int(parsed["range"]) or 2000
                    pin_state.servo_center = int(parsed["center"]) or 1500
                elif sub == "SET_EVENT":
                    pin_state.event_type = parsed["event_type"]
                if pin in TOUCH_PINS:
                    pin_state.touch_mode = False

        elif group == "CMD_DISPLAY":
            if sub == "CLEAR":
                self.display.shadow_pixels = [[0] * 5 for _ in range(5)]
                self.display.pixels = [[0] * 5 for _ in range(5)]
            elif sub == "TEXT":
                self.display.last_text = parsed["text"]
                self.display.last_text_delay_ms = parsed["delay_ms"]
            elif sub == "PIXELS_0":
                for row_idx, row in enumerate(parsed["rows"]):
                    self.display.shadow_pixels[row_idx] = list(row)
            elif sub == "PIXELS_1":
                for offset, row in enumerate(parsed["rows"]):
                    self.display.shadow_pixels[3 + offset] = list(row)
                self.display.pixels = [list(r) for r in self.display.shadow_pixels]

        elif group == "CMD_AUDIO":
            if sub == "STOP_TONE":
                self.audio.playing = False
            elif sub == "PLAY_TONE":
                period_us = int(parsed["period_us"])
                volume = int(parsed["volume"])
                if period_us <= 0 or volume == 0:
                    self.audio.playing = False
                    self.audio.period_us = period_us
                    self.audio.frequency_hz = 0.0
                    self.audio.volume = volume
                else:
                    self.audio.playing = True
                    self.audio.period_us = period_us
                    self.audio.frequency_hz = float(parsed["frequency_hz"])
                    self.audio.volume = volume

        elif group == "CMD_DATA":
            if self.hardware == protocol.HardwareVersion.MICROBIT_V2:
                label = parsed["label"]
                prev_count = self.received_data.get(label, {}).get("count", 0)
                self.received_data[label] = {
                    "type": parsed["data_type"],
                    "value": parsed["value"],
                    "count": prev_count + 1,
                }

        return parsed

    def set_button(self, name: str, pressed: bool) -> None:
        key = name.upper()
        if key not in self.buttons_pressed:
            raise ValueError(f"Unknown button name: {name!r}")
        self.buttons_pressed[key] = bool(pressed)

    def set_digital_in(self, pin: int, level: int) -> None:
        if pin not in self.pins:
            raise ValueError(f"Unknown GPIO pin: {pin}")
        self.pins[pin].digital_in = 1 if level else 0

    def set_analog_in(self, pin: int, value: int) -> None:
        if pin not in TOUCH_PINS:
            raise ValueError(f"Analog input only supported on P0..P2, got P{pin}")
        self.pins[pin].analog_in = max(0, min(1023, int(value)))

    def set_sensors(
        self,
        *,
        light_level: int | None = None,
        temperature_c: int | None = None,
        sound_level: int | None = None,
    ) -> None:
        if light_level is not None:
            self.sensors.light_level = max(0, min(255, int(light_level)))
        if temperature_c is not None:
            self.sensors.temperature_c = max(-128, min(127, int(temperature_c)))
        if sound_level is not None:
            self.sensors.sound_level = max(0, min(255, int(sound_level)))

    def set_motion(
        self,
        *,
        pitch_mrad: int | None = None,
        roll_mrad: int | None = None,
        ax: int | None = None,
        ay: int | None = None,
        az: int | None = None,
        compass_heading: int | None = None,
        mx: int | None = None,
        my: int | None = None,
        mz: int | None = None,
    ) -> None:
        updates = {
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
        for key, val in updates.items():
            if val is not None:
                setattr(self.sensors, key, int(val) % 360 if key == "compass_heading" else int(val))

    def can_emit_pin_event(self, pin_index: int, event_id: int) -> bool:
        """Return whether the pin is configured to emit the given pin event."""
        pin_state = self.pins.get(pin_index)
        if pin_state is None:
            return False
        if pin_state.event_type == protocol.PinEventType.ON_EDGE:
            return event_id in (protocol.PinEventId.RISE, protocol.PinEventId.FALL)
        if pin_state.event_type == protocol.PinEventType.ON_PULSE:
            return event_id in (protocol.PinEventId.PULSE_HIGH, protocol.PinEventId.PULSE_LOW)
        return False

    def encode_config(self) -> bytes:
        return protocol.pack_config_response(
            hardware=int(self.hardware),
            protocol=int(protocol.ProtocolVersion.MBIT_MORE_V2),
            route=int(protocol.CommunicationRoute.BLE),
        )

    def encode_state(self) -> bytes:
        gpio_high = [
            pin
            for pin, st in self.pins.items()
            if st.mode == "INPUT" and st.digital_in == 1
        ]
        buttons: list[str] = []
        for name in ("A", "B"):
            if self.buttons_pressed[name]:
                buttons.append(name)
        if self.hardware == protocol.HardwareVersion.MICROBIT_V2 and self.buttons_pressed["LOGO"]:
            buttons.append("LOGO")
        for pin in TOUCH_PINS:
            name = f"P{pin}"
            if self.pins[pin].touch_mode and self.buttons_pressed[name]:
                buttons.append(name)

        sound = (
            self.sensors.sound_level
            if (self.hardware == protocol.HardwareVersion.MICROBIT_V2 and self.mic_enabled)
            else 0
        )
        return protocol.pack_state(
            gpio_high=gpio_high,
            buttons_pressed=buttons,
            light_level=self.sensors.light_level,
            temperature_c=self.sensors.temperature_c,
            sound_level=sound,
        )

    def encode_motion(self) -> bytes:
        s = self.sensors
        return protocol.pack_motion(
            pitch_mrad=s.pitch_mrad,
            roll_mrad=s.roll_mrad,
            ax=s.ax,
            ay=s.ay,
            az=s.az,
            compass_heading=s.compass_heading,
            mx=s.mx,
            my=s.my,
            mz=s.mz,
        )

    def encode_analog_in(self, pin_index: int) -> bytes:
        if pin_index not in TOUCH_PINS:
            return protocol.pack_analog_in(0)
        pin_state = self.pins[pin_index]
        value = pin_state.analog_in if pin_state.mode == "INPUT" else 0
        return protocol.pack_analog_in(value)

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of the virtual micro:bit state."""
        return {
            "hardware": self.hardware.name,
            "mic_enabled": self.mic_enabled,
            "buttons_pressed": dict(self.buttons_pressed),
            "pins": {
                str(pin): {
                    **asdict(st),
                    "pull": st.pull.name,
                    "event_type": st.event_type.name,
                }
                for pin, st in self.pins.items()
            },
            "display": asdict(self.display),
            "audio": asdict(self.audio),
            "sensors": asdict(self.sensors),
            "received_data": dict(self.received_data),
            "command_count": len(self.command_history),
        }
