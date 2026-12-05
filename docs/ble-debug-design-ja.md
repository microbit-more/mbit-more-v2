# Bumble + 予備 micro:bit V2 による BLE デバッグ・カオス検証環境 設計書

## 1. 目的と設計方針

### 1.1 目的
`mbit-more-v2` の通信アーキテクチャ改善（送信キュー制御、GATT 排他ロック、エラー復旧、プロトコル整合性の強化）に先立ち、**ブラウザの Web Bluetooth API（`ble-web.js`）と OS の BLE スタック（macOS CoreBluetooth）を通した実電波経路**において、通信遅延やパケット異常を決定論的に再現・計測できる検証基盤を構築する。

### 1.2 基本方針
1. **HCI コントローラに予備の BBC micro:bit V2 を使用する**
   - 予備の micro:bit V2 に Zephyr の `samples/bluetooth/hci_uart` を書き込み、USB CDC-ACM シリアル経由の外部 HCI コントローラとして利用する。
2. **Mode 2（実 BLE 電波対向）を主軸とする**
   - `Chrome (WebBLE)` ⇄ `Mac 内蔵 Bluetooth` ⇄ `実 BLE 電波` ⇄ `予備 micro:bit V2 (HCI)` ⇄ `Google Bumble 仮想 micro:bit サーバー` の構成を主軸とし、OS・ブラウザ固有の GATT 制約や無線リンク遅延を含めて検証する。
   - 同じ仮想デバイス状態機械と異常注入エンジンを共有することで、ハードウェア不要の `LocalLink` 自動テスト（CI 用）や、Bumble を Central にした実機ファームウェア（`pxt-mbit-more-v2`）への自動負荷試験（HIL）にも最小差分で展開できる構造とする。
3. **拡張機能リポジトリ内に配置する**
   - `mbit-more-v2/tools/ble-debug/` 配下に Python / Zephyr 資材を集約し、拡張機能ソースと同一リポジトリでバージョン管理する。

### 1.3 リポジトリ構造上の制約
`mbit-more-v2` の `src/vm/io/`、`src/vm/util/`、`src/vm/extension-support/` は `scripts/setup-dev.mjs` が `../scratch-editor/packages/scratch-vm/src/` へ張るシンボリックリンクであり、`.gitignore` によってリポジトリ管理外となっている。

そのため、ブラウザ側のデバッグ・計測フックは `src/vm/io/ble-web.js` を直接編集せず、必ず `src/vm/extensions/block/` 配下（`MicrobitMore` が保持する `this._ble` アダプタ境界）に実装する。これにより、ローカル `scratch-gui` 開発環境と Xcratch 配信バンドル（`dist/microbitMore.mjs`）の双方で同一のテレメトリを取得できる。

---

## 2. 全体アーキテクチャ

### 2.1 Mode 2（主軸）システム構成図

```mermaid
flowchart LR
    subgraph Browser["Chrome / Scratch VM (macOS)"]
        MM["MicrobitMore (microbit-more.js)"]
        DT["DebugTransportWrapper (debug-transport.js)"]
        WB["WebBLE (ble-web.js)"]
        MM --> DT --> WB
    end

    subgraph MacOS["macOS Host"]
        CB["CoreBluetooth + Mac Built-in BT"]
    end

    subgraph HCI["Spare micro:bit V2 (HCI Controller)"]
        ZEPHYR["Zephyr hci_uart (115200bps, No Flow Control)"]
    end

    subgraph BumbleProc["Python Bumble Process (tools/ble-debug)"]
        TRANS["Serial H4 Transport (/dev/cu.usbmodem*)"]
        HOST["Bumble Host / GATT Server"]
        CHAOS["Fault Injector (Chaos Engine)"]
        MODEL["Virtual micro:bit State Model (V1 / V2)"]
        CTRL["Control API (CLI / Local HTTP)"]
        SNOOP["BtSnooper (.btsnoop) & JSONL Logger"]

        TRANS --> HOST --> CHAOS --> MODEL
        CTRL --> CHAOS
        CTRL --> MODEL
        HOST --> SNOOP
        CHAOS --> SNOOP
    end

    WB --> CB
    CB <-->|"Real BLE Radio (2.4GHz)"| ZEPHYR
    ZEPHYR <-->|"USB CDC-ACM Serial"| TRANS
```

