"""Tests for the Phase A observer daemon and timeline correlation analyzer."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import urllib.error
import urllib.request

import pytest

from mbit_blesim.analyzer import analyze_session, format_report
from mbit_blesim.observer import (
    SnapshotCollectorServer,
    UsbPortWatcher,
    is_disconnect_trigger,
    parse_macos_log_timestamp,
)
from mbit_blesim.verify_phase_a import run_offline_verification


def _http_request(url: str, *, method: str = "GET", body: dict | None = None) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=5) as resp:
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        return resp.status, resp_headers, resp.read()


def test_parse_macos_log_timestamp() -> None:
    ts_str = "2026-12-09 10:10:16.529680+0900"
    parsed = parse_macos_log_timestamp(ts_str)
    expected = int(datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S.%f%z").timestamp() * 1000)
    assert parsed == expected
    assert parse_macos_log_timestamp("") is None
    assert parse_macos_log_timestamp(None) is None
    assert parse_macos_log_timestamp("not-a-timestamp") is None


@pytest.mark.asyncio
async def test_snapshot_collector_server_cors_and_save(tmp_path: Path) -> None:
    session_dir = tmp_path / "observe-test"
    saved_callbacks: list[Path] = []
    server = SnapshotCollectorServer(
        session_dir,
        host="127.0.0.1",
        port=0,
        on_snapshot=lambda path, _payload: saved_callbacks.append(path),
    )
    await server.start()
    try:
        base_url = f"http://127.0.0.1:{server.bound_port}"

        status, headers, _ = await asyncio.to_thread(
            _http_request,
            f"{base_url}/browser-snapshot",
            method="OPTIONS",
        )
        assert status == 204
        assert headers.get("access-control-allow-origin") == "*"
        assert headers.get("access-control-allow-private-network") == "true"

        snapshot_payload = {
            "wallTs": 1796657559573,
            "trigger": "disconnectError",
            "triggers": ["disconnectError"],
            "summary": {"totalEntries": 1, "errorCount": 1},
            "entries": [
                {
                    "seq": 73394,
                    "wallTs": 1796657558573,
                    "op": "disconnectError",
                    "error": "micro:bit extension stopped receiving data",
                }
            ],
        }
        status, headers, raw = await asyncio.to_thread(
            _http_request,
            f"{base_url}/browser-snapshot",
            method="POST",
            body=snapshot_payload,
        )
        assert status == 200
        assert headers.get("access-control-allow-origin") == "*"
        resp_json = json.loads(raw.decode("utf-8"))
        assert resp_json["ok"] is True
        assert resp_json["seq"] == 1
        saved_path = Path(resp_json["saved"])
        assert saved_path.exists()
        assert saved_callbacks == [saved_path]

        events_lines = (session_dir / "events.jsonl").read_text(encoding="utf-8").strip().splitlines()
        assert len(events_lines) == 1

        health_status, _, health_raw = await asyncio.to_thread(
            _http_request,
            f"{base_url}/health",
            method="GET",
        )
        assert health_status == 200
        health_json = json.loads(health_raw.decode("utf-8"))
        assert health_json["snapshots_received"] == 1
        assert health_json["ok"] is True
    finally:
        await server.stop()


def test_usb_port_watcher_detects_transitions(tmp_path: Path) -> None:
    usb_log = tmp_path / "usb-events.jsonl"
    snapshots = [
        ["/dev/cu.usbmodem1102"],
        ["/dev/cu.usbmodem1102"],
        [],
        ["/dev/cu.usbmodem1102"],
    ]
    idx = {"i": 0}
    ts = {"t": 1796657550000}

    def fake_ports() -> list[str]:
        val = snapshots[idx["i"]]
        idx["i"] += 1
        return val

    def fake_now() -> int:
        ts["t"] += 1000
        return ts["t"]

    watcher = UsbPortWatcher(usb_log, port_lister=fake_ports, now_ms_fn=fake_now)

    ev0 = watcher.poll_once()
    assert [e["event"] for e in ev0] == ["initial"]

    ev1 = watcher.poll_once()
    assert ev1 == []

    ev2 = watcher.poll_once()
    assert [e["event"] for e in ev2] == ["detached"]
    assert ev2[0]["port"] == "/dev/cu.usbmodem1102"

    ev3 = watcher.poll_once()
    assert [e["event"] for e in ev3] == ["attached"]

    lines = [json.loads(line) for line in usb_log.read_text(encoding="utf-8").splitlines()]
    assert [line["event"] for line in lines] == ["initial", "detached", "attached"]


def _make_incident_snapshot(
    *,
    include_gatt_disconnected_before: bool = False,
    include_hidden_visibility: bool = False,
) -> dict:
    # Matches the exact timing of the user's bug report:
    # seq 73393 MOTION read starts at 1796657554070, hangs 4804.7ms,
    # seq 73394 disconnectError fires at 1796657558573 (+4503ms).
    t0 = 1796657554070
    entries = []
    for i in range(10):
        entries.append(
            {
                "seq": 73383 + i,
                "wallTs": t0 - (10 - i) * 60,
                "op": "read",
                "ch": "STATE" if i % 2 == 0 else "MOTION",
                "rttMs": 55.0 + (i % 3),
                "error": None,
            }
        )
    if include_hidden_visibility:
        entries.append(
            {
                "seq": 73392,
                "wallTs": t0 - 5000,
                "op": "visibility",
                "ch": None,
                "rttMs": None,
                "error": None,
                "meta": {"state": "hidden"},
            }
        )
    if include_gatt_disconnected_before:
        entries.append(
            {
                "seq": 73392,
                "wallTs": t0 + 2000,
                "op": "gattDisconnected",
                "ch": None,
                "rttMs": None,
                "error": "gattserverdisconnected",
                "meta": {"serverConnected": False},
            }
        )
    entries.extend(
        [
            {
                "seq": 73393,
                "wallTs": t0,
                "op": "read",
                "ch": "MOTION",
                "rttMs": 4804.7,
                "error": "NetworkError: GATT Server is disconnected.",
            },
            {
                "seq": 73394,
                "wallTs": t0 + 4503,
                "op": "disconnectError",
                "ch": None,
                "rttMs": None,
                "error": "micro:bit extension stopped receiving data",
            },
        ]
    )
    return {
        "wallTs": t0 + 5500,
        "trigger": "disconnectError",
        "triggers": ["disconnectError"],
        "summary": {"totalEntries": len(entries), "errorCount": 2},
        "entries": entries,
    }


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(r) for r in records) + "\n",
        encoding="utf-8",
    )


def test_analyzer_classifies_all_phase_a_scenarios(tmp_path: Path) -> None:
    t0 = 1796657554070

    # (a) timeout_with_bt_link_issue
    dir_a = tmp_path / "case_a"
    dir_a.mkdir()
    (dir_a / "browser-snapshot-001.json").write_text(
        json.dumps(_make_incident_snapshot()), encoding="utf-8"
    )
    _write_jsonl(
        dir_a / "usb-events.jsonl",
        [{"wall_ts_ms": t0 - 30000, "event": "initial", "port": "/dev/cu.usbmodem1102", "ports": ["/dev/cu.usbmodem1102"]}],
    )
    _write_jsonl(
        dir_a / "macos-bluetooth.jsonl",
        [
            {
                "wall_ts_ms": t0 + 4600,
                "category": "Server.LE",
                "type": "Default",
                "process": "bluetoothd",
                "message": "Disconnecting peripheral due to Supervision timeout (0x08)",
            }
        ],
    )
    res_a = analyze_session(dir_a)
    assert res_a["probable_cause"] == "timeout_with_bt_link_issue"
    assert res_a["pre_disconnect_read_rtt"]["count"] == 10
    assert "timeout_with_bt_link_issue" in format_report(res_a)

    # (b) usb_power_or_reset
    dir_b = tmp_path / "case_b"
    dir_b.mkdir()
    (dir_b / "browser-snapshot-001.json").write_text(
        json.dumps(_make_incident_snapshot()), encoding="utf-8"
    )
    _write_jsonl(
        dir_b / "usb-events.jsonl",
        [
            {"wall_ts_ms": t0 - 500, "event": "detached", "port": "/dev/cu.usbmodem1102", "ports": []},
            {"wall_ts_ms": t0 + 1200, "event": "attached", "port": "/dev/cu.usbmodem1102", "ports": ["/dev/cu.usbmodem1102"]},
        ],
    )
    res_b = analyze_session(dir_b)
    assert res_b["probable_cause"] == "usb_power_or_reset"

    # (c) os_link_disconnect_first
    dir_c = tmp_path / "case_c"
    dir_c.mkdir()
    (dir_c / "browser-snapshot-001.json").write_text(
        json.dumps(_make_incident_snapshot(include_gatt_disconnected_before=True)),
        encoding="utf-8",
    )
    res_c = analyze_session(dir_c)
    assert res_c["probable_cause"] == "os_link_disconnect_first"

    # (d) client_or_corebluetooth_stall
    dir_d = tmp_path / "case_d"
    dir_d.mkdir()
    (dir_d / "browser-snapshot-001.json").write_text(
        json.dumps(_make_incident_snapshot()), encoding="utf-8"
    )
    _write_jsonl(
        dir_d / "usb-events.jsonl",
        [{"wall_ts_ms": t0 - 30000, "event": "initial", "port": "/dev/cu.usbmodem1102", "ports": ["/dev/cu.usbmodem1102"]}],
    )
    _write_jsonl(
        dir_d / "macos-bluetooth.jsonl",
        [
            {
                "wall_ts_ms": t0 - 100,
                "category": "Server.XPC",
                "type": "Default",
                "process": "bluetoothd",
                "message": "Received XPC message CBMsgIdRetrievePairedPeersWithOptions",
            }
        ],
    )
    res_d = analyze_session(dir_d)
    assert res_d["probable_cause"] == "client_or_corebluetooth_stall"

    # (e) tab_background_throttling
    dir_e = tmp_path / "case_e"
    dir_e.mkdir()
    (dir_e / "browser-snapshot-001.json").write_text(
        json.dumps(_make_incident_snapshot(include_hidden_visibility=True)),
        encoding="utf-8",
    )
    res_e = analyze_session(dir_e)
    assert res_e["probable_cause"] == "tab_background_throttling"


def test_is_disconnect_trigger_distinguishes_smoke_and_manual() -> None:
    assert is_disconnect_trigger({"trigger": "smoke", "triggers": ["smoke"]}) is False
    assert is_disconnect_trigger({"trigger": "manual"}) is False
    assert is_disconnect_trigger({"trigger": "disconnectError", "triggers": ["disconnectError"]}) is True
    assert is_disconnect_trigger({"triggers": ["smoke", "gattDisconnected"]}) is True
    assert is_disconnect_trigger({}) is True


@pytest.mark.asyncio
async def test_observer_status_analysis_and_auto_stop_after_disconnects(tmp_path: Path) -> None:
    session_dir = tmp_path / "observe-auto-stop"
    stop_event = asyncio.Event()
    server = SnapshotCollectorServer(
        session_dir,
        host="127.0.0.1",
        port=0,
        stop_after_disconnects=1,
        stop_event=stop_event,
    )
    await server.start()
    try:
        base_url = f"http://127.0.0.1:{server.bound_port}"

        # GET /analysis returns 404 before any snapshot
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            await asyncio.to_thread(_http_request, f"{base_url}/analysis", method="GET")
        assert exc_info.value.code == 404

        # Smoke snapshot must NOT trigger stop_event
        smoke_status, _, smoke_raw = await asyncio.to_thread(
            _http_request,
            f"{base_url}/browser-snapshot",
            method="POST",
            body={"wallTs": 1796657500000, "trigger": "smoke", "triggers": ["smoke"], "entries": []},
        )
        assert smoke_status == 200
        smoke_json = json.loads(smoke_raw.decode("utf-8"))
        assert smoke_json["is_disconnect"] is False
        assert stop_event.is_set() is False

        # Disconnect snapshot triggers stop_event ONLY AFTER 200 response is sent
        disc_status, _, disc_raw = await asyncio.to_thread(
            _http_request,
            f"{base_url}/browser-snapshot",
            method="POST",
            body=_make_incident_snapshot(include_gatt_disconnected_before=True),
        )
        assert disc_status == 200
        disc_json = json.loads(disc_raw.decode("utf-8"))
        assert disc_json["is_disconnect"] is True
        assert disc_json["analysis"]["probable_cause"] == "os_link_disconnect_first"

        await asyncio.wait_for(stop_event.wait(), timeout=1.0)

        st_code, _, st_raw = await asyncio.to_thread(_http_request, f"{base_url}/status", method="GET")
        assert st_code == 200
        st_json = json.loads(st_raw.decode("utf-8"))
        assert st_json["snapshots_received"] == 2
        assert st_json["disconnect_snapshots_received"] == 1
        assert st_json["latest_analysis_summary"]["probable_cause"] == "os_link_disconnect_first"

        an_code, _, an_raw = await asyncio.to_thread(_http_request, f"{base_url}/analysis", method="GET")
        assert an_code == 200
        an_json = json.loads(an_raw.decode("utf-8"))
        assert an_json["probable_cause"] == "os_link_disconnect_first"
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_run_offline_verification_passes() -> None:
    result = await run_offline_verification()
    assert result["mode"] == "offline"
    assert result["ok"] is True
    assert len(result["checks"]) == 5
    assert all(check["passed"] for check in result["checks"])
