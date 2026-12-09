"""Automated offline and live verification runner for Phase A observation setup."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import ssl
import sys
import tempfile
import time
from typing import Any
import urllib.error
from urllib.parse import urlparse
import urllib.request

from .observer import SnapshotCollectorServer, UsbPortWatcher


def _http_request(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    timeout: float = 5.0,
    allow_insecure_local_tls: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)

    context = None
    parsed = urlparse(url)
    if (
        allow_insecure_local_tls
        and parsed.scheme == "https"
        and parsed.hostname in ("127.0.0.1", "localhost", "0.0.0.0")
    ):
        context = ssl._create_unverified_context()

    with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        return resp.status, resp_headers, resp.read()


def _normalize_observer_base(observer_url: str) -> str:
    stripped = observer_url.rstrip("/")
    if stripped.endswith("/browser-snapshot"):
        return stripped[: -len("/browser-snapshot")]
    return stripped


def _build_synthetic_incident_snapshot(t0: int) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for i in range(10):
        entries.append(
            {
                "seq": 73383 + i,
                "ts": 2283000.0 + i * 50.0,
                "wallTs": t0 - (10 - i) * 60,
                "route": "ble",
                "op": "read",
                "ch": "STATE" if i % 2 == 0 else "MOTION",
                "rttMs": 55.0 + (i % 3),
                "inFlightCount": 1,
                "contention": False,
                "error": None,
            }
        )
    entries.extend(
        [
            {
                "seq": 73393,
                "ts": 2283575.1,
                "wallTs": t0,
                "route": "ble",
                "op": "read",
                "ch": "MOTION",
                "rttMs": 4804.7,
                "inFlightCount": 1,
                "contention": False,
                "error": "NetworkError: GATT Server is disconnected.",
            },
            {
                "seq": 73394,
                "ts": 2288077.8,
                "wallTs": t0 + 4503,
                "route": "ble",
                "op": "disconnectError",
                "ch": None,
                "rttMs": None,
                "inFlightCount": 1,
                "contention": False,
                "error": "micro:bit extension stopped receiving data",
            },
        ]
    )
    return {
        "exportedAt": "2026-12-09T02:00:00.000Z",
        "wallTs": t0 + 5500,
        "trigger": "disconnectError",
        "triggers": ["disconnectError"],
        "summary": {
            "totalEntries": len(entries),
            "route": "ble",
            "errorCount": 2,
        },
        "entries": entries,
    }


async def run_offline_verification() -> dict[str, Any]:
    """Spin up an ephemeral Phase A server and verify CORS/PNA, smoke, auto-stop, and analysis."""
    checks: list[dict[str, Any]] = []
    t0 = 1796657554070

    with tempfile.TemporaryDirectory(prefix="mbit-phase-a-verify-") as tmp_dir:
        session_dir = Path(tmp_dir)
        bt_log = session_dir / "macos-bluetooth.jsonl"
        bt_log.write_text(
            json.dumps(
                {
                    "wall_ts_ms": t0 + 4600,
                    "timestamp": "2026-12-09 10:00:00.000000+0900",
                    "category": "Server.LE",
                    "type": "Default",
                    "process": "bluetoothd",
                    "message": "Disconnecting peripheral due to Supervision timeout (0x08)",
                }
            )
            + "\n",
            encoding="utf-8",
        )

        usb_watcher = UsbPortWatcher(
            session_dir / "usb-events.jsonl",
            port_lister=lambda: ["/dev/cu.usbmodem1102"],
            now_ms_fn=lambda: t0 - 10_000,
        )
        usb_watcher.poll_once()

        stop_event = asyncio.Event()
        server = SnapshotCollectorServer(
            session_dir,
            host="127.0.0.1",
            port=0,
            usb_watcher=usb_watcher,
            stop_after_disconnects=1,
            stop_event=stop_event,
        )
        await server.start()
        base_url = f"http://127.0.0.1:{server.bound_port}"

        try:
            # 1. CORS & Private Network Access preflight
            status, headers, _ = await asyncio.to_thread(
                _http_request,
                f"{base_url}/browser-snapshot",
                method="OPTIONS",
            )
            cors_ok = (
                status == 204
                and headers.get("access-control-allow-origin") == "*"
                and headers.get("access-control-allow-private-network") == "true"
            )
            checks.append(
                {
                    "name": "cors_pna_preflight",
                    "passed": cors_ok,
                    "detail": f"status={status}, pna={headers.get('access-control-allow-private-network')}",
                }
            )

            # 2. Health endpoint
            h_status, _, h_raw = await asyncio.to_thread(
                _http_request,
                f"{base_url}/health",
                method="GET",
            )
            h_json = json.loads(h_raw.decode("utf-8"))
            health_ok = h_status == 200 and h_json.get("ok") is True
            checks.append(
                {
                    "name": "health_check",
                    "passed": health_ok,
                    "detail": f"status={h_status}, active_usb_ports={h_json.get('active_usb_ports')}",
                }
            )

            # 3. Smoke snapshot (must NOT trigger stop_after_disconnects)
            smoke_payload = {
                "wallTs": t0 - 20_000,
                "trigger": "smoke",
                "triggers": ["smoke"],
                "summary": {"totalEntries": 0, "errorCount": 0},
                "entries": [],
            }
            s_status, _, s_raw = await asyncio.to_thread(
                _http_request,
                f"{base_url}/browser-snapshot",
                method="POST",
                body=smoke_payload,
            )
            s_json = json.loads(s_raw.decode("utf-8"))
            smoke_ok = (
                s_status == 200
                and s_json.get("is_disconnect") is False
                and server.snapshots_received == 1
                and server.disconnect_snapshots_received == 0
                and not stop_event.is_set()
            )
            checks.append(
                {
                    "name": "smoke_snapshot",
                    "passed": smoke_ok,
                    "detail": f"seq={s_json.get('seq')}, is_disconnect={s_json.get('is_disconnect')}, stop_set={stop_event.is_set()}",
                }
            )

            # 4. Synthetic disconnect snapshot + auto-stop
            incident_payload = _build_synthetic_incident_snapshot(t0)
            d_status, _, d_raw = await asyncio.to_thread(
                _http_request,
                f"{base_url}/browser-snapshot",
                method="POST",
                body=incident_payload,
            )
            d_json = json.loads(d_raw.decode("utf-8"))
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                stop_triggered = True
            except asyncio.TimeoutError:
                stop_triggered = False

            d_cause = (d_json.get("analysis") or {}).get("probable_cause")
            disconnect_ok = (
                d_status == 200
                and d_json.get("is_disconnect") is True
                and d_cause == "timeout_with_bt_link_issue"
                and stop_triggered
            )
            checks.append(
                {
                    "name": "disconnect_snapshot_and_auto_stop",
                    "passed": disconnect_ok,
                    "detail": f"cause={d_cause}, is_disconnect={d_json.get('is_disconnect')}, auto_stopped={stop_triggered}",
                }
            )

            # 5. GET /status and GET /analysis
            st_status, _, st_raw = await asyncio.to_thread(
                _http_request,
                f"{base_url}/status",
                method="GET",
            )
            st_json = json.loads(st_raw.decode("utf-8"))
            an_status, _, an_raw = await asyncio.to_thread(
                _http_request,
                f"{base_url}/analysis",
                method="GET",
            )
            an_json = json.loads(an_raw.decode("utf-8"))
            endpoints_ok = (
                st_status == 200
                and st_json.get("disconnect_snapshots_received") == 1
                and an_status == 200
                and an_json.get("probable_cause") == "timeout_with_bt_link_issue"
                and len(an_json.get("timeline") or []) > 0
            )
            checks.append(
                {
                    "name": "status_and_analysis_endpoints",
                    "passed": endpoints_ok,
                    "detail": f"disconnect_count={st_json.get('disconnect_snapshots_received')}, timeline_len={len(an_json.get('timeline') or [])}",
                }
            )
        finally:
            await server.stop()

    all_passed = all(c["passed"] for c in checks)
    return {
        "ok": all_passed,
        "mode": "offline",
        "checks": checks,
    }


def run_live_verification(
    observer_url: str = "http://127.0.0.1:8766",
    extension_url: str = "https://127.0.0.1:5500/dist/microbitMore.mjs",
    *,
    check_extension: bool = True,
    send_smoke: bool = False,
    require_bt_log: bool | None = None,
) -> dict[str, Any]:
    """Verify live Phase A observer daemon, CORS/PNA, macOS bluetoothd stream, and built bundle."""
    base_url = _normalize_observer_base(observer_url)
    checks: list[dict[str, Any]] = []
    status_payload: dict[str, Any] | None = None

    # 1. Observer GET /status
    try:
        st_code, _, st_raw = _http_request(f"{base_url}/status", method="GET")
        status_payload = json.loads(st_raw.decode("utf-8"))
        st_ok = st_code == 200 and status_payload.get("ok") is True
        checks.append(
            {
                "name": "observer_status",
                "passed": st_ok,
                "detail": f"session_dir={status_payload.get('session_dir')}, active_usb_ports={status_payload.get('active_usb_ports')}",
            }
        )
    except Exception as exc:
        checks.append({"name": "observer_status", "passed": False, "detail": f"GET /status failed: {exc}"})

    # 2. Observer CORS / Private Network Access preflight
    try:
        opt_code, opt_headers, _ = _http_request(f"{base_url}/browser-snapshot", method="OPTIONS")
        cors_ok = (
            opt_code == 204
            and opt_headers.get("access-control-allow-origin") == "*"
            and opt_headers.get("access-control-allow-private-network") == "true"
        )
        checks.append(
            {
                "name": "observer_cors_pna",
                "passed": cors_ok,
                "detail": f"status={opt_code}, pna={opt_headers.get('access-control-allow-private-network')}",
            }
        )
    except Exception as exc:
        checks.append({"name": "observer_cors_pna", "passed": False, "detail": f"OPTIONS failed: {exc}"})

    # 3. macOS bluetoothd log stream active
    should_check_bt = (sys.platform == "darwin") if require_bt_log is None else require_bt_log
    if should_check_bt:
        bt_lines = (status_payload or {}).get("bt_log_lines", 0)
        if bt_lines <= 0 and status_payload is not None:
            for _ in range(2):
                time.sleep(1.0)
                try:
                    _, _, retry_raw = _http_request(f"{base_url}/status", method="GET")
                    status_payload = json.loads(retry_raw.decode("utf-8"))
                    bt_lines = status_payload.get("bt_log_lines", 0)
                    if bt_lines > 0:
                        break
                except Exception:
                    break
        bt_ok = bt_lines > 0
        detail = f"bt_log_lines={bt_lines}"
        if not bt_ok:
            detail += " (start without --no-bt-log or pass --no-bt-log-check if intentional)"
        checks.append({"name": "macos_bt_log_flowing", "passed": bt_ok, "detail": detail})

    # 4. Extension bundle served and includes Phase A hooks
    if check_extension:
        try:
            ext_code, _, ext_raw = _http_request(extension_url, method="GET")
            ext_text = ext_raw.decode("utf-8", errors="replace")
            has_collector = "mbitMoreCollector" in ext_text
            has_gatt_disc = "gattDisconnected" in ext_text
            ext_ok = ext_code == 200 and has_collector and has_gatt_disc
            checks.append(
                {
                    "name": "extension_bundle",
                    "passed": ext_ok,
                    "detail": f"status={ext_code}, bytes={len(ext_raw)}, has_collector={has_collector}, has_gattDisconnected={has_gatt_disc}",
                }
            )
        except Exception as exc:
            checks.append({"name": "extension_bundle", "passed": False, "detail": f"GET {extension_url} failed: {exc}"})

    # 5. Optional smoke POST
    if send_smoke:
        try:
            before_count = (status_payload or {}).get("snapshots_received", 0)
            smoke_payload = {
                "wallTs": int(time.time() * 1000),
                "trigger": "smoke",
                "triggers": ["smoke"],
                "summary": {"totalEntries": 0, "errorCount": 0},
                "entries": [],
            }
            p_code, _, p_raw = _http_request(
                f"{base_url}/browser-snapshot",
                method="POST",
                body=smoke_payload,
            )
            p_json = json.loads(p_raw.decode("utf-8"))
            _, _, after_raw = _http_request(f"{base_url}/status", method="GET")
            after_status = json.loads(after_raw.decode("utf-8"))
            after_count = after_status.get("snapshots_received", 0)
            smoke_ok = (
                p_code == 200
                and p_json.get("is_disconnect") is False
                and after_count >= before_count + 1
            )
            checks.append(
                {
                    "name": "smoke_post",
                    "passed": smoke_ok,
                    "detail": f"status={p_code}, snapshots_received={before_count}->{after_count}",
                }
            )
        except Exception as exc:
            checks.append({"name": "smoke_post", "passed": False, "detail": f"POST smoke failed: {exc}"})

    all_passed = all(c["passed"] for c in checks)
    return {
        "ok": all_passed,
        "mode": "live",
        "observer_url": base_url,
        "checks": checks,
        "observer_status": status_payload,
    }


def _format_text(result: dict[str, Any]) -> str:
    lines = [f"Phase A Verification ({result['mode']}): {'PASS' if result['ok'] else 'FAIL'}"]
    for c in result.get("checks", []):
        mark = "PASS" if c["passed"] else "FAIL"
        lines.append(f"  [{mark}] {c['name']}: {c['detail']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mbit-ble-verify-phase-a",
        description="Automated verification runner for the Phase A BLE disconnect observation stack.",
    )
    parser.add_argument(
        "--mode",
        choices=("offline", "live"),
        default="offline",
        help="Verification mode: self-contained offline test or live daemon/bundle check (default: offline).",
    )
    parser.add_argument(
        "--observer-url",
        default="http://127.0.0.1:8766",
        help="Base URL (or /browser-snapshot URL) of running mbit-ble-observe (default: http://127.0.0.1:8766).",
    )
    parser.add_argument(
        "--extension-url",
        default="https://127.0.0.1:5500/dist/microbitMore.mjs",
        help="URL of served dist/microbitMore.mjs bundle (default: https://127.0.0.1:5500/dist/microbitMore.mjs).",
    )
    parser.add_argument(
        "--no-extension-check",
        action="store_true",
        help="Skip checking extension bundle in live mode.",
    )
    parser.add_argument(
        "--no-bt-log-check",
        action="store_true",
        help="Skip checking macOS bluetoothd log flow in live mode.",
    )
    parser.add_argument(
        "--send-smoke",
        action="store_true",
        help="Send a non-disconnect smoke snapshot in live mode.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON output.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.mode == "offline":
        result = asyncio.run(run_offline_verification())
    else:
        result = run_live_verification(
            args.observer_url,
            args.extension_url,
            check_extension=not args.no_extension_check,
            send_smoke=args.send_smoke,
            require_bt_log=False if args.no_bt_log_check else None,
        )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_format_text(result))

    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
