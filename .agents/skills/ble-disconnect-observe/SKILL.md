---
name: ble-disconnect-observe
description: >-
  Use when autonomously setting up, verifying, monitoring, or diagnosing unexpected BLE
  disconnects on a real micro:bit V2 (USB power) connected to Chrome/Chromium WebBLE using
  Phase A simultaneous observation (mbit-ble-observe, mbit-ble-analyze,
  mbit-ble-verify-phase-a, debug-transport.js auto-snapshot, macOS bluetoothd log stream,
  USB port watcher, and chrome-devtools MCP). Covers isolated browser A/B testing (avoiding
  macOS FG:0 scan suppression), automated .sb3 BLE load injection (?project=), Chrome
  browser-process XPC stall correlation, and post-soak cleanup.
---

# Real micro:bit V2 + Chrome BLE Disconnect Observation (Phase A)

Autonomous runbook for capturing and correlating browser WebBLE telemetry, macOS `bluetoothd` logs, and USB port state during long-running real-hardware sessions (Rig 3):

`Chrome WebBLE (debug-transport.js)` ⇄ `macOS CoreBluetooth (bluetoothd)` ⇄ `Real BLE Radio` ⇄ `Real micro:bit V2 (USB Power)`
↳ auto-POST snapshot on disconnect → `mbit-ble-observe (127.0.0.1:8766)` → `mbit-ble-analyze`

For synthetic fault injection against the Bumble simulator (`mbit-blesim`), use [ble-debug-verify](../ble-debug-verify/SKILL.md) instead.

## Pre-flight & Offline Self-Check

1. **Verify Phase A tooling offline**:
   ```bash
   cd tools/ble-debug && uv run mbit-ble-verify-phase-a --mode offline --json
   ```
   Confirm `"ok": true` (all 5 checks pass).
2. **Check bundle freshness** (`dist/microbitMore.mjs` must include `mbitMoreCollector` and `gattDisconnected`):
   - Compare timestamps or check `grep -q "mbitMoreCollector" dist/microbitMore.mjs && grep -q "gattDisconnected" dist/microbitMore.mjs`.
   - If missing or stale relative to `src/vm/extensions/block/debug/debug-transport.js`, rebuild:
     ```bash
     npm run build
     ```
   > **Note**: Keep `dist/*` out of feature PRs unless releasing.

## Step 1 — Start Daemons

1. **Start HTTPS `live-server`** if `https://127.0.0.1:5500/dist/microbitMore.mjs` is down (`IsDaemon: true`, `WaitMsBeforeAsync: 500`):
   ```bash
   npx --yes live-server . --host=0.0.0.0 --port=5500 --https=./.vscode/live-server-https.cjs --cors --no-browser
   ```
2. **Start `mbit-ble-observe`** (if `http://127.0.0.1:8766/health` is down):
   - **Autonomous disconnect-triggered wakeup (recommended for soak watch)**:
     Run as a **non-daemon** background task (`IsDaemon: false`, `WaitMsBeforeAsync: 500`, `NotificationTimeoutSeconds: 7200`):
     ```bash
     cd tools/ble-debug && uv run mbit-ble-observe --stop-after-disconnects 1 --duration 7200
     ```
     The system wakes the agent automatically as soon as a real disconnect snapshot arrives and `session-summary.json` is written (zero polling).
   - **Continuous multi-event monitoring**:
     Run as a daemon (`IsDaemon: true`, `WaitMsBeforeAsync: 500`) without `--stop-after-disconnects`:
     ```bash
     cd tools/ble-debug && uv run mbit-ble-observe
     ```

## Step 2 — Verify Live Stack

Confirm CORS/Private-Network-Access headers, live macOS `bluetoothd` stream, and served bundle before opening Chrome:
```bash
cd tools/ble-debug && uv run mbit-ble-verify-phase-a --mode live --json
```
Confirm `"ok": true` (`observer_status`, `observer_cors_pna`, `macos_bt_log_flowing`, `extension_bundle` all `passed: true`).

## Step 3 — Attach Chrome via `chrome-devtools` MCP

