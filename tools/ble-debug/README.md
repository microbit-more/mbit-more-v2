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

## 5. ハードウェアなし自己検証テスト (`LocalLink`)

```bash
cd tools/ble-debug
uv run pytest -v
```
