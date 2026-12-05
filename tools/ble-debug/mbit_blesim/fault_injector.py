"""Deterministic fault/chaos injection engine for Microbit More v2."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import random
import time
from typing import Any

from bumble import att

DEFAULT_SCENARIOS_DIR = Path(__file__).resolve().parent.parent / "scenarios"


@dataclass
class ReadFaultRule:
    base_delay_ms: float = 0.0
    jitter_ms: float = 0.0
    every_n: int | None = None
    spike_delay_ms: float = 0.0
    att_error_code: int | None = None
    att_error_every_n: int | None = None
    blackhole: bool = False
    blackhole_delay_ms: float = 6000.0
    truncate_len: int | None = None
    oversize_len: int | None = None
    bitflip_rate: float = 0.0


@dataclass
class WriteFaultRule:
    base_delay_ms: float = 0.0
    jitter_ms: float = 0.0
    drop_rate: float = 0.0
    drop_subcommands: list[str] = field(default_factory=list)
    att_error_code: int | None = None


@dataclass
class NotifyFaultRule:
    delay_ms: float = 0.0
    jitter_ms: float = 0.0
    drop_rate: float = 0.0
    truncate_len: int | None = None
    oversize_len: int | None = None
    data_format_override: int | None = None
    bitflip_rate: float = 0.0
    reorder_pair: bool = False


@dataclass
class LinkFaultRule:
    conn_interval_min_ms: float | None = None
    conn_interval_max_ms: float | None = None
    max_latency: int = 0
    supervision_timeout_ms: float = 4000.0
    use_l2cap: bool = True
    disconnect_after_reads: int | None = None
    disconnect_after_writes: int | None = None
    disconnect_reason: int = 0x13


@dataclass
class FaultProfile:
    name: str = "normal"
    description: str = ""
    seed: int = 42
    read: dict[str, ReadFaultRule] = field(default_factory=dict)
    write: WriteFaultRule = field(default_factory=WriteFaultRule)
    notify: dict[str, NotifyFaultRule] = field(default_factory=dict)
    link: LinkFaultRule = field(default_factory=LinkFaultRule)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FaultProfile:
        read_raw = data.get("read") or {}
        read_rules = {
            ch: ReadFaultRule(**cfg)
            for ch, cfg in read_raw.items()
        }
        write_raw = data.get("write") or {}
        write_rule = WriteFaultRule(**write_raw)
        notify_raw = data.get("notify") or {}
        notify_rules = {
            ch: NotifyFaultRule(**cfg)
            for ch, cfg in notify_raw.items()
        }
        link_raw = data.get("link") or {}
        link_rule = LinkFaultRule(**link_raw)
        return cls(
            name=str(data.get("name", "custom")),
            description=str(data.get("description", "")),
            seed=int(data.get("seed", 42)),
            read=read_rules,
            write=write_rule,
            notify=notify_rules,
            link=link_rule,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "seed": self.seed,
            "read": {ch: asdict(rule) for ch, rule in self.read.items()},
            "write": asdict(self.write),
            "notify": {ch: asdict(rule) for ch, rule in self.notify.items()},
            "link": asdict(self.link),
        }


def resolve_scenario_path(
    spec: str,
    scenarios_dir: Path | None = None,
) -> Path:
    """Resolve a scenario name (e.g. 's1_gatt_contention') or file path to a JSON Path."""
    candidate = Path(spec)
    if candidate.is_file():
        return candidate
    base = scenarios_dir or DEFAULT_SCENARIOS_DIR
    with_ext = base / (spec if spec.endswith(".json") else f"{spec}.json")
    if with_ext.is_file():
        return with_ext
    raise FileNotFoundError(f"Scenario not found: {spec!r} (checked {candidate} and {with_ext})")


def list_scenarios(scenarios_dir: Path | None = None) -> list[dict[str, str]]:
    """List available preset scenario JSON files sorted by name."""
    base = scenarios_dir or DEFAULT_SCENARIOS_DIR
    if not base.is_dir():
        return []
    items: list[dict[str, str]] = []
    for path in sorted(base.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            items.append(
                {
                    "id": path.stem,
                    "name": str(raw.get("name", path.stem)),
                    "description": str(raw.get("description", "")),
                    "path": str(path),
                }
            )
        except Exception as exc:
            items.append(
                {
                    "id": path.stem,
                    "name": path.stem,
                    "description": f"Invalid JSON: {exc}",
                    "path": str(path),
                }
            )
    return items


class FaultInjector:
    """Applies deterministic latency, drops, corruption, ATT errors, and link faults."""

    def __init__(
        self,
        profile: FaultProfile | None = None,
        *,
        seed_override: int | None = None,
        max_events: int = 2000,
    ) -> None:
        self._seed_override = seed_override
        self.profile = profile or FaultProfile()
        if seed_override is not None:
            self.profile.seed = seed_override
        self._rng = random.Random(self.profile.seed)
        self._events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._read_counts: dict[str, int] = {}
        self._write_count = 0
        self._notify_counts: dict[str, int] = {}
        self._pending_notify: dict[str, bytes] = {}
        self._disconnect_fired = False
        self._stats: dict[str, int] = {
            "read_delayed": 0,
            "read_att_errors": 0,
            "read_corrupted": 0,
            "read_blackholed": 0,
            "write_delayed": 0,
            "write_dropped": 0,
            "write_att_errors": 0,
            "notify_delayed": 0,
            "notify_dropped": 0,
            "notify_corrupted": 0,
            "notify_reordered": 0,
            "disconnects_injected": 0,
        }
        self._reset_event = asyncio.Event()

    def load_dict(self, data: dict[str, Any]) -> FaultProfile:
        profile = FaultProfile.from_dict(data)
        if self._seed_override is not None:
            profile.seed = self._seed_override
        self._reset_event.set()
        self.profile = profile
        self._rng = random.Random(profile.seed)
        self.reset_connection_counters()
        self._reset_event = asyncio.Event()
        self._record_event("profile_loaded", name=profile.name, seed=profile.seed)
        return profile

    def load_file(self, path: Path) -> FaultProfile:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return self.load_dict(raw)

    def reset(self) -> FaultProfile:
        return self.load_dict({"name": "normal", "seed": self.profile.seed})

    def reset_connection_counters(self) -> None:
        self._read_counts.clear()
        self._write_count = 0
        self._notify_counts.clear()
        self._pending_notify.clear()
        self._disconnect_fired = False

    def to_dict(self) -> dict[str, Any]:
        return self.profile.to_dict()

    def stats(self) -> dict[str, int]:
        return dict(self._stats)

    def recent_events(self, limit: int = 100) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        return list(self._events)[-limit:]

    def record_external_event(self, kind: str, **details: Any) -> dict[str, Any]:
        return self._record_event(kind, **details)

    def _record_event(self, kind: str, **details: Any) -> dict[str, Any]:
        entry = {
            "ts": round(time.time(), 6),
            "kind": kind,
            **details,
        }
        self._events.append(entry)
        return entry

    def _sample_delay_ms(self, base_ms: float, jitter_ms: float) -> float:
        delay = float(base_ms)
        if jitter_ms > 0:
            delay += self._rng.uniform(-float(jitter_ms), float(jitter_ms))
        return max(0.0, delay)

    def _corrupt_bytes(
        self,
        payload: bytes,
        *,
        truncate_len: int | None = None,
        oversize_len: int | None = None,
        bitflip_rate: float = 0.0,
        data_format_override: int | None = None,
    ) -> tuple[bytes, list[str]]:
        buf = bytearray(payload)
        mutations: list[str] = []

        if truncate_len is not None and truncate_len >= 0:
            buf = buf[:truncate_len]
            mutations.append(f"truncate={truncate_len}")
        elif oversize_len is not None and oversize_len > len(buf):
            pad_len = oversize_len - len(buf)
            buf.extend(bytes([0xAA]) * pad_len)
            mutations.append(f"oversize={oversize_len}")

        if data_format_override is not None and len(buf) > 19:
            buf[19] = data_format_override & 0xFF
            mutations.append(f"format=0x{buf[19]:02x}")

        if bitflip_rate > 0.0 and len(buf) > 0:
            flipped = 0
            for idx in range(len(buf)):
                if self._rng.random() < bitflip_rate:
                    bit = self._rng.randint(0, 7)
                    buf[idx] ^= 1 << bit
                    flipped += 1
            if flipped:
                mutations.append(f"bitflips={flipped}")

        return bytes(buf), mutations

    def _get_read_rule(self, channel: str) -> ReadFaultRule | None:
        return self.profile.read.get(channel) or self.profile.read.get("*")

    def _get_notify_rule(self, channel: str) -> NotifyFaultRule | None:
        return self.profile.notify.get(channel) or self.profile.notify.get("*")

    async def _sleep_interruptible(
        self,
        delay_ms: float,
        cancel_event: asyncio.Event | None,
    ) -> None:
        if delay_ms <= 0:
            return
        timeout_s = delay_ms / 1000.0
        waiters = [asyncio.create_task(self._reset_event.wait())]
        if cancel_event is not None:
            waiters.append(asyncio.create_task(cancel_event.wait()))
        try:
            await asyncio.wait(waiters, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waiters:
                if not task.done():
                    task.cancel()

    async def before_read(
        self,
        channel: str,
        payload: bytes,
        cancel_event: asyncio.Event | None = None,
    ) -> bytes:
        count = self._read_counts.get(channel, 0) + 1
        self._read_counts[channel] = count
        rule = self._get_read_rule(channel)
        if rule is None:
            return payload

        if rule.blackhole:
            self._stats["read_blackholed"] += 1
            self._record_event("fault_read_blackhole", channel=channel, count=count)
            await self._sleep_interruptible(rule.blackhole_delay_ms, cancel_event)
            return payload

        delay_ms = self._sample_delay_ms(rule.base_delay_ms, rule.jitter_ms)
        if rule.every_n and rule.every_n > 0 and (count % rule.every_n == 0):
            delay_ms += max(0.0, float(rule.spike_delay_ms))

        if delay_ms > 0:
            self._stats["read_delayed"] += 1
            self._record_event(
                "fault_read_delay",
                channel=channel,
                count=count,
                delay_ms=round(delay_ms, 2),
            )
            await self._sleep_interruptible(delay_ms, cancel_event)

        if rule.att_error_code is not None:
            should_error = (
                rule.att_error_every_n is None
                or (rule.att_error_every_n > 0 and count % rule.att_error_every_n == 0)
            )
            if should_error:
                self._stats["read_att_errors"] += 1
                self._record_event(
                    "fault_read_att_error",
                    channel=channel,
                    count=count,
                    error_code=rule.att_error_code,
                )
                raise att.ATT_Error(error_code=rule.att_error_code)

        mutated, mutations = self._corrupt_bytes(
            payload,
            truncate_len=rule.truncate_len,
            oversize_len=rule.oversize_len,
            bitflip_rate=rule.bitflip_rate,
        )
        if mutations:
            self._stats["read_corrupted"] += 1
            self._record_event(
                "fault_read_corrupt",
                channel=channel,
                count=count,
                mutations=mutations,
                orig_len=len(payload),
                new_len=len(mutated),
            )
        return mutated

    async def before_write(
        self,
        payload: bytes,
        parsed: dict[str, Any],
    ) -> tuple[bool, bytes]:
        self._write_count += 1
        rule = self.profile.write
        cmd_key = f"{parsed.get('group')}.{parsed.get('subcommand')}"

        delay_ms = self._sample_delay_ms(rule.base_delay_ms, rule.jitter_ms)
        if delay_ms > 0:
            self._stats["write_delayed"] += 1
            self._record_event(
                "fault_write_delay",
                command=cmd_key,
                count=self._write_count,
                delay_ms=round(delay_ms, 2),
            )
            await asyncio.sleep(delay_ms / 1000.0)

        if rule.att_error_code is not None:
            self._stats["write_att_errors"] += 1
            self._record_event(
                "fault_write_att_error",
                command=cmd_key,
                count=self._write_count,
                error_code=rule.att_error_code,
            )
            raise att.ATT_Error(error_code=rule.att_error_code)

        if cmd_key in rule.drop_subcommands or (
            rule.drop_rate > 0.0 and self._rng.random() < rule.drop_rate
        ):
            self._stats["write_dropped"] += 1
            self._record_event(
                "fault_write_drop",
                command=cmd_key,
                count=self._write_count,
            )
            return False, payload

        return True, payload

    async def transform_notify(self, channel: str, payload: bytes) -> list[bytes]:
        count = self._notify_counts.get(channel, 0) + 1
        self._notify_counts[channel] = count
        rule = self._get_notify_rule(channel)
        if rule is None:
            return [payload]

        delay_ms = self._sample_delay_ms(rule.delay_ms, rule.jitter_ms)
        if delay_ms > 0:
            self._stats["notify_delayed"] += 1
            self._record_event(
                "fault_notify_delay",
                channel=channel,
                count=count,
                delay_ms=round(delay_ms, 2),
            )
            await asyncio.sleep(delay_ms / 1000.0)

        if rule.drop_rate > 0.0 and self._rng.random() < rule.drop_rate:
            self._stats["notify_dropped"] += 1
            self._record_event("fault_notify_drop", channel=channel, count=count)
            return []

        mutated, mutations = self._corrupt_bytes(
            payload,
            truncate_len=rule.truncate_len,
            oversize_len=rule.oversize_len,
            bitflip_rate=rule.bitflip_rate,
            data_format_override=rule.data_format_override,
        )
        if mutations:
            self._stats["notify_corrupted"] += 1
            self._record_event(
                "fault_notify_corrupt",
                channel=channel,
                count=count,
                mutations=mutations,
                orig_len=len(payload),
                new_len=len(mutated),
            )

        if rule.reorder_pair:
            if channel not in self._pending_notify:
                self._pending_notify[channel] = mutated
                return []
            first = self._pending_notify.pop(channel)
            self._stats["notify_reordered"] += 1
            self._record_event("fault_notify_reorder", channel=channel, count=count)
            return [mutated, first]

        return [mutated]

    def check_disconnect(self, total_reads: int, total_writes: int) -> int | None:
        if self._disconnect_fired:
            return None
        link = self.profile.link
        hit_read = (
            link.disconnect_after_reads is not None
            and total_reads >= link.disconnect_after_reads
        )
        hit_write = (
            link.disconnect_after_writes is not None
            and total_writes >= link.disconnect_after_writes
        )
        if hit_read or hit_write:
            self._disconnect_fired = True
            self._stats["disconnects_injected"] += 1
            self._record_event(
                "fault_disconnect",
                total_reads=total_reads,
                total_writes=total_writes,
                reason=link.disconnect_reason,
            )
            return link.disconnect_reason
        return None
