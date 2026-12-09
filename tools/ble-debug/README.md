# Microbit More v2 BLE Debug Simulator (`mbit-blesim`)

Google Bumble と予備の BBC micro:bit V2（Zephyr `hci_uart`）を使い、実ブラウザの Web Bluetooth（Mode 2）経路上で通信遅延・パケット異常・GATT 競合を再現・解析するためのデバッグ環境です。

詳細は [BLE デバッグ・カオス検証環境 設計書](../../docs/ble-debug-design-ja.md) を参照してください。

## 1. セットアップ

```bash
cd tools/ble-debug
uv sync
```

## 2. 予備 micro:bit V2 の HCI コントローラ化

予備の micro:bit V2 に `115200bps`・フロー制御なしの Zephyr `hci_uart` ファームウェアを書き込みます。

```bash
cd tools/ble-debug/zephyr
./build-hci-hex.sh
```

ローカルに `west` + `$ZEPHYR_BASE` がない場合は Docker（`ghcr.io/zephyrproject-rtos/zephyr-build:main`、Zephyr `v4.5.0`）を使って自動ビルドします。生成された `.hex` を `MICROBIT` ドライブへコピーしてください。

```bash
cp build/microbit-v2-hci-uart-115200.hex /Volumes/MICROBIT/
```

※ 通常の micro:bit V2 に戻す場合は、任意の MakeCode `.hex` ファイルを `MICROBIT` ドライブへコピーしてください。

## 3. シミュレータの起動（Mode 2）

USB ポートの一覧確認と起動:

```bash
cd tools/ble-debug
uv run mbit-blesim --list-ports
uv run mbit-blesim --auto-port
```

手動でポートを指定する場合（macOS では必ず `/dev/cu.usbmodem*` を指定）:

```bash
uv run mbit-blesim --transport serial:/dev/cu.usbmodem1102,115200
```

起動すると `"BBC micro:bit [dbg]"` としてアドバタイズを開始し、デフォルトで `logs/session-YYYYMMDD-HHMMSS.btsnoop` に HCI パケットログを記録します（Wireshark でそのまま開けます）。

## 4. Chrome / Scratch からの接続確認

1. `mbit-more-v2` ルートで `npm run watch`、および [VS Code + Xcratch デバッグ手順](../../docs/debugging-ja.md) または `npm run start:local` を起動します。
2. Chrome で拡張機能ブロックからスキャンを実行し、`BBC micro:bit [dbg]` を選択して接続します。

## 5. Chaos Engine・動的シナリオ制御 (`scenarios/` & Control API)

`mbit-blesim` 起動中はローカル HTTP Control API（既定 `http://127.0.0.1:8765`）で異常注入や仮想センサー・イベント操作を行えます。

```bash
# シナリオ一覧と現在のステータス確認
curl -s http://127.0.0.1:8765/scenarios
curl -s http://127.0.0.1:8765/status

# プリセットシナリオを動的適用（例: S1 GATT競合 / S3 短絡Notify / S6 ブラックホール）
curl -s -X POST http://127.0.0.1:8765/scenario -d '{"name": "s1_gatt_contention"}'
curl -s -X POST http://127.0.0.1:8765/scenario -d '{"name": "s3_short_notify"}'
curl -s -X POST http://127.0.0.1:8765/button -d '{"name": "A", "event": "CLICK"}'
curl -s -X POST http://127.0.0.1:8765/scenario -d '{"name": "s6_timeout_blackhole"}'

# 正常系へ戻す
curl -s -X POST http://127.0.0.1:8765/faults/reset
```

起動時にシナリオを指定することも可能です:

```bash
uv run mbit-blesim --auto-port --scenario s2_read_spike_and_error
```

## 6. ブラウザ側テレメトリ計測 (`debug-transport.js`)

ブラウザ上で GATT 操作の RTT・並列競合 (`inFlightCount > 1`)・エラー履歴を取得したい場合は、URL クエリまたは DevTools Console から有効化できます（無効時は元インスタンスをそのまま使用するためオーバーヘッド 0 です）。

1. **有効化**:
   - URL に `?mbitMoreDebug=1` を付与して Scratch エディタを開く、またはスキャン前に Chrome DevTools Console で以下を実行:
     ```js
     window.__MBIT_MORE_DEBUG__ = true;
     ```
2. **集計・トレース出力（DevTools Console）**:
   ```js
   // 操作回数・平均/P50/P95/最大RTT・競合回数・直近エラーを表示
   window.__MBIT_MORE_DEBUG__.getSummary();

   // 競合やエラーが発生した操作だけを抽出
   window.__MBIT_MORE_DEBUG__.getEntries({ contentionOnly: true });
   window.__MBIT_MORE_DEBUG__.getEntries({ errorsOnly: true });

   // ログを JSON ファイルとしてダウンロード（.jsonl / .btsnoop との時刻突合用）
   window.__MBIT_MORE_DEBUG__.exportTrace({ download: true });

   // ログをリセット
   window.__MBIT_MORE_DEBUG__.clear();
   ```

## 7. ハードウェアなし自己検証テスト (`LocalLink`)

```bash
cd tools/ble-debug
uv run pytest -v
```

## 8. 実機 × Chrome 長時間同時観測（Phase A: `mbit-ble-observe` / `mbit-ble-analyze`）

実機 micro:bit V2（USB 給電）と Chrome WebBLE の長時間接続で起きる突発的な通信途絶を切り分けるための同時観測手順です。

1. **観測デーモンの起動**（macOS `bluetoothd` ログ + USB ポート監視 + スナップショット受信サーバー `127.0.0.1:8766` を同時に開始）:
   ```bash
   cd tools/ble-debug
   uv run mbit-ble-observe
   ```
2. **ブラウザからデバッグ＋自動スナップショットを有効にして接続**:
   - URL クエリで指定する場合:
     ```text
     ?mbitMoreDebug=1&mbitMoreCollector=http://127.0.0.1:8766/browser-snapshot
     ```
     （例: `https://xcratch.github.io/editor/?extension=https://localhost:5500/dist/microbitMore.mjs&mbitMoreDebug=1&mbitMoreCollector=http://127.0.0.1:8766/browser-snapshot`）
   - すでに `?mbitMoreDebug=1` で開いているタブの DevTools Console から後付けで設定する場合:
     ```js
     window.__MBIT_MORE_DEBUG__.setCollectorUrl('http://127.0.0.1:8766/browser-snapshot');
     ```
   切断（`disconnectError` / `gattserverdisconnected`）が起きると、1 秒後にブラウザ側の直前トレースが自動送信され、観測ターミナル上に相関解析結果が出力されます。
3. **保存済みセッションの再解析**:
   ```bash
   cd tools/ble-debug
   uv run mbit-ble-analyze logs/observe-YYYYMMDD-HHMMSS
   ```
4. **AI エージェント / 自動検証向けオプション・API**:
   - オフライン自己診断・ライブ環境検証:
     ```bash
     cd tools/ble-debug
     uv run mbit-ble-verify-phase-a --mode offline --json
     uv run mbit-ble-verify-phase-a --mode live --json
     ```
   - 1 回の切断受信（`smoke` / `manual` は除外）または指定秒数で自動終了し `session-summary.json` を出力:
     ```bash
     uv run mbit-ble-observe --stop-after-disconnects 1 --duration 3600
     ```
   - 観測中の状態確認・最新相関レポート取得: `GET http://127.0.0.1:8766/status` / `GET http://127.0.0.1:8766/analysis`