1. Call `list_pages`. If it times out, ask the user to enable remote debugging at `chrome://inspect/#remote-debugging`.
2. **If an editor tab is already connected** and `window.__MBIT_MORE_DEBUG__` exists, attach the collector URL without interrupting the session (`evaluate_script`):
   ```js
   () => {
     if (!window.__MBIT_MORE_DEBUG__) return { ok: false, reason: 'debug_disabled' };
     window.__MBIT_MORE_DEBUG__.setCollectorUrl('http://127.0.0.1:8766/browser-snapshot');
     return { ok: true, collectorUrl: window.__MBIT_MORE_DEBUG__.collectorUrl };
   }
   ```
   - **Mandatory buffer clear when reusing a tab after an earlier disconnect**: `mbit-ble-analyze` anchors `T0` on `min(gatt_disconnects)` / `min(disconnect_errors)`. If the tab previously disconnected (stale `gattDisconnected` / `disconnectError` in the ring buffer), call `window.__MBIT_MORE_DEBUG__.clear()` right after reconnecting, verify `collectorUrl` is still set, and confirm fresh `read` entries are being recorded before waiting.
3. **Otherwise open a fresh editor tab** with telemetry + collector enabled:
   - URL: `https://xcratch.github.io/editor/?extension=https://localhost:5500/dist/microbitMore.mjs&mbitMoreDebug=1&mbitMoreCollector=http://127.0.0.1:8766/browser-snapshot`
   - Dismiss the startup modal, verify `list_console_messages` (`types: ["error"]`) has 0 errors, open the MicroBit More category, and trigger `scanBLE()` via `rect.blocklyTouchTargetBackground` overlapping `image.blocklyFlyoutButton`.
   - **Ask the user once to pair in macOS's native Web Bluetooth chooser**: CDP cannot click native OS BLE dialogs; ask the user to select their real `BBC micro:bit` and confirm once connected.

## Step 4 — End-to-End Browser→Observer Smoke Verification

Send a non-disconnect smoke snapshot from Chrome (`evaluate_script`):
```js
async () => await window.__MBIT_MORE_DEBUG__.sendSnapshot(undefined, 'smoke')
```
- Confirm return value is `{ ok: true, status: 200 }`.
- Check observer state:
  ```bash
  curl -s http://127.0.0.1:8766/status
  ```
  Confirm `snapshots_received >= 1`, `disconnect_snapshots_received === 0` (did not trigger `--stop-after-disconnects`), and `bt_log_lines > 0`.

## Step 5 — Autonomous Wait & Diagnosis

1. **Wait reactively**:
   - When running `mbit-ble-observe --stop-after-disconnects 1`, stop calling tools and let the system notify you on task completion.
   - When running as a daemon, query `curl -s http://127.0.0.1:8766/analysis` when a disconnect occurs.
2. **Inspect correlation result**:
   - Read `session-summary.json` (printed as `SESSION_SUMMARY_PATH=...`) or run:
     ```bash
     cd tools/ble-debug && uv run mbit-ble-analyze <session_dir> --json
     ```
   - Report `probable_cause`, `findings`, `pre_disconnect_read_rtt`, and the `T0` window timeline (`browser` + `bluetoothd` + `usb`).