### 2.2 検証モードの拡張性（共通モデルの再利用）
`Virtual micro:bit State Model` と `Fault Injector` をトランスポートから分離しておくことで、以下の3モードを同一の定義で運用できる。

| モード | 経路 | 用途 | 位置づけ |
|---|---|---|---|
| **Mode 2** | Chrome `WebBLE` ⇄ Mac BT ⇄ 予備 V2 (HCI) ⇄ Bumble | 実ブラウザ + 実無線スタックでの遅延・GATT 競合・切断検証 | **主軸（標準デバッグ）** |
| **LocalLink** | Bumble Central ⇄ `LocalLink` ⇄ Bumble 仮想 V2 | ハードウェア不要のプロトコル適合・回帰 `pytest`（CI） | 補助（自動テスト） |
| **HIL（将来）** | `pytest` + Bumble Central ⇄ 予備 V2 (HCI) ⇄ 実機 micro:bit | `pxt-mbit-more-v2` 実機へのコマンド連打・異常パケット耐性試験 | 将来拡張 |

---

## 3. リポジトリ内ディレクトリ構成設計

```text
mbit-more-v2/
├── docs/
│   ├── debugging-ja.md               # 既存 VS Code + Xcratch デバッグ手順（本設計書へリンク）
│   └── ble-debug-design-ja.md        # 本設計書
├── src/vm/extensions/block/
│   └── debug/
│       └── debug-transport.js        # ?mbitMoreDebug=1 等で有効化される軽量計測ラッパー
└── tools/ble-debug/
    ├── pyproject.toml                # Python 3.11+ / bumble / pyserial / aiohttp / pytest
    ├── README.md                     # セットアップ・Wireshark 連携手順
    ├── zephyr/
    │   ├── prj.conf                  # BLE Controller + H4 UART + バッファ設定
    │   ├── boards/
    │   │   └── bbc_microbit_v2.overlay # uart0 115200bps 固定・RTS/CTS 無効化
    │   └── build-hci-hex.sh          # Zephyr hci_uart .hex ビルドスクリプト
    ├── mbit_blesim/
    │   ├── __init__.py
    │   ├── protocol.py               # UUID・コマンド/イベント定数・エンコーダ/デコーダ
    │   ├── device_model.py           # V1/V2 状態機械（センサー・GPIO・LED・トーン・Data）
    │   ├── fault_injector.py         # 遅延・ロス・破損・ATT エラー・切断のルールエンジン
    │   ├── gatt_server.py            # Bumble Device / Service / 9 Characteristics / Advertising
    │   ├── control_api.py            # 動的プロファイル切替・仮想入力注入用 HTTP API / REPL
    │   └── cli.py                    # 起動 CLI（--port / --auto-port / --hw / --scenario）
    ├── scenarios/
    │   ├── normal.json               # 正常系ベースライン
    │   ├── latency_spike.json        # スパイク遅延・Connection Interval 拡大
    │   ├── gatt_contention.json      # Read 遅延中に Notify・Write 競合を誘発
    │   ├── malformed_packets.json    # 短絡・過剰長・未知フォーマット・NaN 注入
    │   └── supervision_timeout.json  # 無応答ブラックホール・途中 HCI 切断
    ├── logs/                         # .btsnoop / .jsonl 出力先（.gitignore 対象）
    └── tests/
        └── test_virtual_device.py    # Bumble LocalLink を用いた自己検証テスト
```

### 設定ファイルへの反映方針
- **`.gitignore`**: 以下を追記し、仮想環境やキャプチャログを除外する。
  - `tools/ble-debug/.venv/`
  - `tools/ble-debug/logs/`
  - `*.btsnoop`
- **`.eslintignore`**: 現在は `./src` 全体が対象だが、将来 `./src` の lint を有効化しても `tools/` は JS 対象外となるよう、必要に応じて `tools/` を明示除外する。
- **`src/vm/extensions/block/debug/debug-transport.js`**: `dist/microbitMore.mjs` へのバンドル肥大化を防ぐため、UI パネルは持たず Console API（`window.__MBIT_MORE_DEBUG__`）と最小限のリングバッファ計測のみに留める。

