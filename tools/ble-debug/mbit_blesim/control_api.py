"""Lightweight stdlib asyncio HTTP/JSON control API for mbit-blesim."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import protocol
from .fault_injector import list_scenarios
from .gatt_server import VirtualMicrobitServer

logger = logging.getLogger(__name__)


class ControlApiServer:
    """Local HTTP/1.1 JSON server for injecting faults and driving virtual sensors."""

    def __init__(
        self,
        server: VirtualMicrobitServer,
        host: str = "127.0.0.1",
        port: int = 8765,
        scenarios_dir: Path | None = None,
    ) -> None:
        self.ble_server = server
        self.host = host
        self.port = port
        self.scenarios_dir = scenarios_dir
        self._tcp_server: asyncio.AbstractServer | None = None

    @property
    def bound_port(self) -> int:
        if self._tcp_server is None or not self._tcp_server.sockets:
            return self.port
        return int(self._tcp_server.sockets[0].getsockname()[1])

    async def start(self) -> None:
        self._tcp_server = await asyncio.start_server(
            self._handle_client,
            host=self.host,
            port=self.port,
        )
        logger.info("Control API listening on http://%s:%d", self.host, self.bound_port)

    async def stop(self) -> None:
        if self._tcp_server is not None:
            self._tcp_server.close()
            await self._tcp_server.wait_closed()
            self._tcp_server = None

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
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
            target = request_line[1]

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            content_length = int(headers.get("content-length", "0"))
            body_bytes = b""
            if content_length > 0:
                body_bytes = await reader.readexactly(content_length)

            if method == "OPTIONS":
                await self._send_empty(writer, HTTPStatus.NO_CONTENT)
                return

            parsed_url = urlsplit(target)
            path = parsed_url.path
            query = parse_qs(parsed_url.query)

            body_json: dict[str, Any] = {}
            if body_bytes:
                decoded = json.loads(body_bytes.decode("utf-8"))
                if not isinstance(decoded, dict):
                    raise ValueError("JSON body must be an object")
                body_json = decoded

            status, payload = await self._dispatch(method, path, query, body_json)
            await self._send_json(writer, status, payload)
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            await self._send_json(writer, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except FileNotFoundError as exc:
            await self._send_json(writer, HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except Exception as exc:
            logger.exception("Unhandled error in Control API")
            await self._send_json(writer, HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _dispatch(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
        body: dict[str, Any],
    ) -> tuple[HTTPStatus, dict[str, Any]]:
        srv = self.ble_server

        if method == "GET" and path == "/status":
            return HTTPStatus.OK, srv.status_summary()

        if method == "GET" and path == "/state":
            return HTTPStatus.OK, srv.model.snapshot()

        if method == "GET" and path == "/scenarios":
            return HTTPStatus.OK, {"scenarios": list_scenarios(self.scenarios_dir)}

        if method == "GET" and path == "/events":
            limit_raw = (query.get("limit") or ["100"])[0]
            limit = max(1, min(2000, int(limit_raw)))
            return HTTPStatus.OK, {"events": srv.fault_injector.recent_events(limit=limit)}

        if method == "POST" and path == "/scenario":
            spec = body.get("name") or body.get("path")
            if not spec:
                raise ValueError("Expected 'name' or 'path' in JSON body")
            loaded = await srv.load_scenario(str(spec), scenarios_dir=self.scenarios_dir)
            return HTTPStatus.OK, {"ok": True, "profile": loaded}

        if method == "POST" and path == "/faults":
            profile = srv.fault_injector.load_dict(body)
            srv._write_jsonl("faults_updated", name=profile.name)
            if profile.link.conn_interval_min_ms is not None and srv.active_connection is not None:
                await srv.apply_link_parameters(
                    conn_interval_min_ms=profile.link.conn_interval_min_ms,
                    conn_interval_max_ms=profile.link.conn_interval_max_ms or profile.link.conn_interval_min_ms,
                    max_latency=profile.link.max_latency,
                    supervision_timeout_ms=profile.link.supervision_timeout_ms,
                    use_l2cap=profile.link.use_l2cap,
                )
            return HTTPStatus.OK, {"ok": True, "profile": profile.to_dict()}

        if method == "POST" and path == "/faults/reset":
            profile = srv.fault_injector.reset()
            srv._write_jsonl("faults_reset")
            return HTTPStatus.OK, {"ok": True, "profile": profile.to_dict()}

        if method == "POST" and path == "/sensors":
            srv.model.set_sensors(
                light_level=body.get("light_level"),
                temperature_c=body.get("temperature_c"),
                sound_level=body.get("sound_level"),
            )
            return HTTPStatus.OK, {"ok": True, "sensors": srv.model.snapshot()["sensors"]}

        if method == "POST" and path == "/motion":
            srv.model.set_motion(
                pitch_mrad=body.get("pitch_mrad"),
                roll_mrad=body.get("roll_mrad"),
                ax=body.get("ax"),
                ay=body.get("ay"),
                az=body.get("az"),
                compass_heading=body.get("compass_heading"),
                mx=body.get("mx"),
                my=body.get("my"),
                mz=body.get("mz"),
            )
            return HTTPStatus.OK, {"ok": True, "sensors": srv.model.snapshot()["sensors"]}

        if method == "POST" and path == "/analog":
            pin = int(body["pin"])
            value = int(body["value"])
            srv.model.set_analog_in(pin, value)
            return HTTPStatus.OK, {"ok": True, "pin": pin, "value": srv.model.pins[pin].analog_in}

        if method == "POST" and path == "/button":
            name = str(body["name"]).upper()
            if "pressed" in body:
                srv.model.set_button(name, bool(body["pressed"]))
            sent = 0
            if "event" in body and body["event"] is not None:
                comp_id = protocol.ButtonComponentId[name]
                event_id = protocol.ButtonEventId[str(body["event"]).upper()]
                ts = body.get("timestamp_ms")
                sent = await srv.notify_button_event(
                    int(comp_id),
                    int(event_id),
                    timestamp_ms=int(ts) if ts is not None else None,
                )
            return HTTPStatus.OK, {
                "ok": True,
                "button": name,
                "pressed": srv.model.buttons_pressed.get(name),
                "notified": sent,
            }

        if method == "POST" and path == "/gesture":
            gesture_name = str(body["gesture"]).upper()
            gesture_id = protocol.GestureId[gesture_name]
            ts = body.get("timestamp_ms")
            sent = await srv.notify_gesture_event(
                int(gesture_id),
                timestamp_ms=int(ts) if ts is not None else None,
            )
            return HTTPStatus.OK, {"ok": True, "gesture": gesture_name, "notified": sent}

        if method == "POST" and path == "/pin-event":
            pin = int(body["pin"])
            event_name = str(body["event"]).upper()
            event_id = protocol.PinEventId[event_name]
            val = body.get("value")
            sent = await srv.notify_pin_event(
                pin,
                int(event_id),
                value=int(val) if val is not None else None,
            )
            return HTTPStatus.OK, {"ok": True, "pin": pin, "event": event_name, "notified": sent}

        if method == "POST" and path == "/data":
            label = str(body["label"])
            value = body["value"]
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                sent = await srv.notify_data_number(label, float(value))
                data_type = "number"
            else:
                sent = await srv.notify_data_text(label, str(value))
                data_type = "text"
            return HTTPStatus.OK, {"ok": True, "label": label, "type": data_type, "notified": sent}

        if method == "POST" and path == "/notify/raw":
            channel = str(body["channel"])
            payload = bytes.fromhex(str(body["hex"]))
            sent = await srv.notify_raw(channel, payload)
            return HTTPStatus.OK, {"ok": True, "channel": channel, "length": len(payload), "notified": sent}

        if method == "POST" and path == "/notify/burst":
            channel = str(body["channel"])
            count = int(body.get("count", 5))
            interval_ms = float(body.get("interval_ms", 5.0))
            if "hex" in body:
                payloads = [bytes.fromhex(str(body["hex"])) for _ in range(count)]
            else:
                payloads = [
                    protocol.pack_button_event(
                        protocol.ButtonComponentId.A,
                        protocol.ButtonEventId.CLICK,
                        srv.model.monotonic_timestamp_ms(),
                    )
                    for _ in range(count)
                ]
            sent = await srv.notify_burst(channel, payloads, interval_ms=interval_ms)
            return HTTPStatus.OK, {"ok": True, "channel": channel, "notified": sent}

        if method == "POST" and path == "/link/update-params":
            min_ms = float(body["conn_interval_min_ms"])
            max_ms = float(body.get("conn_interval_max_ms", min_ms))
            latency = int(body.get("max_latency", 0))
            timeout_ms = float(body.get("supervision_timeout_ms", 4000.0))
            use_l2cap = bool(body.get("use_l2cap", True))
            updated = await srv.apply_link_parameters(
                conn_interval_min_ms=min_ms,
                conn_interval_max_ms=max_ms,
                max_latency=latency,
                supervision_timeout_ms=timeout_ms,
                use_l2cap=use_l2cap,
            )
            return HTTPStatus.OK, {"ok": updated}

        if method == "POST" and path == "/link/disconnect":
            reason = int(body.get("reason", 0x13))
            disconnected = await srv.force_disconnect(reason=reason)
            return HTTPStatus.OK, {"ok": disconnected, "reason": reason}

        return HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {method} {path}"}

    async def _send_json(
        self,
        writer: asyncio.StreamWriter,
        status: HTTPStatus,
        payload: dict[str, Any],
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = (
            f"HTTP/1.1 {status.value} {status.phrase}\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(raw)}\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
            "Access-Control-Allow-Headers: Content-Type\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")
        writer.write(headers + raw)
        await writer.drain()

    async def _send_empty(self, writer: asyncio.StreamWriter, status: HTTPStatus) -> None:
        headers = (
            f"HTTP/1.1 {status.value} {status.phrase}\r\n"
            "Content-Length: 0\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
            "Access-Control-Allow-Headers: Content-Type\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")
        writer.write(headers)
        await writer.drain()
