"""Unit tests for FaultInjector and preset scenario files."""

from __future__ import annotations

import asyncio
import time

from bumble import att
import pytest

from mbit_blesim import FaultInjector, FaultProfile, protocol
from mbit_blesim.fault_injector import (
    DEFAULT_SCENARIOS_DIR,
    list_scenarios,
    resolve_scenario_path,
)


def test_deterministic_prng_bitflips_and_drops():
    cfg = {
        "name": "fuzz",
        "seed": 12345,
        "read": {
            "STATE": {
                "bitflip_rate": 0.35,
            }
        },
        "notify": {
            "ACTION_EVENT": {
                "drop_rate": 0.5,
            }
        },
    }

    async def _run():
        inj1 = FaultInjector()
        inj1.load_dict(cfg)
        inj2 = FaultInjector()
        inj2.load_dict(cfg)

        reads1 = [await inj1.before_read("STATE", b"\x00\x01\x02\x03\x04\x05\x06") for _ in range(5)]
        reads2 = [await inj2.before_read("STATE", b"\x00\x01\x02\x03\x04\x05\x06") for _ in range(5)]
        assert reads1 == reads2
        assert any(r != b"\x00\x01\x02\x03\x04\x05\x06" for r in reads1)

        notifies1 = [await inj1.transform_notify("ACTION_EVENT", b"A" * 20) for _ in range(10)]
        notifies2 = [await inj2.transform_notify("ACTION_EVENT", b"A" * 20) for _ in range(10)]
        assert notifies1 == notifies2
        assert any(n == [] for n in notifies1)
        assert any(len(n) == 1 for n in notifies1)

    asyncio.run(_run())


async def test_read_spike_att_error_truncate_oversize_and_blackhole_reset():
    inj = FaultInjector()
    inj.load_dict(
        {
            "name": "read-chaos",
            "read": {
                "STATE": {
                    "base_delay_ms": 5.0,
                    "every_n": 2,
                    "spike_delay_ms": 35.0,
                    "truncate_len": 4,
                },
                "MOTION": {
                    "att_error_code": att.ATT_UNLIKELY_ERROR_ERROR,
                    "att_error_every_n": 2,
                    "oversize_len": 24,
                },
            },
        }
    )

    r1 = await inj.before_read("STATE", b"\x01\x02\x03\x04\x05\x06\x07")
    assert r1 == b"\x01\x02\x03\x04"

    t0 = time.monotonic()
    r2 = await inj.before_read("STATE", b"\x01\x02\x03\x04\x05\x06\x07")
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    assert r2 == b"\x01\x02\x03\x04"
    assert elapsed_ms >= 30.0

    m1 = await inj.before_read("MOTION", b"\x00" * 18)
    assert len(m1) == 24
    with pytest.raises(att.ATT_Error) as exc_info:
        await inj.before_read("MOTION", b"\x00" * 18)
    assert exc_info.value.error_code == att.ATT_UNLIKELY_ERROR_ERROR

    # Blackhole should unblock immediately on reset()
    inj.load_dict({"name": "bh", "read": {"STATE": {"blackhole": True, "blackhole_delay_ms": 5000.0}}})
    bh_task = asyncio.create_task(inj.before_read("STATE", b"\x00" * 7))
    await asyncio.sleep(0.02)
    inj.reset()
    t1 = time.monotonic()
    res = await asyncio.wait_for(bh_task, timeout=1.0)
    assert len(res) == 7
    assert (time.monotonic() - t1) < 0.5


async def test_write_drop_and_notify_reorder_and_format_override():
    inj = FaultInjector()
    inj.load_dict(
        {
            "name": "write-notify",
            "write": {"drop_subcommands": ["CMD_DISPLAY.PIXELS_1"]},
            "notify": {
                "ACTION_EVENT": {
                    "data_format_override": 0x99,
                    "reorder_pair": True,
                }
            },
        }
    )

    ok0, _ = await inj.before_write(b"\x42", {"group": "CMD_DISPLAY", "subcommand": "PIXELS_0"})
    ok1, _ = await inj.before_write(b"\x43", {"group": "CMD_DISPLAY", "subcommand": "PIXELS_1"})
    assert ok0 is True
    assert ok1 is False

    pkt1 = protocol.pack_button_event(protocol.ButtonComponentId.A, protocol.ButtonEventId.DOWN, 1)
    pkt2 = protocol.pack_button_event(protocol.ButtonComponentId.A, protocol.ButtonEventId.UP, 2)
    assert await inj.transform_notify("ACTION_EVENT", pkt1) == []
    out = await inj.transform_notify("ACTION_EVENT", pkt2)
    assert len(out) == 2
    assert out[0][3] == protocol.ButtonEventId.UP
    assert out[1][3] == protocol.ButtonEventId.DOWN
    assert out[0][19] == 0x99
    assert out[1][19] == 0x99


def test_preset_scenarios_load_cleanly():
    items = list_scenarios()
    ids = {item["id"] for item in items}
    expected = {
        "normal",
        "s1_gatt_contention",
        "s2_read_spike_and_error",
        "s3_short_notify",
        "s4_data_text_format_byte",
        "s5_pixels_partial_drop",
        "s6_timeout_blackhole",
        "s6b_connect_drop",
    }
    assert expected.issubset(ids)

    inj = FaultInjector()
    for item in items:
        path = resolve_scenario_path(item["id"], DEFAULT_SCENARIOS_DIR)
        profile = inj.load_file(path)
        assert isinstance(profile, FaultProfile)
        assert profile.name