---

## 4. 予備 micro:bit V2 の HCI コントローラ化設計（macOS）

### 4.1 macOS で予備 micro:bit V2 を使う技術的優位性
- **OS 設定変更が不要**: 一般的な USB Bluetooth ドングルは macOS が自動認識して奪取するため `sudo nvram bluetoothHostControllerSwitchBehavior="never"` が必要になるが、micro:bit V2（Zephyr `hci_uart`）は **USB CDC-ACM シリアルポート** として認識されるため、macOS 内蔵 Bluetooth（CoreBluetooth / Chrome WebBLE 側）と完全に干渉せず共存できる。
- **可逆性**: 通常の MakeCode `.hex` を `MICROBIT` ドライブへドラッグ＆ドロップするだけで、数秒で通常の micro:bit V2 に戻せる。

### 4.2 必須ハードウェア制約と Zephyr 設定
Zephyr 標準の `samples/bluetooth/hci_uart` は開発ボード向けに高ボーレート・フロー制御ありを前提としているため、micro:bit V2 では以下を必ずオーバーライドする。

| 項目 | 設定値 | 理由 |
|---|---|---|
| UART ボーレート | **`115200` bps 固定** | Zephyr 既定の `1000000` bps はオンボードインターフェース MCU（DAPLink）で取りこぼし・通信不能となる |
| フロー制御 | **RTS/CTS 無効** | nRF52833 とインターフェース MCU 間にハードウェアフロー制御線が結線されていない |
| macOS デバイスパス | **`/dev/cu.usbmodem*`** | `/dev/tty.usbmodem*` は DCD 待ちでブロックする場合があるため、必ず `cu.*` を使う |
| Bumble Transport 指定 | `serial:/dev/cu.usbmodemXXXX,115200` | `--auto-port` 時は USB VID `0x0D28` / PID `0x0204`（micro:bit DAPLink）を自動検出する |

#### `tools/ble-debug/zephyr/boards/bbc_microbit_v2.overlay` 設計例
```dts
/ {
    chosen {
        zephyr,bt-c2h-uart = &uart0;
    };
};

&uart0 {
    current-speed = <115200>;
    /delete-property/ hw-flow-control;
    status = "okay";
};
```

#### `tools/ble-debug/zephyr/prj.conf` 設計方針
- `CONFIG_BT=y`、`CONFIG_BT_HCI_RAW=y`、`CONFIG_BT_CTLR=y` を有効化（標準 `hci_uart` 構成）。
- 異常注入時の安定動作のため、`CONFIG_BT_BUF_ACL_TX_COUNT` / `CONFIG_BT_BUF_CMD_TX_COUNT` に余裕を持たせ、UART 受信リングバッファも十分確保する。
- **帯域上限と将来の切り替え**: `115200bps`（実効約 11.5 KB/s）は Microbit More v2 の通常ポーリング（`STATE_CH` 7B + `MOTION_CH` 18B @ 20Hz）および遅延・異常パケット注入に対して十分な余裕がある。将来、極端な HCI フラッディング試験を行う場合は、CLI の `--transport` オプションを `usb:1915:521f`（nRF52840 Dongle + `hci_usb`）へ差し替えるだけでコード変更なく移行できる設計とする。

---

## 5. 仮想 micro:bit GATT サーバー仕様（実装完全準拠）

> [!IMPORTANT]
> 既存の `docs/specification.md` や未使用モジュール（`event-parser.js` / `command-encoder.js`）には古い定義が含まれているため、本シミュレータは **`pxt-mbit-more-v2`（`MbitMoreService.cpp`, `MbitMoreDevice.cpp`, `MbitMoreCommon.h`）および `src/vm/extensions/block/microbit-more.js` の実コード** に完全準拠させる。

### 5.1 BLE Advertising 31バイト制約への対応
`microbit-more.js` の `scanBLE()` は以下のフィルタでスキャンを行う。

```javascript
filters: [
    {namePrefix: 'BBC micro:bit'},
    {services: ['0b50f3e4-607f-4151-9091-7d008d6ffc5c']}
]
```

