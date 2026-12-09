"""Offline correlation and diagnosis analyzer for Microbit More v2 BLE sessions."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

BT_DIAGNOSTIC_KEYWORDS = (
    "disconnect",
    "timeout",
    "supervision",
    "reason",
    "error",
    "fail",
    "0x08",
    "0x13",
    "0x16",
    "chrome",
    "gatt",
    "att",
    "peripheral",
    "micro:bit",
    "0b50",
)

BT_LINK_FAILURE_KEYWORDS = (
    "supervision",
    "timeout",
    "disconnect",
    "link loss",
    "connection lost",
    "error",
    "fail",
)

_BT_HCI_REASON_RE = re.compile(r"\b0x(?:08|13|16)\b")

_BT_BENIGN_SUBSTRINGS = (
    "error (null)",
    "error: (null)",
    "with error (null)",
    "with error 0",
    "locally-initiated",
    "ledisconnectionreason: unused",
    "disconnecting gatt for unused",
    "reason 722",
    "reason:722",
    "status 722",
    "cbmsgidcancelperipheralconnection",
    "app disconnecting",
    "app disconnected",
    "disconnectiontimer",
    "disconnection history",
    "powerlogger device",
    "disconnecting device ",
    "disconnecting connected device",
    "handledisconnectioncompletecallback",
    "found link-ready device calling disconnection notification",
    "macledevicedisconnected",
    "ledevicedisconnected",
)

_BT_BENIGN_PATTERNS = (
    re.compile(r"gattgateway .* is disconnected"),
    re.compile(r"gattserver device .* disconnected"),
    re.compile(r"gatt device .* disconnected"),
    re.compile(r"device disconnected - .* result: 0"),
    re.compile(r"le topology - .* state: disconnected"),
)


def _is_bt_link_anomaly(haystack: str) -> bool:
    """Return True if a bluetoothd log line indicates a genuine BLE link/stack anomaly."""
    if (
        "supervision" in haystack
        or "link loss" in haystack
        or "connection lost" in haystack
        or _BT_HCI_REASON_RE.search(haystack)
    ):
        return True
    if any(sub in haystack for sub in _BT_BENIGN_SUBSTRINGS):
        return False
    if any(pat.search(haystack) for pat in _BT_BENIGN_PATTERNS):
        return False
    return any(kw in haystack for kw in BT_LINK_FAILURE_KEYWORDS)


def _latest_session_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Slice entries from the latest `connect` op so stale prior disconnects do not skew T0."""
    last_connect_idx: int | None = None
    for idx, entry in enumerate(entries):
        if entry.get("op") == "connect":
            last_connect_idx = idx
    if last_connect_idx is not None:
        return entries[last_connect_idx:]
    return entries


def _format_iso(wall_ts_ms: int | float | None) -> str:
    if wall_ts_ms is None:
        return "-"
    dt = datetime.fromtimestamp(float(wall_ts_ms) / 1000.0, tz=timezone.utc).astimezone()
    return dt.strftime("%H:%M:%S.%f")[:-3]


