"""End-to-end Chaos Engine & Control API tests using Bumble LocalLink."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time
import urllib.request

from bumble import att
from bumble.controller import Controller
from bumble.core import AdvertisingData, UUID
from bumble.device import Device, Peer
from bumble.host import Host
from bumble.link import LocalLink
import pytest

from mbit_blesim import ControlApiServer, FaultInjector, VirtualMicrobitServer, protocol


def _cmd(group: int, sub: int, payload: bytes = b"") -> bytes:
    return bytes([((group & 0x07) << 5) | (sub & 0x1F)]) + payload


async def _http_json(
    port: int,
    method: str,
    path: str,
    body: dict | None = None,
) -> tuple[int, dict]:
    def _do():
        url = f"http://127.0.0.1:{port}{path}"
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    return await asyncio.to_thread(_do)


async def _setup_chaos_pair(tmp_path: Path):
    link = LocalLink()
    periph_ctrl = Controller("periph", link=link)
    central_ctrl = Controller("central", link=link)

    jsonl_path = tmp_path / "events.jsonl"
    server = VirtualMicrobitServer(
        name="BBC micro:bit [dbg]",
        address="F0:F1:F2:F3:F4:55",
        hardware=protocol.HardwareVersion.MICROBIT_V2,
        jsonl_path=jsonl_path,
        fault_injector=FaultInjector(),
    )
    server.attach_host(Host(periph_ctrl, periph_ctrl))
    central = Device(name="ScratchVM", address="F0:F1:F2:F3:F4:66", host=Host(central_ctrl, central_ctrl))

    api = ControlApiServer(server, host="127.0.0.1", port=0)
    await server.start()
    await api.start()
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
    return server, api, connection, peer, by_uuid, jsonl_path


async def test_chaos_scenarios_and_control_api_e2e(tmp_path: Path):
    server, api, connection, peer, by_uuid, jsonl_path = await _setup_chaos_pair(tmp_path)
    port = api.bound_port
    cmd_ch = by_uuid[protocol.COMMAND_CH_UUID]
    state_ch = by_uuid[protocol.STATE_CH_UUID]
    motion_ch = by_uuid[protocol.MOTION_CH_UUID]

    try:
        # Control API read/update sanity
        st_code, status = await _http_json(port, "GET", "/status")
        assert st_code == 200
        assert status["connected"] is True
        assert status["scenario"] == "normal"

        sc_code, sc_list = await _http_json(port, "GET", "/scenarios")
        assert sc_code == 200
        assert any(s["id"] == "s3_short_notify" for s in sc_list["scenarios"])

        assert (await _http_json(port, "POST", "/sensors", {"light_level": 210, "temperature_c": 29}))[0] == 200
        state_pkt = await peer.read_value(state_ch)
        assert protocol.unpack_state(state_pkt)["light_level"] == 210
        assert protocol.unpack_state(state_pkt)["temperature_c"] == 29

        # S2 (scaled timing for fast test): Read spike + ATT_Error on MOTION_CH
        code, _ = await _http_json(
            port,
            "POST",
            "/faults",
            {
                "name": "s2_fast",
                "read": {
                    "STATE": {"every_n": 2, "spike_delay_ms": 60.0},
                    "MOTION": {"att_error_code": att.ATT_UNLIKELY_ERROR_ERROR, "att_error_every_n": 2},
                },
            },
        )
        assert code == 200

        await peer.read_value(state_ch)  # count=1 (no spike)
        t0 = time.monotonic()
        await peer.read_value(state_ch)  # count=2 (spike)
        assert (time.monotonic() - t0) * 1000.0 >= 45.0

        await peer.read_value(motion_ch)  # count=1 (ok)
        with pytest.raises(att.ATT_Error) as exc_info:
            await peer.read_value(motion_ch)  # count=2 (ATT_Error 0x0E)
        assert exc_info.value.error_code == att.ATT_UNLIKELY_ERROR_ERROR

        # S3: Short Notify (19 bytes) via preset scenario + Control API button trigger
        assert (await _http_json(port, "POST", "/scenario", {"name": "s3_short_notify"}))[0] == 200
        action_q: asyncio.Queue[bytes] = asyncio.Queue()
        msg_q: asyncio.Queue[bytes] = asyncio.Queue()
        await peer.subscribe(by_uuid[protocol.ACTION_EVENT_CH_UUID], action_q.put_nowait)
        await peer.subscribe(by_uuid[protocol.MESSAGE_CH_UUID], msg_q.put_nowait)

        assert (await _http_json(port, "POST", "/button", {"name": "A", "event": "CLICK"}))[0] == 200
        short_evt = await asyncio.wait_for(action_q.get(), timeout=2.0)
        assert len(short_evt) == 19

        # S4: 11-char DATA_TEXT sent via Control API (/data) has [19]=0x14
        assert (await _http_json(port, "POST", "/data", {"label": "txt", "value": "12345678901"}))[0] == 200
        txt_pkt = await asyncio.wait_for(msg_q.get(), timeout=2.0)
        assert len(txt_pkt) == 20
        assert txt_pkt[8:19] == b"12345678901"
        assert txt_pkt[19] == protocol.DataFormat.DATA_TEXT

        # Raw notify check
        assert (await _http_json(port, "POST", "/notify/raw", {"channel": "ACTION_EVENT", "hex": "aabbcc"}))[0] == 200
        raw_evt = await asyncio.wait_for(action_q.get(), timeout=2.0)
        assert raw_evt == b"\xaa\xbb\xcc"

        # S5: PIXELS_1 partial write drop
        assert (await _http_json(port, "POST", "/scenario", {"name": "s5_pixels_partial_drop"}))[0] == 200
        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.PIXELS_0, bytes([200] * 15)),
            with_response=False,
        )
        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_DISPLAY, protocol.DisplaySubCommand.PIXELS_1, bytes([200] * 10)),
            with_response=False,
        )
        await asyncio.sleep(0.05)
        assert server.model.display.shadow_pixels[0] == [200] * 5
        assert server.model.display.pixels == [[0] * 5 for _ in range(5)]

        # Reset faults & verify events/state endpoints
        assert (await _http_json(port, "POST", "/faults/reset", {}))[0] == 200
        ev_code, ev_body = await _http_json(port, "GET", "/events?limit=20")
        assert ev_code == 200
        assert len(ev_body["events"]) > 0
        snap_code, snap = await _http_json(port, "GET", "/state")
        assert snap_code == 200
        assert snap["hardware"] == "MICROBIT_V2"

        # S6b / disconnect injection: disconnect on next write
        disconnected = asyncio.get_running_loop().create_future()
        connection.on("disconnection", lambda reason: disconnected.done() or disconnected.set_result(reason))
        assert (
            await _http_json(
                port,
                "POST",
                "/faults",
                {"name": "disc-on-write", "link": {"disconnect_after_writes": 1, "disconnect_reason": 0x13}},
            )
        )[0] == 200
        await peer.write_value(
            cmd_ch,
            _cmd(protocol.CommandGroup.CMD_AUDIO, protocol.AudioSubCommand.STOP_TONE),
            with_response=False,
        )
        reason = await asyncio.wait_for(disconnected, timeout=3.0)
        assert reason is not None
    finally:
        await api.stop()
        await server.stop()

    assert jsonl_path.exists()
    lines = jsonl_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) >= 5
    parsed_events = [json.loads(line)["event"] for line in lines]
    assert "connect" in parsed_events
    assert "write_dropped" in parsed_events