BLE Legacy Advertising（`ADV_IND`）の上限は **31 bytes** であり、Flags（3B）＋ Complete Local Name `"BBC micro:bit [dbg]"`（21B）＋ 128-bit Service UUID（18B）は単一パケットに収まらない（計 42B）。そのため、Bumble サーバーでは以下のように **Advertising Data と Scan Response Data に分割設定** する。

| パケット種別 | 格納内容 | バイト数 |
|---|---|---|
| **Advertising Data (`ADV_IND`)** | Flags (`0x06`, 3B) + Complete Local Name `"BBC micro:bit [dbg]"` (21B) | 24 / 31 B |
| **Scan Response Data (`SCAN_RSP`)** | Complete List of 128-bit Service UUIDs (`0b50f3e4-607f-4151-9091-7d008d6ffc5c`, 18B) | 18 / 31 B |

※ Chrome / CoreBluetooth はアクティブスキャンで `SCAN_RSP` を取得してサービス UUID とデバイス名の両方を照合するため、実機と同じスキャンダイアログに表示される。

### 5.2 Service & 全 9 Characteristics 定義

Service UUID: `0b50f3e4-607f-4151-9091-7d008d6ffc5c`

| Characteristic | UUID (`0b50XXXX-607f-4151-9091-7d008d6ffc5c`) | Properties | サイズ | ペイロード仕様（実コード準拠） |
|---|---|---|---|---|
| `COMMAND_CH` | `0100` | Read, Write, WriteWithoutResponse | 20B | **Read**: `[0]=hw (1:V1, 2:V2)`, `[1]=protocol (2)`, `[2]=route (0:BLE)`, `[3..19]=0`<br>**Write**: `[0]=(cmdGroup<<5)\|subCmd`, `[1..]=payload` |
| `STATE_CH` | `0101` | Read | **7B** | `[0..3]` `uint32LE` (GPIO bit `0,1,2,8,12,13,14,15,16` / Button bit `24:P0, 25:P1, 26:P2, 27:A, 28:B, 29:LOGO`), `[4]` light (`0..255`), `[5]` `temp + 128`, `[6]` sound (`0..255`) |
| `MOTION_CH` | `0102` | Read | **18B** | `[0..1]` pitch `int16LE` (`rad*1000`), `[2..3]` roll `int16LE`, `[4..9]` accel X/Y/Z `int16LE` (`1G=1024`), `[10..11]` compass `uint16LE`, `[12..17]` mag X/Y/Z `int16LE` |
| `PIN_EVENT_CH` | `0110` | Read, Notify | **20B** | `[0]` pinIndex, `[1]` event (`2:RISE, 3:FALL, 4:PULSE_HIGH, 5:PULSE_LOW`), `[2..5]` `uint32LE` value/timestamp, `[19]=0x11` |
| `ACTION_EVENT_CH` | `0111` | Read, Notify | **20B** | `[19]=0x12`<br>**Button (`[0]=0x01`)**: `[1..2]` `uint16LE` Component ID (`1:A, 2:B, 100:P0, 101:P1, 102:P2, 121:LOGO`), `[3]` event (`1:DOWN..6:DOUBLE_CLICK`), `[4..7]` `uint32LE` timestamp<br>**Gesture (`[0]=0x02`)**: `[1]` gestureID (`1..11`), `[2..5]` `uint32LE` timestamp |
| `ANALOG_IN_P0` | `0120` | Read (Auth相当) | **2B** | `[0..1]` `uint16LE` (`0..1023`) |
| `ANALOG_IN_P1` | `0121` | Read (Auth相当) | **2B** | `[0..1]` `uint16LE` (`0..1023`) |
| `ANALOG_IN_P2` | `0122` | Read (Auth相当) | **2B** | `[0..1]` `uint16LE` (`0..1023`) |
| `MESSAGE_CH` | `0130` | Read, Notify | **20B** | V2 のみ購読。`[0..7]` ASCII label (0埋め)。<br>**DATA_NUMBER (`[19]=0x13`)**: `[8..11]` `float32LE`<br>**DATA_TEXT (`[19]=0x14`)**: `[8..18]` ASCII text (11B) |

### 5.3 `COMMAND_CH` 受信コマンドデコード仕様
`device_model.py` は以下のコマンドを受信して内部状態を更新する（`cmdGroup = data[0] >> 5`, `subCmd = data[0] & 0x1f`）。

