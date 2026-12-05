"""CLI entrypoint for the Bumble-based Microbit More v2 BLE debug simulator."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import logging
from pathlib import Path
import signal
from typing import Any, Iterable

from bumble.transport import open_transport
from serial.tools import list_ports

from .control_api import ControlApiServer
from .fault_injector import FaultInjector, resolve_scenario_path
from .gatt_server import VirtualMicrobitServer
from .protocol import HardwareVersion

MICROBIT_USB_VID = 0x0D28
MICROBIT_USB_PID = 0x0204


def normalize_macos_serial_port(device: str) -> str:
    """Prefer /dev/cu.* over /dev/tty.* on macOS to avoid DCD open blocking."""
    if device.startswith("/dev/tty."):
        return f"/dev/cu.{device.removeprefix('/dev/tty.')}"
    return device


def discover_microbit_port(ports: Iterable[Any] | None = None) -> str | None:
    """Find the first connected micro:bit USB CDC-ACM port (VID 0x0D28 / PID 0x0204)."""
    port_list = list(list_ports.comports()) if ports is None else list(ports)
    for port in port_list:
        if getattr(port, "vid", None) == MICROBIT_USB_VID and getattr(port, "pid", None) == MICROBIT_USB_PID:
            return normalize_macos_serial_port(port.device)
    return None


def build_serial_transport_spec(port: str, baudrate: int = 115200) -> str:
    """Build a Bumble serial transport moniker (`serial:<path>,<baudrate>`)."""
    normalized = normalize_macos_serial_port(port)
    return f"serial:{normalized},{baudrate}"


def default_snoop_path(timestamp: str | None = None) -> Path:
    ts = timestamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path("logs") / f"session-{ts}.btsnoop"


def default_jsonl_path(timestamp: str | None = None) -> Path:
    ts = timestamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path("logs") / f"session-{ts}.jsonl"


def _print_serial_ports() -> None:
    ports = list(list_ports.comports())
    if not ports:
        print("No serial ports found.")
        return
    for port in ports:
        vid_pid = (
            f"{port.vid:04x}:{port.pid:04x}"
            if port.vid is not None and port.pid is not None
            else "----:----"
        )
        marker = " [micro:bit]" if (port.vid == MICROBIT_USB_VID and port.pid == MICROBIT_USB_PID) else ""
        device_name = normalize_macos_serial_port(port.device)
        print(f"{device_name}\t{vid_pid}\t{port.description}{marker}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mbit-blesim",
        description="Run a Bumble virtual micro:bit GATT server over an HCI controller.",
    )
    parser.add_argument(
        "--transport",
        help="Bumble transport moniker (e.g. serial:/dev/cu.usbmodem1102,115200 or usb:1915:521f).",
    )
    parser.add_argument(
        "--auto-port",
        action="store_true",
        help="Auto-detect a connected micro:bit USB serial port (VID 0x0D28, PID 0x0204).",
    )
    parser.add_argument(
        "--baudrate",
        type=int,
        default=115200,
        help="UART baudrate used with --auto-port (default: 115200).",
    )
    parser.add_argument(
        "--list-ports",
        action="store_true",
        help="List detected serial ports and exit.",
    )
    parser.add_argument(
        "--hw",
        choices=("v2", "v1"),
        default="v2",
        help="Hardware version reported in COMMAND_CH (default: v2).",
    )
    parser.add_argument(
        "--name",
        default="BBC micro:bit [dbg]",
        help="Advertised BLE device name (default: 'BBC micro:bit [dbg]').",
    )
    parser.add_argument(
        "--address",
        default="F0:F1:F2:F3:F4:55",
        help="Static random BLE address (default: F0:F1:F2:F3:F4:55).",
    )
    parser.add_argument(
        "--snoop",
        type=Path,
        default=None,
        help="Path to write .btsnoop HCI capture (default: logs/session-<timestamp>.btsnoop).",
    )
    parser.add_argument(
        "--no-snoop",
        action="store_true",
        help="Disable .btsnoop HCI capture output.",
    )
    parser.add_argument(
        "--jsonl",
        type=Path,
        default=None,
        help="Path to write JSONL event log (default: logs/session-<timestamp>.jsonl).",
    )
    parser.add_argument(
        "--no-jsonl",
        action="store_true",
        help="Disable JSONL event log output.",
    )
    parser.add_argument(
        "--scenario",
        default=None,
        help="Preset scenario name (e.g. s1_gatt_contention) or JSON file path.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="PRNG seed override for deterministic fault injection.",
    )
    parser.add_argument(
        "--control-host",
        default="127.0.0.1",
        help="Host for local HTTP control API (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--control-port",
        type=int,
        default=8765,
        help="Port for local HTTP control API (default: 8765).",
    )
    parser.add_argument(
        "--no-control-api",
        action="store_true",
        help="Disable the local HTTP control API server.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Logging verbosity (default: INFO).",
    )
    return parser


async def _run_server(args: argparse.Namespace) -> None:
    if args.transport:
        transport_spec = args.transport
    elif args.auto_port:
        port = discover_microbit_port()
        if port is None:
            raise SystemExit(
                "Error: No micro:bit USB serial port found (VID 0x0D28 / PID 0x0204). "
                "Run with --list-ports or pass --transport explicitly."
            )
        transport_spec = build_serial_transport_spec(port, baudrate=args.baudrate)
    else:
        raise SystemExit("Error: specify either --transport <moniker> or --auto-port.")

    hardware = (
        HardwareVersion.MICROBIT_V2 if args.hw == "v2" else HardwareVersion.MICROBIT_V1
    )
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    snoop_path = None if args.no_snoop else (args.snoop or default_snoop_path(ts))
    jsonl_path = None if args.no_jsonl else (args.jsonl or default_jsonl_path(ts))

    injector = FaultInjector(seed_override=args.seed)
    if args.scenario:
        scenario_path = resolve_scenario_path(args.scenario)
        injector.load_file(scenario_path)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    log = logging.getLogger(__name__)
    log.info("Opening HCI transport: %s", transport_spec)
    async with await open_transport(transport_spec) as (hci_source, hci_sink):
        server = VirtualMicrobitServer(
            name=args.name,
            address=args.address,
            hardware=hardware,
            snoop_path=snoop_path,
            jsonl_path=jsonl_path,
            fault_injector=injector,
        )
        server.attach_hci(hci_source, hci_sink)
        await server.start()

        control_api: ControlApiServer | None = None
        if not args.no_control_api:
            control_api = ControlApiServer(
                server,
                host=args.control_host,
                port=args.control_port,
            )
            await control_api.start()

        terminated = getattr(hci_source, "terminated", None)
        stop_task = asyncio.create_task(stop_event.wait())
        wait_tasks: set[asyncio.Task[Any]] = {stop_task}
        term_task: asyncio.Task[Any] | None = None
        if isinstance(terminated, asyncio.Future):
            term_task = asyncio.ensure_future(terminated)
            wait_tasks.add(term_task)
        try:
            await asyncio.wait(wait_tasks, return_when=asyncio.FIRST_COMPLETED)
            if term_task is not None and term_task.done() and not stop_event.is_set():
                log.error("HCI transport connection lost (USB disconnected or host slept).")
                raise SystemExit(1)
        finally:
            stop_task.cancel()
            if control_api is not None:
                await control_api.stop()
            await server.stop()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_ports:
        _print_serial_ports()
        return 0

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        asyncio.run(_run_server(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
