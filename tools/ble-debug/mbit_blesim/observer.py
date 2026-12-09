"""Simultaneous observer daemon for real micro:bit V2 + Chrome WebBLE sessions (Rig 3)."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from http import HTTPStatus
import json
import logging
from pathlib import Path
import signal
import sys
import time
from typing import Any, Callable, Iterable

from serial.tools import list_ports

from .analyzer import analyze_session, format_report
from .cli import MICROBIT_USB_PID, MICROBIT_USB_VID, normalize_macos_serial_port

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 16 * 1024 * 1024


def parse_macos_log_timestamp(ts_str: str | None) -> int | None:
    """Parse macOS `log stream --style ndjson` timestamp string to UNIX epoch ms."""
    if not ts_str or not isinstance(ts_str, str):
        return None
    text = ts_str.strip()
    if not text:
        return None
    for parser_fn in (
        datetime.fromisoformat,
        lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M:%S.%f%z"),
        lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M:%S%z"),
    ):
        try:
            dt = parser_fn(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        except ValueError:
            continue
    return None


def list_microbit_usb_ports(ports: Iterable[Any] | None = None) -> list[str]:
    """Return sorted normalized `/dev/cu.*` device paths for connected micro:bit boards."""
    port_list = list(list_ports.comports()) if ports is None else list(ports)
    found: set[str] = set()
    for port in port_list:
        if getattr(port, "vid", None) == MICROBIT_USB_VID and getattr(port, "pid", None) == MICROBIT_USB_PID:
            found.add(normalize_macos_serial_port(port.device))
    return sorted(found)


class MacOSBluetoothLogger:
    """Stream `com.apple.bluetooth` logs via `/usr/bin/log stream --style ndjson`."""

    def __init__(
        self,
        output_path: Path,
        predicate: str = 'subsystem == "com.apple.bluetooth"',
    ) -> None:
        self.output_path = output_path
        self.predicate = predicate
        self.line_count = 0
        self._proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task[None] | None = None
        self._file = None

    async def start(self) -> bool:
        if sys.platform != "darwin":
            logger.info("Skipping macOS bluetoothd logger (platform=%s)", sys.platform)
            return False
        log_bin = Path("/usr/bin/log")
        if not log_bin.exists():
            logger.warning("/usr/bin/log not found; bluetoothd logging disabled")
            return False

        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.output_path.open("a", encoding="utf-8")
        self._proc = await asyncio.create_subprocess_exec(
            str(log_bin),
            "stream",
            "--predicate",
            self.predicate,
            "--style",
            "ndjson",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=4 * 1024 * 1024,
        )
        self._task = asyncio.create_task(self._read_loop())
        logger.info("Streaming macOS bluetoothd logs to %s", self.output_path)
        return True

    async def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        while True:
            raw = await self._proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("eventType") != "logEvent":
                continue

            ts_str = obj.get("timestamp")
            wall_ts_ms = parse_macos_log_timestamp(ts_str)
            if wall_ts_ms is None:
                wall_ts_ms = int(time.time() * 1000)
            proc_path = obj.get("processImagePath") or ""
            record = {
                "wall_ts_ms": wall_ts_ms,
                "timestamp": ts_str,
                "category": obj.get("category"),
                "type": obj.get("messageType"),
                "process": Path(proc_path).name if proc_path else None,
                "message": obj.get("eventMessage"),
            }
            if self._file is not None:
                self._file.write(json.dumps(record, ensure_ascii=False) + "\n")
                self._file.flush()
            self.line_count += 1

    async def stop(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                self._proc.kill()
                await self._proc.wait()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=1.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
        if self._file is not None:
            self._file.close()
            self._file = None


class UsbPortWatcher:
    """Poll connected micro:bit USB ports to detect resets or power drops."""

    def __init__(
        self,
        output_path: Path,
        *,
        interval_s: float = 1.0,
        port_lister: Callable[[], list[str]] = list_microbit_usb_ports,
        now_ms_fn: Callable[[], int] | None = None,
    ) -> None:
        self.output_path = output_path
        self.interval_s = interval_s
        self._port_lister = port_lister
        self._now_ms_fn = now_ms_fn or (lambda: int(time.time() * 1000))
        self.active_ports: list[str] = []
        self.event_count = 0
        self._initialized = False
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def poll_once(self) -> list[dict[str, Any]]:
        """Run one poll cycle and append any initial/transition events."""
        current = self._port_lister()
        wall_ts_ms = self._now_ms_fn()
        iso_ts = datetime.fromtimestamp(wall_ts_ms / 1000.0, tz=timezone.utc).astimezone().isoformat()
        emitted: list[dict[str, Any]] = []

        if not self._initialized:
            self._initialized = True
            self.active_ports = list(current)
            emitted.append(
                {
                    "wall_ts_ms": wall_ts_ms,
                    "iso_ts": iso_ts,
                    "event": "initial",
                    "port": current[0] if len(current) == 1 else None,
                    "ports": list(current),
                }
            )
        else:
            prev_set = set(self.active_ports)
            curr_set = set(current)
            for port in sorted(prev_set - curr_set):
                emitted.append(
                    {
                        "wall_ts_ms": wall_ts_ms,
                        "iso_ts": iso_ts,
                        "event": "detached",
                        "port": port,
                        "ports": list(current),
                    }
                )
            for port in sorted(curr_set - prev_set):
                emitted.append(
                    {
                        "wall_ts_ms": wall_ts_ms,
                        "iso_ts": iso_ts,
                        "event": "attached",
                        "port": port,
                        "ports": list(current),
                    }
                )
            self.active_ports = list(current)

        if emitted:
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            with self.output_path.open("a", encoding="utf-8") as fh:
                for ev in emitted:
                    fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
                    self.event_count += 1
                    if ev["event"] in ("detached", "attached"):
                        logger.warning("USB micro:bit %s: %s (active=%s)", ev["event"], ev["port"], ev["ports"])

        return emitted

    async def start(self) -> None:
        self._stop_event.clear()
        self.poll_once()
        self._task = asyncio.create_task(self._poll_loop())

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_s)
                break
            except asyncio.TimeoutError:
                self.poll_once()

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()


def is_disconnect_trigger(payload: dict[str, Any]) -> bool:
    """Return True if snapshot payload represents a disconnect/error event rather than smoke/manual."""
    triggers_raw = payload.get("triggers")
    triggers = [str(t) for t in triggers_raw if t] if isinstance(triggers_raw, list) else []
    if not triggers and payload.get("trigger"):
        triggers = [str(payload["trigger"])]
    if not triggers:
        return True
    return not all(t in ("smoke", "manual") for t in triggers)


class SnapshotCollectorServer:
    """Local HTTP/1.1 collector receiving automatic browser telemetry snapshots."""

    def __init__(
        self,
        session_dir: Path,
        *,
        host: str = "127.0.0.1",
        port: int = 8766,
        bt_logger: MacOSBluetoothLogger | None = None,
        usb_watcher: UsbPortWatcher | None = None,
        on_snapshot: Callable[[Path, dict[str, Any]], None] | None = None,
        stop_after_disconnects: int = 0,
        stop_event: asyncio.Event | None = None,
        auto_analyze: bool = True,
    ) -> None:
        self.session_dir = session_dir
        self.host = host
        self.port = port
        self.bt_logger = bt_logger
        self.usb_watcher = usb_watcher
        self.on_snapshot = on_snapshot
        self.stop_after_disconnects = stop_after_disconnects
        self.stop_event = stop_event
        self.auto_analyze = auto_analyze

        self.started_at_iso = datetime.now(timezone.utc).astimezone().isoformat()
        self._started_monotonic = time.monotonic()
        self.snapshots_received = 0
        self.disconnect_snapshots_received = 0
        self.latest_snapshot_path: Path | None = None
        self.latest_analysis: dict[str, Any] | None = None
        self.snapshot_history: list[dict[str, Any]] = []
        self._tcp_server: asyncio.AbstractServer | None = None

    @property
    def bound_port(self) -> int:
        if self._tcp_server is None or not self._tcp_server.sockets:
            return self.port
        return int(self._tcp_server.sockets[0].getsockname()[1])

    async def start(self) -> None:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self._tcp_server = await asyncio.start_server(
            self._handle_client,
            host=self.host,
            port=self.port,
        )
        logger.info("Observer collector listening on http://%s:%d", self.host, self.bound_port)

    async def stop(self) -> None:
        if self._tcp_server is not None:
            self._tcp_server.close()
            await self._tcp_server.wait_closed()
            self._tcp_server = None

    @staticmethod
    def _analysis_summary(analysis: dict[str, Any] | None) -> dict[str, Any] | None:
        if analysis is None:
            return None
        return {
            "probable_cause": analysis.get("probable_cause"),
            "findings": analysis.get("findings"),
            "anchor_ts_ms": analysis.get("anchor_ts_ms"),
            "anchor_iso": analysis.get("anchor_iso"),
            "counts": analysis.get("counts"),
        }

    def build_status_payload(self) -> dict[str, Any]:
        """Build status summary dict suitable for GET /status and session-summary.json."""
        return {
            "ok": True,
            "session_dir": str(self.session_dir),
            "started_at": self.started_at_iso,
            "uptime_s": round(time.monotonic() - self._started_monotonic, 2),
            "snapshots_received": self.snapshots_received,
            "disconnect_snapshots_received": self.disconnect_snapshots_received,
            "bt_log_lines": self.bt_logger.line_count if self.bt_logger else 0,
            "usb_events": self.usb_watcher.event_count if self.usb_watcher else 0,
            "active_usb_ports": list(self.usb_watcher.active_ports) if self.usb_watcher else [],
            "latest_snapshot": str(self.latest_snapshot_path) if self.latest_snapshot_path else None,
            "latest_analysis_summary": self._analysis_summary(self.latest_analysis),
            "snapshots": list(self.snapshot_history),
        }

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        should_stop = False
        try:
            raw_head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            writer.close()
            return

        try:
            head_text = raw_head.decode("latin-1")
            lines = head_text.split("\r\n")
            request_line = lines[0].split(" ")
            if len(request_line) < 2:
                await self._send_json(writer, HTTPStatus.BAD_REQUEST, {"error": "Malformed request line"})
                return
            method = request_line[0].upper()
            target = request_line[1].split("?", 1)[0]

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if method == "OPTIONS":
                await self._send_empty(writer, HTTPStatus.NO_CONTENT)
                return

            content_length = int(headers.get("content-length", "0"))
            if content_length > MAX_BODY_BYTES:
                await self._send_json(writer, HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Payload too large"})
                return

            body_bytes = b""
            if content_length > 0:
                body_bytes = await reader.readexactly(content_length)

            if method == "GET" and target == "/health":
                payload = {
                    "ok": True,
                    "session_dir": str(self.session_dir),
                    "snapshots_received": self.snapshots_received,
                    "disconnect_snapshots_received": self.disconnect_snapshots_received,
                    "bt_log_lines": self.bt_logger.line_count if self.bt_logger else 0,
                    "usb_events": self.usb_watcher.event_count if self.usb_watcher else 0,
                    "active_usb_ports": self.usb_watcher.active_ports if self.usb_watcher else [],
                }
                await self._send_json(writer, HTTPStatus.OK, payload)
                return

            if method == "GET" and target == "/status":
                await self._send_json(writer, HTTPStatus.OK, self.build_status_payload())
                return

            if method == "GET" and target == "/analysis":
                if self.latest_analysis is None:
                    await self._send_json(writer, HTTPStatus.NOT_FOUND, {"error": "No snapshot received yet"})
                else:
                    await self._send_json(writer, HTTPStatus.OK, self.latest_analysis)
                return

            if method == "POST" and target == "/browser-snapshot":
                if not body_bytes:
                    raise ValueError("Empty snapshot body")
                decoded = json.loads(body_bytes.decode("utf-8"))
                if not isinstance(decoded, dict):
                    raise ValueError("JSON body must be an object")

                self.snapshots_received += 1
                seq = self.snapshots_received
                is_disconnect = is_disconnect_trigger(decoded)
                if is_disconnect:
                    self.disconnect_snapshots_received += 1

                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                snap_path = self.session_dir / f"browser-snapshot-{seq:03d}-{stamp}.json"
                snap_path.write_text(
                    json.dumps(decoded, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                self.latest_snapshot_path = snap_path

                analysis: dict[str, Any] | None = None
                if self.auto_analyze:
                    try:
                        analysis = analyze_session(snap_path)
                        self.latest_analysis = analysis
                    except Exception as exc:
                        logger.warning("Auto-analysis failed for %s: %s", snap_path, exc)

                history_entry = {
                    "seq": seq,
                    "saved": str(snap_path),
                    "trigger": decoded.get("trigger"),
                    "triggers": decoded.get("triggers"),
                    "is_disconnect": is_disconnect,
                    "probable_cause": analysis.get("probable_cause") if analysis else None,
                }
                self.snapshot_history.append(history_entry)

                summary_line = {
                    "seq": seq,
                    "saved": str(snap_path),
                    "wall_ts_ms": decoded.get("wallTs") or int(time.time() * 1000),
                    "trigger": decoded.get("trigger"),
                    "triggers": decoded.get("triggers"),
                    "is_disconnect": is_disconnect,
                    "summary": decoded.get("summary"),
                }
                events_path = self.session_dir / "events.jsonl"
                with events_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(summary_line, ensure_ascii=False) + "\n")

                if self.on_snapshot is not None:
                    self.on_snapshot(snap_path, decoded)

                response_payload: dict[str, Any] = {
                    "ok": True,
                    "saved": str(snap_path),
                    "seq": seq,
                    "trigger": decoded.get("trigger"),
                    "is_disconnect": is_disconnect,
                }
                if analysis is not None:
                    response_payload["analysis"] = {
                        "probable_cause": analysis.get("probable_cause"),
                        "findings": analysis.get("findings"),
                        "anchor_ts_ms": analysis.get("anchor_ts_ms"),
                    }

                await self._send_json(writer, HTTPStatus.OK, response_payload)
                if (
                    self.stop_after_disconnects > 0
                    and self.disconnect_snapshots_received >= self.stop_after_disconnects
                    and self.stop_event is not None
                ):
                    should_stop = True
                return

            await self._send_json(writer, HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {method} {target}"})
        except (ValueError, json.JSONDecodeError) as exc:
            await self._send_json(writer, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            logger.exception("Unhandled error in Observer collector")
            await self._send_json(writer, HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
            if should_stop and self.stop_event is not None:
                self.stop_event.set()

    def _cors_headers(self) -> list[str]:
        return [
            "Access-Control-Allow-Origin: *",
            "Access-Control-Allow-Methods: GET, POST, OPTIONS",
            "Access-Control-Allow-Headers: Content-Type",
            "Access-Control-Allow-Private-Network: true",
            "Connection: close",
        ]

    async def _send_json(
        self,
        writer: asyncio.StreamWriter,
        status: HTTPStatus,
        payload: dict[str, Any],
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = [
            f"HTTP/1.1 {status.value} {status.phrase}",
            "Content-Type: application/json; charset=utf-8",
            f"Content-Length: {len(raw)}",
            *self._cors_headers(),
            "",
            "",
        ]
        writer.write("\r\n".join(headers).encode("ascii") + raw)
        await writer.drain()

    async def _send_empty(self, writer: asyncio.StreamWriter, status: HTTPStatus) -> None:
        headers = [
            f"HTTP/1.1 {status.value} {status.phrase}",
            "Content-Length: 0",
            *self._cors_headers(),
            "",
            "",
        ]
        writer.write("\r\n".join(headers).encode("ascii"))
        await writer.drain()


def default_session_dir(timestamp: str | None = None) -> Path:
    ts = timestamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path("logs") / f"observe-{ts}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mbit-ble-observe",
        description="Simultaneous observer for real micro:bit V2 + Chrome WebBLE disconnect debugging.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Collector HTTP host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8766, help="Collector HTTP port (default: 8766).")
    parser.add_argument(
        "--session-dir",
        type=Path,
        default=None,
        help="Session output directory (default: logs/observe-YYYYMMDD-HHMMSS).",
    )
    parser.add_argument("--no-bt-log", action="store_true", help="Disable macOS bluetoothd log stream.")
    parser.add_argument("--no-usb-watch", action="store_true", help="Disable micro:bit USB port polling.")
    parser.add_argument(
        "--usb-poll-interval",
        type=float,
        default=1.0,
        help="USB port poll interval in seconds (default: 1.0).",
    )
    parser.add_argument(
        "--stop-after-disconnects",
        type=int,
        default=0,
        help="Stop cleanly after receiving N disconnect snapshots (ignores smoke/manual). 0 = unlimited.",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=0.0,
        help="Maximum observation duration in seconds before clean exit. 0 = unlimited.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Logging verbosity (default: INFO).",
    )
    return parser


async def _run_observer(args: argparse.Namespace) -> None:
    session_dir = args.session_dir or default_session_dir()
    session_dir.mkdir(parents=True, exist_ok=True)

    bt_logger = None if args.no_bt_log else MacOSBluetoothLogger(session_dir / "macos-bluetooth.jsonl")
    usb_watcher = (
        None
        if args.no_usb_watch
        else UsbPortWatcher(session_dir / "usb-events.jsonl", interval_s=args.usb_poll_interval)
    )
    stop_event = asyncio.Event()

    def handle_snapshot(snap_path: Path, _payload: dict[str, Any]) -> None:
        analysis = collector.latest_analysis
        if analysis is not None:
            logger.info("Snapshot saved to %s\n%s", snap_path, format_report(analysis))
        else:
            logger.info("Snapshot saved to %s", snap_path)

    collector = SnapshotCollectorServer(
        session_dir,
        host=args.host,
        port=args.port,
        bt_logger=bt_logger,
        usb_watcher=usb_watcher,
        on_snapshot=handle_snapshot,
        stop_after_disconnects=args.stop_after_disconnects,
        stop_event=stop_event,
    )

    if bt_logger is not None:
        await bt_logger.start()
    if usb_watcher is not None:
        await usb_watcher.start()
    await collector.start()

    collector_url = f"http://{args.host}:{collector.bound_port}/browser-snapshot"
    print(
        "\n--- Phase A Observer Ready ---\n"
        f"Session Dir  : {session_dir.resolve()}\n"
        f"Collector    : {collector_url}\n"
        f"URL Query    : ?mbitMoreDebug=1&mbitMoreCollector={collector_url}\n"
        f"Console API  : window.__MBIT_MORE_DEBUG__.setCollectorUrl('{collector_url}')\n"
        f"Analyze Cmd  : uv run mbit-ble-analyze {session_dir}\n"
        "------------------------------\n",
        flush=True,
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        if args.duration > 0:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=args.duration)
            except asyncio.TimeoutError:
                logger.info("Observation duration reached (%.1fs); shutting down.", args.duration)
        else:
            await stop_event.wait()
    finally:
        await collector.stop()
        if usb_watcher is not None:
            await usb_watcher.stop()
        if bt_logger is not None:
            await bt_logger.stop()

        summary_payload = collector.build_status_payload()
        summary_payload["ended_at"] = datetime.now(timezone.utc).astimezone().isoformat()
        summary_path = session_dir / "session-summary.json"
        summary_path.write_text(
            json.dumps(summary_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"SESSION_SUMMARY_PATH={summary_path.resolve()}", flush=True)


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        asyncio.run(_run_observer(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