- `CMD_CONFIG (0x00)`: `MIC (0x01)`（マイク有効/無効）、`TOUCH (0x02)`（P0–P2 タッチモード有効化）
- `CMD_PIN (0x01)`: `SET_OUTPUT (0x01)`、`SET_PWM (0x02)`、`SET_SERVO (0x03)`、`SET_PULL (0x04)`、`SET_EVENT (0x05)`
- `CMD_DISPLAY (0x02)`: `CLEAR (0x00)`、`TEXT (0x01)`（`[1]=delay/10, [2..]=ASCII`）、`PIXELS_0 (0x02)`（行 0..2 の 15B）、`PIXELS_1 (0x03)`（行 3..4 の 10B、受信時に5x5マトリクス反映）
- `CMD_AUDIO (0x03)`: `STOP_TONE (0x00)`、`PLAY_TONE (0x01)`（`[1..4]=periodUs uint32LE, [5]=volume`）
- `CMD_DATA (0x04)`: `NUMBER (0x01)`（`[1..8]=label, [9..12]=float32LE`）、`TEXT (0x02)`（`[1..8]=label, [9..19]=ASCII`）

---

## 6. 通信遅延・パケット異常の注入（Chaos Engine）設計

`fault_injector.py` は Characteristic ごと・方向（`read` / `write` / `notify` / `link`）ごとにルールを適用できるパイプラインとして設計する。

| 異常カテゴリ | Bumble での注入メカニズム | 制御パラメータ例 | 検証できる挙動 |
|---|---|---|---|
| **ATT Read 応答遅延 / スパイク** | `CharacteristicValue(read=...)` の非同期ハンドラ内で `await asyncio.sleep(delay)` | `base_ms`, `jitter_ms`, `every_n`, `spike_ms` (例: 1200ms, 5000ms) | ポーリング遅延時の `bleBusy` ロック維持・`bleBusyTimeoutID` 誤解除・`BLETimeout` |
| **実無線リンク遅延（Write 詰まり）** | `ble-web.js` は `writeValueWithoutResponse` を使うため、サーバー側 sleep では送信完了が遅延しない。Bumble から **L2CAP Connection Parameter Update** を送り Connection Interval を拡大する | `conn_interval_min_ms`, `conn_interval_max_ms` (例: 15ms → 150ms〜400ms), `supervision_timeout_ms` | OS/Controller TX バッファ滞留、`sendCommandInterval (30ms)` 追い越しによる GATT 競合 |
| **Notify 遅延・順序逆転・ストーム** | Notify 送信キューで遅延・並べ替え・高頻度バースト発火を実施 | `delay_ms`, `reorder_pair`, `burst_count`, `burst_interval_ms` | イベント取りこぼし、DOWN/UP 逆転、Read 中の割り込み Notify 処理 |
| **パケット欠落（Drop / Blackhole）** | Write コマンドの無視（特定 subCmd 指定可）、Notify 間引き、Read/Notify 全停止 | `drop_rate`, `match_cmd_id`, `blackhole: true` | `PIXELS_0`/`PIXELS_1` 分割欠落、ボタン `UP` 欠落、`4500ms` タイムアウト検知 |
| **ペイロード破損・境界値異常** | Characteristic 応答や Notify バイト列を送信直前に改変 | `truncate_len` (0B, 4B, 19B), `oversize_len` (24B), `bitflip_rate`, `data_format_override`, `nan_float` | パーサーおよび `onNotify()` の境界チェック漏れ（`RangeError` 等） |
| **ATT プロトコルエラー** | Bumble の `ATT_Error` 例外を送出 | `att_error_code` (`0x02` Read Not Permitted, `0x05` Insufficient Auth, `0x0E` Unlikely Error) | Read/Write Promise reject 時の切断・エラー回復経路 |
| **HCI 強制切断・フラッピング** | 接続直後・コマンド N 回目・ランダム間隔で `connection.disconnect(reason)` | `after_requests`, `disconnect_reason` (`0x13` Remote User, `0x08` Connection Timeout) | `_onConnect()` 中断時・通常運用時のタイマー/リスナーリーク有無 |

---

## 7. 重点検証シナリオ（現行コードの既知リスクとの対応）