3. **Disambiguate `timeout_with_bt_link_issue` vs. browser-process XPC stall**:
   - `mbit-ble-analyze` flags `timeout_with_bt_link_issue` whenever `bt_anomalies` matches keywords in `±15s`, which can include routine `WirelessProximity` lines (`Started to advertise ... with error (null)`) and post-`T0` client-initiated teardown (`locally-initiated`, `ledisconnectionreason: Unused`, `reason 722`).
   - Always cross-check raw `macos-bluetooth.jsonl` around `T0` for three signals:
     1. **Missing `CBMsgIdCharacteristicReadValue`**: Normally every browser `read` (`STATE`/`MOTION`) reaches `bluetoothd` within ~1ms. If the final hung browser `read` never appears as `CBMsgIdCharacteristicReadValue`, the stall is inside the browser process before XPC—not on the radio link.
     2. **Silence across all XPC sessions of the browser PID**: Check whether sibling XPC traffic from the same PID (e.g. Chromium's ~1s `CBMsgIdRetrievePairedPeersWithOptions` polling) also paused across the stall window, while `bluetoothd` itself kept running.
     3. **Link & peripheral liveness**: Check if `bluetoothd` still communicated with the micro:bit during the client silence (e.g. GAP name read `0x0003`) and later closed the link with `locally-initiated` (`reason 722`) after `CBMsgIdCancelPeripheralConnection` arrived.
   - Note: ~1.0s gaps (`0.95s–1.5s`) during inactive/occluded windows are normal Chromium timer throttling and do not trip `BLETimeout` (`15000ms`).

## Browser Isolation (A/B Testing Heavy Chrome vs. Clean Browser)

When an active Chrome process holds many tabs/extensions/PWAs (which can cause multi-second main/Bluetooth XPC stalls), isolate a clean 1-tab browser without closing the user's Chrome session:

- **Pitfall — Do NOT launch a second `Google Chrome` instance (`open -na "Google Chrome" --args --user-data-dir=...`) for WebBLE**: macOS `bluetoothd` treats the second process sharing bundle ID `com.google.Chrome` as background (`FG:0` on `CBMsgIdScan`) and suppresses wildcard scan results, leaving the Web Bluetooth chooser empty even though the primary Chrome (`FG:1`) sees `BBC micro:bit`.
- **Use a separate-Bundle-ID Chromium browser as a single instance**: Launch e.g. `Microsoft Edge` (`com.microsoft.edgemac`) **without `-n`**:
  1. Confirm only one main process exists:
     ```bash
     pgrep -fl "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
     ```
  2. Open the editor URL directly into that single instance (`open -a "Microsoft Edge" "<URL>"`) so `bluetoothd` assigns `FG:1` (`start active ThirdPartyApp scan`).
  3. On first run in an alternate browser, accept macOS Bluetooth TCC permission and any `https://localhost:5500` self-signed cert prompt.

## Automated BLE Load Injection (`.sb3` + `?project=`)

To stress both GATT `read` polling and continuous `write` traffic (instead of idle polling alone), generate a temporary `.sb3` under `tools/ble-debug/logs/` (gitignored) from `examples/basic/connection.sb3` and auto-load it via `?project=`:

1. **Build `tools/ble-debug/logs/ble-load-test.sb3`** (using `examples/basic/connection.sb3` assets):
   - Set `extensionURLs` to `[["microbitMore", "https://localhost:5500/dist/microbitMore.mjs"]]`.
   - Set `monitors` with `visible: true` for all four reporters (`microbitMore_getLightLevel`, `microbitMore_getCompassHeading`, `microbitMore_getPitch`, `microbitMore_getRoll`).
   - Trigger a single `event_broadcast` (`start_load`) from both `event_whenflagclicked` and `microbitMore_whenConnectionChanged` (`STATE: "connected"`), handled by `event_whenbroadcastreceived` → `control_forever` alternating `microbitMore_displayMatrix` and `control_wait` (`0.2s`) so load starts automatically on BLE connect without duplicate loops.
2. **Verify HTTPS serving and open with `?project=`**:
   ```bash
   curl -sk -I https://127.0.0.1:5500/tools/ble-debug/logs/ble-load-test.sb3 | head -n 5
   ```
   Open:
   `https://xcratch.github.io/editor/?extension=https://localhost:5500/dist/microbitMore.mjs&project=https://localhost:5500/tools/ble-debug/logs/ble-load-test.sb3&mbitMoreDebug=1&mbitMoreCollector=http://127.0.0.1:8766/browser-snapshot`
   - **Close any older connected editor tab first**: a micro:bit stops advertising while connected to another tab.
   - Even without CDP attached to an alternate browser, confirm active load in `macos-bluetooth.jsonl` by checking the browser PID for `CBMsgIdCharacteristicReadValue` (`0x0016`/`0x0018`) and `CBMsgIdCharacteristicWriteValue` (`0x0014`).

## Cleanup After Long Soak Runs

A 2-hour (`7200s`) soak writes ~1+ GB to `macos-bluetooth.jsonl`. Once analysis is complete:
1. Delete the raw Bluetooth stream while preserving `session-summary.json` and `usb-events.jsonl`:
   ```bash
   rm -f tools/ble-debug/logs/observe-<session>/macos-bluetooth.jsonl
   ```
2. Stop the `live-server` daemon (port `5500`) via `manage_task` (`kill`) if no longer needed.

## Step 6 — Offline Regression Suite

Run before finalizing any code changes:
```bash
npm test && npx eslint src/vm/extensions/block/debug/debug-transport.js src/vm/extensions/block/debug/debug-transport.test.js
```
```bash
cd tools/ble-debug && uv run pytest -v && uv run mbit-ble-verify-phase-a --mode offline
```