def _load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def _load_jsonl(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.exists():
        return []
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            text = line.strip()
            if not text:
                continue
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                records.append(obj)
    return records


def _resolve_session_inputs(
    target: Path,
    bt_log: Path | None = None,
    usb_log: Path | None = None,
    bumble_jsonl: Path | None = None,
) -> tuple[Path | None, Path | None, Path | None, Path | None]:
    snapshot_path: Path | None = None
    session_dir: Path | None = None

    if target.is_dir():
        session_dir = target
        snapshots = sorted(session_dir.glob("browser-snapshot-*.json"))
        if snapshots:
            snapshot_path = snapshots[-1]
    elif target.is_file():
        snapshot_path = target
        session_dir = target.parent
    else:
        raise FileNotFoundError(f"Target path not found: {target}")

    if bt_log is None and session_dir is not None:
        candidate = session_dir / "macos-bluetooth.jsonl"
        if candidate.exists():
            bt_log = candidate

    if usb_log is None and session_dir is not None:
        candidate = session_dir / "usb-events.jsonl"
        if candidate.exists():
            usb_log = candidate

    if bumble_jsonl is None and session_dir is not None:
        candidates = sorted(session_dir.glob("session-*.jsonl"))
        if candidates:
            bumble_jsonl = candidates[-1]

    return snapshot_path, bt_log, usb_log, bumble_jsonl


def _entry_wall_ts_ms(entry: dict[str, Any]) -> int | None:
    val = entry.get("wallTs")
    if isinstance(val, (int, float)):
        return int(val)
    return None


def _determine_anchor_ts(
    snapshot: dict[str, Any] | None,
    entries: list[dict[str, Any]],
) -> tuple[int | None, str]:
    candidates: list[tuple[int, int, str]] = []
    for e in entries:
        ts = _entry_wall_ts_ms(e)
        if ts is None:
            continue
        op = e.get("op")
        if op == "disconnectError":
            candidates.append((ts, 0, "disconnectError"))
        elif op == "gattDisconnected":
            candidates.append((ts, 1, "gattDisconnected"))
        elif e.get("error"):
            candidates.append((ts, 2, "first_error"))
        elif isinstance(e.get("rttMs"), (int, float)) and float(e["rttMs"]) >= 1000.0:
            candidates.append((ts, 3, "rtt_spike"))

    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1]))
        return candidates[0][0], candidates[0][2]

    for e in reversed(entries):
        ts = _entry_wall_ts_ms(e)
        if ts is not None:
            return ts, "last_entry"

    if snapshot and isinstance(snapshot.get("wallTs"), (int, float)):
        return int(snapshot["wallTs"]), "snapshot_wall_ts"

    return None, "none"


def _compute_pre_rtt_trend(
    entries: list[dict[str, Any]],
    anchor_ts: int | None,
) -> dict[str, Any]:
    reads: list[float] = []
    for e in entries:
        if e.get("op") != "read":
            continue
        ts = _entry_wall_ts_ms(e)
        if anchor_ts is not None and ts is not None and ts >= anchor_ts:
            continue
        rtt = e.get("rttMs")
        if isinstance(rtt, (int, float)):
            reads.append(float(rtt))

    recent = reads[-20:]
    if not recent:
        return {
            "count": 0,
            "avg_ms": None,
            "min_ms": None,
            "max_ms": None,
            "trend": "unknown",
        }

    avg_ms = round(sum(recent) / len(recent), 2)
    min_ms = round(min(recent), 2)
    max_ms = round(max(recent), 2)
    trend = "stable"
    if len(recent) >= 6:
        head = recent[:-5]
        tail = recent[-5:]
        head_avg = sum(head) / len(head)
        tail_avg = sum(tail) / len(tail)
        if tail_avg >= max(head_avg * 2.0, head_avg + 50.0):
            trend = "degrading"
    return {
        "count": len(recent),
        "avg_ms": avg_ms,
        "min_ms": min_ms,
        "max_ms": max_ms,
        "trend": trend,
    }