現行の `microbit-more.js` / `ble-web.js` の構造分析から特定されている6つのリスクを、初期シナリオ `S1`〜`S6` として定義する。

| ID | 検証シナリオ名 | 注入する通信異常 | 現行コードで確認されている懸念ポイント（観察対象） |
|---|---|---|---|
| **S1** | **コマンド送信とポーリングの GATT 競合** | `conn_interval` を 120ms に拡大した状態で、Scratch 側からサーボ・LED コマンドを 30ms ごとに連続送信 | `sendCommand()` が `this._ble.write()` の完了を待たず `setTimeout(30ms)` で resolve するため、`updateState()` / `updateMotion()` の Read と重なり Chrome で `GATT operation already in progress` が発生する |
| **S2** | **1秒超 Read 遅延時のロック破壊・未捕捉例外** | `STATE_CH` / `MOTION_CH` の Read に 1200ms スパイクまたは `ATT_Error` を注入 | `bleBusyTimeoutID`（1000ms）が `bleBusy = false` に強制解除した直後に別 Read/Write が走り競合する。また `updateState()` / `updateMotion()` に `.catch()` がなくエラー時にハングする |
| **S3** | **短絡 Notify パケットによるクラッシュ** | `ACTION_EVENT_CH` / `PIN_EVENT_CH` で `19B` 以下（例: 5B, 19B）の Notify を送信 | `onNotify()` が `byteLength >= 20` を検査せず `dataView.getUint8(19)` を読むため `RangeError` が発生する |
| **S4** | **`DATA_TEXT` 末尾フォーマット ID 混入** | `MESSAGE_CH` に `[8..18]` 埋めた 11文字テキスト + `[19]=0x14` を送信 | `microbit-more.js` の `DATA_TEXT` 分岐が `data.slice(8, 20)` としており、末尾の `0x14` までテキストへデコードしてしまうバグの再現・修正確認 |
| **S5** | **分割コマンド（`displayPixels`）の欠落・割り込み** | `PIXELS_0` を通し `PIXELS_1` だけドロップ、または両者間に Read を割り込ませる | 5x5 LED 表示のティアリング（上半分のみ更新）と、リトライ・キュー順序の妥当性確認 |
| **S6** | **通信途絶・HCI 切断後の再接続健全性** | `_onConnect()` 途中切断、および接続後 4500ms 以上のブラックホール無応答 | `BLETimeout (4500ms)` 発火、`_timeoutID` / `updater` / `bleBusy` の初期化漏れによる再接続不能がないか確認 |

---

## 8. ブラウザ側計測フックと突合解析ワークフロー

### 8.1 ブラウザ側軽量ラッパー（`debug-transport.js`）
`MicrobitMore` の `scanBLE()` / `scanSerial()` で生成した `this._ble` を、`?mbitMoreDebug=1` クエリまたは `window.__MBIT_MORE_DEBUG__` が有効な場合のみラップする。

- **記録項目（リングバッファ最大 2,000 件）**:
  - `ts` (`performance.now()`), `op` (`read` / `write` / `notify` / `startNotifications` / `disconnect`), `ch`, `rttMs`, `payloadHex`, `bleBusyAtStart`, `inFlightCount`（`> 1` でクライアント側並列競合を即時フラグ）, `error`
- **Console API (`window.__MBIT_MORE_DEBUG__`)**:
  - `getSummary()`: GATT 操作回数、平均/P95/最大 RTT、並列競合回数、エラー件数を表示
  - `exportTrace()`: 計測ログを JSON としてクリップボード/ファイル出力

### 8.2 標準デバッグ手順（Mode 2）

```mermaid
sequenceDiagram
    autonumber
    participant Dev as 開発者
    participant Sim as Bumble Server (予備 V2)
    participant Chrome as Chrome + Xcratch / Local GUI
    participant WS as Wireshark

    Dev->>Sim: 1. 予備 V2 を USB 接続し python -m mbit_blesim --auto-port --scenario gatt_contention 起動
    Sim-->>Dev: Advertising 開始 ("BBC micro:bit [dbg]") + btsnoop 記録開始
    Dev->>Chrome: 2. デバッグモード (?extension=...&mbitMoreDebug=1) で拡張ロード・スキャン接続
    Chrome->>Sim: 3. WebBLE 接続 → COMMAND_CH Read → ポーリング・コマンド実行
    Dev->>Sim: 4. Control API / CLI でスパイク遅延や短絡 Notify を動的投入
    Sim-->>Chrome: 遅延応答 / 異常パケット / 切断送出
    Dev->>WS: 5. logs/session.btsnoop と Chrome exportTrace() を時刻突合して原因特定
```

