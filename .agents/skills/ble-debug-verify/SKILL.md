---
name: ble-debug-verify
description: >-
  Use when verifying Microbit More v2 BLE communication, reproducing known bugs or fault
  scenarios (S1 GATT contention, S2 read spike/ATT error, S3 short notify RangeError,
  S4 DATA_TEXT format byte leak, S5 displayPixels partial drop, S6 blackhole timeout/disconnect),
  or capturing before/after GATT RTT and contention baseline metrics using the Bumble simulator
  (mbit-blesim), Control API, live-server, debug-transport.js telemetry, and chrome-devtools MCP.
---

# BLE Debug Verification (`mbit-blesim` + Chrome Telemetry)

End-to-end runbook for verifying `mbit-more-v2` over real BLE radio (Mode 2):

> For real micro:bit V2 + Chrome long-running disconnect observation (Phase A `mbit-ble-observe` / `mbit-ble-analyze`), see [ble-disconnect-observe](../ble-disconnect-observe/SKILL.md).

`Chrome WebBLE (debug-transport.js)` ⇄ `macOS CoreBluetooth` ⇄ `Real BLE Radio` ⇄ `Spare micro:bit V2 (Zephyr hci_uart)` ⇄ `Python Bumble (mbit-blesim)`

Detailed specifications live in:
- [BLE Debug Architecture Design (JA)](../../../docs/ble-debug-design-ja.md)
- [mbit-blesim Usage & Control API](../../../tools/ble-debug/README.md)

## Pre-flight Checks

1. **Check hardware & running daemons**:
   ```bash
   ls /dev/cu.usbmodem* 2>/dev/null || echo "NO_USBMODEM"
   curl -s http://127.0.0.1:8765/status || echo "BLESIM_DOWN"
   curl -skI https://127.0.0.1:5500/dist/microbitMore.mjs | head -n 1 || echo "LIVESERVER_DOWN"
   ```
   - Always use `/dev/cu.usbmodem*` (never `/dev/tty.*`) on macOS.
   - **NEVER** auto-flash `/Volumes/MICROBIT` without explicit user confirmation of which board is plugged in.
2. **Node / nvm PATH**: If `node` or `npm` is missing in non-interactive shells, prefix `PATH`:
   ```bash
   export PATH="$HOME/.nvm/versions/node/$(ls "$HOME/.nvm/versions/node" | tail -n 1)/bin:$PATH"
   ```

## Step 1 — Build Extension & Start Background Daemons

1. **Build `dist/microbitMore.mjs`** after source edits:
   ```bash
   npm run build
   ```
   > **Note**: Keep `dist/*` out of feature PRs unless releasing; restore `dist/*` from `master` before committing feature work.
2. **Start `mbit-blesim`** (if `BLESIM_DOWN`) as a background daemon:
   ```bash
   cd tools/ble-debug && uv run mbit-blesim --auto-port --log-level INFO
   ```
3. **Start HTTPS `live-server`** (if `LIVESERVER_DOWN`) as a background daemon:
   ```bash
   npx --yes live-server . --host=0.0.0.0 --port=5500 --https=./.vscode/live-server-https.cjs --cors --no-browser
   ```

## Step 2 — Load in External Chrome (`chrome-devtools` MCP) & Pair

Prefer `chrome-devtools` MCP against external Chrome (`--autoConnect`) rather than headless webviews when measuring live WebBLE telemetry.

1. Call `list_pages`. If it times out waiting for browser connection, ask the user to enable remote debugging at `chrome://inspect/#remote-debugging` and approve the connection prompt.
2. Open a fresh editor tab with telemetry enabled (`mbitMoreDebug=1`, serving from `https://localhost:5500` so mkcert certs are trusted cleanly):
   - URL: `https://xcratch.github.io/editor/?extension=https://localhost:5500/dist/microbitMore.mjs&mbitMoreDebug=1`
3. Dismiss the startup project modal, then check:
   - `list_network_requests` (`resourceTypes: ["script"]`): confirm `https://localhost:5500/dist/microbitMore.mjs` returned `200`.
   - `list_console_messages` (`types: ["error"]`): confirm `0` errors on load.