def _extract_bt_highlights(
    bt_records: list[dict[str, Any]],
    start_ms: int,
    end_ms: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    in_window: list[dict[str, Any]] = []
    highlights: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []

    for rec in bt_records:
        ts = rec.get("wall_ts_ms")
        if not isinstance(ts, (int, float)):
            continue
        ts_int = int(ts)
        if ts_int < start_ms or ts_int > end_ms:
            continue
        in_window.append(rec)
        msg_lower = str(rec.get("message") or "").lower()
        cat_lower = str(rec.get("category") or "").lower()
        haystack = f"{cat_lower} {msg_lower}"
        if any(kw in haystack for kw in BT_DIAGNOSTIC_KEYWORDS):
            highlights.append(rec)
        if _is_bt_link_anomaly(haystack):
            anomalies.append(rec)

    return in_window, highlights, anomalies


def _bumble_ts_ms(rec: dict[str, Any]) -> int | None:
    if isinstance(rec.get("wall_ts_ms"), (int, float)):
        return int(rec["wall_ts_ms"])
    ts = rec.get("ts")
    if isinstance(ts, (int, float)):
        return int(float(ts) * 1000.0) if ts < 1e11 else int(ts)
    return None


def _classify_cause(
    *,
    entries: list[dict[str, Any]],
    anchor_ts: int | None,
    usb_records_available: bool,
    usb_transitions: list[dict[str, Any]],
    bt_records_available: bool,
    bt_anomalies: list[dict[str, Any]],
    disconnect_error_ts: int | None,
    gatt_disconnected_ts: int | None,
) -> tuple[str, list[str]]:
    findings: list[str] = []

    if usb_transitions:
        ports = sorted({str(ev.get("port")) for ev in usb_transitions if ev.get("port")})
        findings.append(
            f"USB micro:bit port transition detected near disconnect ({', '.join(ports) or 'unknown'})."
        )
        return "usb_power_or_reset", findings

    if gatt_disconnected_ts is not None and (
        disconnect_error_ts is None or gatt_disconnected_ts < disconnect_error_ts
    ):
        if disconnect_error_ts is not None:
            delta = disconnect_error_ts - gatt_disconnected_ts
            findings.append(
                f"gattserverdisconnected fired {delta}ms before client disconnectError."
            )
        else:
            findings.append("gattserverdisconnected fired without prior client disconnectError.")
        if bt_anomalies:
            findings.append(f"Observed {len(bt_anomalies)} bluetoothd link anomaly event(s) in window.")
        return "os_link_disconnect_first", findings

    if anchor_ts is not None:
        hidden_near = [
            e
            for e in entries
            if e.get("op") == "visibility"
            and isinstance(e.get("meta"), dict)
            and e["meta"].get("state") == "hidden"
            and _entry_wall_ts_ms(e) is not None
            and (anchor_ts - 60_000) <= _entry_wall_ts_ms(e) <= anchor_ts  # type: ignore[operator]
        ]
        if hidden_near:
            findings.append("Page visibility changed to 'hidden' within 60s before disconnect.")
            return "tab_background_throttling", findings

    if disconnect_error_ts is not None:
        if gatt_disconnected_ts is not None:
            findings.append(
                f"Client disconnectError fired {gatt_disconnected_ts - disconnect_error_ts}ms before gattserverdisconnected."
            )
        else:
            findings.append("Client disconnectError fired with no gattserverdisconnected captured.")

        if bt_records_available and bt_anomalies:
            findings.append(
                f"bluetoothd logged {len(bt_anomalies)} timeout/disconnect/error event(s) near T0."
            )
            return "timeout_with_bt_link_issue", findings

        if bt_records_available or usb_records_available:
            if usb_records_available:
                findings.append("USB micro:bit port remained stable (no detach/reset detected).")
            if bt_records_available:
                findings.append("No bluetoothd link timeout/supervision anomaly recorded before client disconnect.")
            return "client_or_corebluetooth_stall", findings

    findings.append("Insufficient OS/USB correlation logs to narrow down lower-layer cause.")
    return "insufficient_data", findings


def analyze_session(
    target: Path | str,
    *,
    bt_log: Path | str | None = None,
    usb_log: Path | str | None = None,
    bumble_jsonl: Path | str | None = None,
    window_s: float = 15.0,
) -> dict[str, Any]:
    """Correlate browser telemetry with macOS bluetoothd, USB watcher, and Bumble logs."""
    target_path = Path(target)
    snapshot_path, resolved_bt, resolved_usb, resolved_bumble = _resolve_session_inputs(
        target_path,
        Path(bt_log) if bt_log else None,
        Path(usb_log) if usb_log else None,
        Path(bumble_jsonl) if bumble_jsonl else None,
    )

    snapshot = _load_json(snapshot_path) if snapshot_path else None
    entries: list[dict[str, Any]] = []
    if snapshot and isinstance(snapshot.get("entries"), list):
        entries = [e for e in snapshot["entries"] if isinstance(e, dict)]

    bt_records = _load_jsonl(resolved_bt)
    usb_records = _load_jsonl(resolved_usb)
    bumble_records = _load_jsonl(resolved_bumble)

    session_entries = _latest_session_entries(entries)
    anchor_ts, anchor_source = _determine_anchor_ts(snapshot, session_entries)
    window_ms = int(max(1.0, window_s) * 1000.0)

    if anchor_ts is None:
        start_ms = 0
        end_ms = 0
    else:
        start_ms = anchor_ts - window_ms
        end_ms = anchor_ts + window_ms

    disconnect_errors = [
        _entry_wall_ts_ms(e)
        for e in session_entries
        if e.get("op") == "disconnectError" and _entry_wall_ts_ms(e) is not None
    ]
    gatt_disconnects = [
        _entry_wall_ts_ms(e)
        for e in session_entries
        if e.get("op") == "gattDisconnected" and _entry_wall_ts_ms(e) is not None
    ]
    disconnect_error_ts = min(disconnect_errors) if disconnect_errors else None
    gatt_disconnected_ts = min(gatt_disconnects) if gatt_disconnects else None

    bt_in_window, bt_highlights, bt_anomalies = (
        _extract_bt_highlights(bt_records, start_ms, end_ms)
        if anchor_ts is not None
        else ([], [], [])
    )

    usb_in_window = [
        rec
        for rec in usb_records
        if anchor_ts is not None
        and isinstance(rec.get("wall_ts_ms"), (int, float))
        and start_ms <= int(rec["wall_ts_ms"]) <= end_ms
    ]
    usb_transitions = [
        rec for rec in usb_in_window if rec.get("event") in ("detached", "attached")
    ]

    bumble_in_window = [
        rec
        for rec in bumble_records
        if anchor_ts is not None
        and _bumble_ts_ms(rec) is not None
        and start_ms <= _bumble_ts_ms(rec) <= end_ms  # type: ignore[operator]
    ]

    pre_rtt = _compute_pre_rtt_trend(session_entries, anchor_ts)
    probable_cause, findings = _classify_cause(
        entries=session_entries,
        anchor_ts=anchor_ts,
        usb_records_available=resolved_usb is not None and resolved_usb.exists(),
        usb_transitions=usb_transitions,
        bt_records_available=resolved_bt is not None and resolved_bt.exists(),
        bt_anomalies=bt_anomalies,
        disconnect_error_ts=disconnect_error_ts,
        gatt_disconnected_ts=gatt_disconnected_ts,
    )

    timeline: list[dict[str, Any]] = []
    if anchor_ts is not None:
        for e in session_entries:
            ts = _entry_wall_ts_ms(e)
            if ts is None or ts < start_ms or ts > end_ms:
                continue
            detail_parts = [str(e.get("op"))]
            if e.get("ch"):
                detail_parts.append(str(e["ch"]))
            if isinstance(e.get("rttMs"), (int, float)):
                detail_parts.append(f"rtt={e['rttMs']}ms")
            if e.get("error"):
                detail_parts.append(f"err={e['error']}")
            if e.get("meta") and e.get("op") in ("visibility", "gattDisconnected", "disconnectError"):
                detail_parts.append(f"meta={json.dumps(e['meta'], ensure_ascii=False)}")
            timeline.append(
                {
                    "wall_ts_ms": ts,
                    "delta_ms": ts - anchor_ts,
                    "source": "browser",
                    "seq": e.get("seq"),
                    "summary": " ".join(detail_parts),
                }
            )

        for rec in bt_highlights:
            ts = int(rec["wall_ts_ms"])
            cat = rec.get("category") or "-"
            msg = rec.get("message") or ""
            timeline.append(
                {
                    "wall_ts_ms": ts,
                    "delta_ms": ts - anchor_ts,
                    "source": "bluetoothd",
                    "seq": None,
                    "summary": f"[{cat}] {msg}",
                }
            )

        for rec in usb_in_window:
            ts = int(rec["wall_ts_ms"])
            timeline.append(
                {
                    "wall_ts_ms": ts,
                    "delta_ms": ts - anchor_ts,
                    "source": "usb",
                    "seq": None,
                    "summary": f"{rec.get('event')} port={rec.get('port')} active={rec.get('ports')}",
                }
            )

        for rec in bumble_in_window:
            ts = _bumble_ts_ms(rec)
            if ts is None:
                continue
            timeline.append(
                {
                    "wall_ts_ms": ts,
                    "delta_ms": ts - anchor_ts,
                    "source": "bumble",
                    "seq": None,
                    "summary": f"{rec.get('event')} {rec.get('channel') or ''} {rec.get('reason') or ''}".strip(),
                }
            )

    timeline.sort(key=lambda item: (item["wall_ts_ms"], item["source"]))

    return {
        "target": str(target_path),
        "snapshot_path": str(snapshot_path) if snapshot_path else None,
        "bt_log_path": str(resolved_bt) if resolved_bt else None,
        "usb_log_path": str(resolved_usb) if resolved_usb else None,
        "bumble_jsonl_path": str(resolved_bumble) if resolved_bumble else None,
        "anchor_ts_ms": anchor_ts,
        "anchor_iso": _format_iso(anchor_ts),
        "anchor_source": anchor_source,
        "window_s": window_s,
        "probable_cause": probable_cause,
        "findings": findings,
        "pre_disconnect_read_rtt": pre_rtt,
        "browser_summary": snapshot.get("summary") if snapshot else None,
        "disconnect_error_ts_ms": disconnect_error_ts,
        "gatt_disconnected_ts_ms": gatt_disconnected_ts,
        "counts": {
            "browser_entries": len(entries),
            "bt_total": len(bt_records),
            "bt_in_window": len(bt_in_window),
            "bt_highlights": len(bt_highlights),
            "bt_anomalies": len(bt_anomalies),
            "usb_total": len(usb_records),
            "usb_in_window": len(usb_in_window),
            "usb_transitions": len(usb_transitions),
            "bumble_in_window": len(bumble_in_window),
        },
        "timeline": timeline,
    }


def format_report(result: dict[str, Any], max_timeline: int = 80) -> str:
    """Format analysis result into a concise human-readable report."""
    lines = [
        "=== BLE Disconnect Correlation Report ===",
        f"Snapshot   : {result.get('snapshot_path') or '-'}",
        f"BT Log     : {result.get('bt_log_path') or '-'}",
        f"USB Log    : {result.get('usb_log_path') or '-'}",
        f"Anchor T0  : {result.get('anchor_iso')} ({result.get('anchor_ts_ms')}) via {result.get('anchor_source')}",
        f"Cause      : {result.get('probable_cause')}",
    ]
    pre = result.get("pre_disconnect_read_rtt") or {}
    if pre.get("count"):
        lines.append(
            f"Pre-T0 RTT : count={pre['count']} avg={pre['avg_ms']}ms min={pre['min_ms']}ms max={pre['max_ms']}ms trend={pre['trend']}"
        )
    lines.append("Findings:")
    for item in result.get("findings", []):
        lines.append(f"  - {item}")

    counts = result.get("counts", {})
    lines.append(
        "Window (±{w}s): browser={b}, bt_highlights={bt_h}/{bt_w}, usb_transitions={u_t}/{u_w}".format(
            w=result.get("window_s"),
            b=counts.get("browser_entries", 0),
            bt_h=counts.get("bt_highlights", 0),
            bt_w=counts.get("bt_in_window", 0),
            u_t=counts.get("usb_transitions", 0),
            u_w=counts.get("usb_in_window", 0),
        )
    )

    timeline = result.get("timeline") or []
    if timeline:
        lines.append("Timeline:")
        shown = timeline[-max_timeline:] if len(timeline) > max_timeline else timeline
        if len(timeline) > max_timeline:
            lines.append(f"  ... ({len(timeline) - max_timeline} earlier entries omitted)")
        for item in shown:
            delta_s = item["delta_ms"] / 1000.0
            seq_str = f"#{item['seq']}" if item.get("seq") is not None else "-"
            lines.append(
                f"  {delta_s:+7.3f}s [{item['source']:<10}] {seq_str:<7} {item['summary']}"
            )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mbit-ble-analyze",
        description="Correlate browser debug-transport snapshots with macOS bluetoothd and USB logs.",
    )
    parser.add_argument(
        "target",
        type=Path,
        help="Session directory (logs/observe-*) or browser snapshot JSON file.",
    )
    parser.add_argument("--bt-log", type=Path, default=None, help="Override macos-bluetooth.jsonl path.")
    parser.add_argument("--usb-log", type=Path, default=None, help="Override usb-events.jsonl path.")
    parser.add_argument("--bumble-jsonl", type=Path, default=None, help="Optional Bumble session-*.jsonl path.")
    parser.add_argument(
        "--window",
        type=float,
        default=15.0,
        help="Time window in seconds before and after T0 (default: 15.0).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output full structured JSON instead of text report.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    result = analyze_session(
        args.target,
        bt_log=args.bt_log,
        usb_log=args.usb_log,
        bumble_jsonl=args.bumble_jsonl,
        window_s=args.window,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_report(result))


if __name__ == "__main__":
    main()