1. **準備**: 予備 micro:bit V2 を Mac に USB 接続する（MakeCode 本番用 micro:bit は接続しないか電源を切っておく）。
2. **シミュレータ起動**:
   - `python -m mbit_blesim --auto-port --hw v2 --scenario scenarios/normal.json --snoop logs/session.btsnoop`
3. **ブラウザから接続**:
   - `docs/debugging-ja.md` の手順（VS Code + Xcratch または `npm run start:local`）でエディタを開き、`?mbitMoreDebug=1` 付きで「BBC micro:bit [dbg]」へ Web Bluetooth 接続する。
4. **異常注入と突合解析**:
   - 対向実行中に Control API で遅延スパイクや `malformed_packets` を投入し、Chrome 側の挙動（ブロック停止、例外、切断）を観察する。
   - `logs/session.btsnoop` を Wireshark で開き、`btatt` フィルタで ATT オペコードのタイムスタンプデルタ（HCI/無線側の真の遅延）を確認し、`window.__MBIT_MORE_DEBUG__.exportTrace()`（JS 側の遅延・`bleBusy` 状態）と突合する。

### 8.3 補足: USB Serial 経路および CI 自動テストとの役割分担
- **USB Serial (`serial-web.js` / `MbitMoreSerial.cpp`)**: Bumble は BLE 専用であるため、`ChValueTransformer` の 1byte 細切れチャンク・複数フレーム結合・偽 `SFD (0xFF)` 混入・チェックサム破損の検証は、JS 側の Jest `TransformStream` ハーネスで補完する。
- **CI 自動回帰テスト**: Mode 2 は実機（予備 V2）を要するため開発者ローカルの標準検証とし、CI（GitHub Actions 等）では同一の `mbit_blesim`（`device_model.py` + `fault_injector.py` + `gatt_server.py`）を Bumble `LocalLink` に接続した `pytest` スイートを実行して仕様退行を防ぐ。

---

## 9. 段階的実装ロードマップ

| Phase | 実装内容 | 完了条件（Definition of Done） |
|---|---|---|
| **Phase 1** | **HCI 疎通＆最小サーバー**<br>`tools/ble-debug/zephyr/`（`prj.conf`, `bbc_microbit_v2.overlay`, `.hex` 生成）と最小 `gatt_server.py` | 予備 micro:bit V2 経由で Chrome WebBLE のスキャン画面に `BBC micro:bit [dbg]` が表示され、接続・切断と `.btsnoop` 保存ができること |
| **Phase 2** | **仮想デバイス完全実装＆自己テスト**<br>`protocol.py`, `device_model.py`, 全9 Characteristics, `tests/` (`LocalLink`) | Scratch 上の全ブロック（センサー読み取り、LED、ピン入出力、PWM/サーボ、トーン、送受信データ）が実機同様に動作し、`pytest` がパスすること |
| **Phase 3** | **Chaos Engine・制御 API・シナリオ S1〜S6**<br>`fault_injector.py`, `control_api.py`, `scenarios/*.json` | シナリオ S1〜S6 を実行し、現行コードの既知問題（GATT 競合・1000ms ロック破壊・短絡 `RangeError`・`DATA_TEXT` 末尾混入）を再現確認できること |
| **Phase 4** | **ブラウザ側計測フック＆ベースライン取得**<br>`src/vm/extensions/block/debug/debug-transport.js` | アーキテクチャ改善前の現行実装について、RTT・競合発生率・復旧挙動のベースライン数値を取得・記録できること（**ここから本体アーキテクチャ改善へ移行**） |
| **Phase 5** | **将来拡張（HIL 自動試験）**<br>Bumble Central による `pxt-mbit-more-v2` 実機テストランナー | 予備 micro:bit V2 から実機 micro:bit へ接続し、コマンド連打・異常パケット耐性を自動検証できること |