4. Ensure `mbit-blesim` is advertising (`connected: false` in `GET /status`). If an older Chrome tab is holding the connection, close or disconnect that tab first.
5. Open the MicroBit More flyout and trigger `scanBLE()`:
   - Click `.scratchCategoryId-microbitMore`, wait for the flyout to scroll to the top, then dispatch `pointerdown`/`mousedown`/`pointerup`/`mouseup`/`click` on `rect.blocklyTouchTargetBackground` overlapping `image.blocklyFlyoutButton` (clicking the `<image>` element directly can miss Blockly's touch target handler).
   - Verify `window.__MBIT_MORE_DEBUG__.enabled === true` via `evaluate_script`.
6. **Ask the user to complete native Web Bluetooth pairing**: CDP cannot click macOS's native Web Bluetooth device chooser; ask the user to select `BBC micro:bit [dbg]` and confirm once paired.

## Step 3 — Inject Fault Scenarios via Control API (`127.0.0.1:8765`)

| Scenario | Purpose | Command |
|---|---|---|
| `normal` | Clean baseline (`STATE` / `MOTION` polling, no faults) | `curl -s -X POST http://127.0.0.1:8765/faults/reset` |
| `s1_gatt_contention` | Widen `conn_interval` (~120ms) to expose `sendCommand` vs Read contention | `curl -s -X POST http://127.0.0.1:8765/scenario -d '{"name": "s1_gatt_contention"}'` |
| `s2_read_spike_and_error` | Inject >1s Read latency spike + `ATT_Error` (`0x0e`) | `curl -s -X POST http://127.0.0.1:8765/scenario -d '{"name": "s2_read_spike_and_error"}'` |
| `s3_short_notify` | Truncate Notify payload (<20B) to test `onNotify` bounds safety | `curl -s -X POST http://127.0.0.1:8765/scenario -d '{"name": "s3_short_notify"}'` followed by `curl -s -X POST http://127.0.0.1:8765/button -d '{"name": "A", "event": "CLICK"}'` |
| `s4_data_text_format_byte` | Send 11-byte `DATA_TEXT` + `[19]=0x14` | `curl -s -X POST http://127.0.0.1:8765/scenario -d '{"name": "s4_data_text_format_byte"}'` then `/data` |
| `s5_pixels_partial_drop` | Drop `PIXELS_1` while accepting `PIXELS_0` | `curl -s -X POST http://127.0.0.1:8765/scenario -d '{"name": "s5_pixels_partial_drop"}'` |
| `s6_timeout_blackhole` | Stop Read/Notify responses (`>15000ms`) | `curl -s -X POST http://127.0.0.1:8765/scenario -d '{"name": "s6_timeout_blackhole"}'` |
| `s6b_connect_drop` | Force disconnect shortly after connect | `curl -s -X POST http://127.0.0.1:8765/scenario -d '{"name": "s6b_connect_drop"}'` |

List all scenarios or trigger inputs dynamically:
```bash
curl -s http://127.0.0.1:8765/scenarios
curl -s -X POST http://127.0.0.1:8765/sensors -d '{"light": 128, "temperature": 25}'
curl -s -X POST http://127.0.0.1:8765/data -d '{"label": "msg", "value": "hello123456"}'
```

## Step 4 — Collect Telemetry & Correlate Logs

1. Clear counters between scenarios (`evaluate_script`):
   ```js
   () => window.__MBIT_MORE_DEBUG__.clear()
   ```
2. After running the scenario / Scratch blocks, capture browser metrics (`evaluate_script`):
   ```js
   () => ({
     summary: window.__MBIT_MORE_DEBUG__.getSummary(),
     contentions: window.__MBIT_MORE_DEBUG__.getEntries({ contentionOnly: true, limit: 20 }),
     errors: window.__MBIT_MORE_DEBUG__.getEntries({ errorsOnly: true, limit: 20 })
   })
   ```
3. Check uncaught Chrome rejections/exceptions via `list_console_messages` (`types: ["error"]`).
4. Correlate client `wallTs` timestamps against server state and packet captures:
   - `curl -s http://127.0.0.1:8765/status` (`read_counts`, `write_count`, `fault_stats`, `snoop_path`, `jsonl_path`)
   - `tools/ble-debug/logs/session-*.jsonl` (JSONL GATT/fault events)
   - `tools/ble-debug/logs/session-*.btsnoop` (open in Wireshark with `btatt` filter for true HCI timing)

## Step 5 — Offline Automated Regression Verification

Run both suites before finalizing any change:
```bash
cd tools/ble-debug && uv run pytest -v
```
```bash
npm test && npx eslint src/vm/extensions/block/debug/debug-transport.js src/vm/extensions/block/microbit-more.js
```

## Common Pitfalls

- **Mac sleep drops USB serial**: After macOS wakes from sleep, `mbit-blesim` loses `/dev/cu.usbmodem*`; restart the `mbit-blesim` daemon.
- **No device shown in Chrome chooser**: Another browser tab still holds the BLE link (`connected: true` on `GET /status`). Close/disconnect that tab before scanning.
- **Git hygiene**: Exclude `CLAUDE.md`, `tools/ble-debug/logs/`, and `dist/*` (unless explicitly building a release) from feature commits/PRs.
