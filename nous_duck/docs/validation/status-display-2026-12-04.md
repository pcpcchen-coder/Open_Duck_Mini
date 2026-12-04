# 狀態小螢幕（duck-status-display）驗證紀錄 — 2026-12-04

- 分支：`claude/status-oled-cd3863`（從 v2 `d0fbe45` 開出）
- **驗證層級：單元測試＋離線渲染**。螢幕還沒買：**沒有接過實體螢幕、沒有部署到 Pi、沒有在 I2C 上量過任何東西**。
- 設計：[ADR-0025](../adr/ADR-0025-status-display.md)；程式：[`robot/status_display/`](../../robot/status_display/README.md)；硬體：[`hardware/status_display/`](../../hardware/status_display/README.md)

## 1. 指令與環境

Mac（Apple Silicon），uv 建的 Python 3.11.17 venv，依 `robot/status_display/requirements-dev.txt`（luma.oled 3.14.0、luma.core 2.5.1、Pillow 11.3.0、smbus2 0.5.0、cbor2 6.3.0、pytest 9.2.0）：

```bash
cd nous_duck/robot/status_display
python -m pytest tests -v
python -m duck_status_display --sheet images/pages.png
```

設定頁（加了「狀態螢幕」區）：`cd nous_duck/robot/settings && python -m pytest tests -v`（同一個 Python 3.11，`requirements-dev.txt`＋duckd 的）。

## 2. 結果

- `robot/status_display`：**68 passed**。
- `robot/settings`：**224 passed**（schema 102 項、90 項可設定；新區塊排在「眼睛」與「隱私」之間）。無頭瀏覽器檢查（`tests/web/check_settings.cjs`）只改了分區清單的預期值，**本機沒有跑**，交給 CI。

測試涵蓋（mock＝假的 smbus2 匯流排，luma.oled 是真的）：

| 項目 | 測試 | 結果 |
|---|---|---|
| 每筆 I2C ≤ 32 資料位元組、每筆間隔 ≥ 2 ms | `test_output.py` | SH1106 一張 40 筆、SSD1306 一張 33 筆，資料共 1024 位元組 |
| 畫面沒變不送、對比沒變不送 | `test_output.py` | 同一張圖第二次 0 筆 |
| 熄屏只送一筆 `0xAE`，之後不再送 | `test_output.py`、`test_service.py` | ✓ |
| 走路（preparing → reclaiming）期間 50 秒 0 筆；結束後重畫並送 `0xAF` | `test_service.py` | ✓ |
| 服務在走路中啟動：30 秒內完全不碰匯流排（連初始化都不做） | `test_service.py` | ✓ |
| 畫面最多每 2 秒一張（每頁停 3 秒、跑 60 秒） | `test_service.py` | 只有第一次初始化時 luma 先送一張全黑、緊接著第一張畫面 |
| 螢幕沒接：退避 5、10、20、40、60、60…秒，只送位址探測，警告 log 只有 1 行；設定頁看得到原因 | `test_output.py`、`test_service.py` | ✓ |
| `/dev/i2c-3` 不存在時寫明「config.txt 還沒開這條 I2C？」 | `test_output.py` | ✓ |
| 門檻和 `duckd/limits.py`、`servo_console/controller.py` 一致 | `test_model.py` | 6.6／6.0 V、55／65 °C |
| 沒有讀值時不顯示數字、寫原因 | `test_model.py` | 頭沒出力、duckd 連不上、走路交接中、借給控制台、頭正在放下 |
| 每一行只會是固定字串或「固定字串＋數字／IP」 | `test_model.py` | 對話文字、未知故障名稱都畫不出來（變成「不知道」「其他故障」） |
| 每個字都在字型子集裡、每行 ≤ 120 px | `test_glyphs.py` | 223 字（含 95 個 ASCII） |
| 防烙印位移 ±2 px 不切到字 | `test_scheduler.py` | 每個位移量亮點數相同 |
| 夜間、閒置、插播、走路的優先順序 | `test_scheduler.py` | ✓ |
| 部署腳本不改 /boot、不重開機、不跑 i2cdetect、服務檔有隔離設定 | `test_deploy.py` | ✓ |
| 設定預設值和 schema 一致、讀得到設定檔、回報給設定頁 | `test_settings.py` | ✓ |
| README 的畫面圖和程式產生的一樣 | `test_offline.py` | ✓ |

## 3. 數字怎麼算的（`tests/test_bus_budget.py`）

用 [BNO055 i2c-gpio 紀錄](bno055-i2c-2026-11-28.md) §2 的實測：讀 1 個位元組 0.36～0.38 ms、8 個位元組 0.91～0.95 ms。兩點連線：每位元 8.9 µs（約 112 kbit/s）、每筆固定約 0.05 ms。每個位元組算 9 位元（含 ACK）。

| 項目 | 估計 |
|---|---|
| 一筆 32 位元組（位址＋控制＋32） | 2.8 ms |
| SH1106 一張（8 ×（3 位元組指令＋4 × 32 位元組）） | 92 ms |
| SSD1306 一張（6 位元組指令＋32 × 32 位元組） | 89 ms |
| luma 自己管理匯流排時一張一筆（1024 位元組） | 82 ms（不用這種，IMU 要等這麼久） |
| 最多每 2 秒一張：平均每秒占匯流排 | 46 ms（約一顆核心的 4.6 %，i2c-gpio 在核心裡忙等） |
| 1.3 吋 128×64 的像素 | 0.23 mm（顯示區 29.42 mm ÷ 128，常見規格） |
| 16 px 字高、一臂距離（60 cm）的視角 | 3.7 mm、約 21 角分 |
| 接法 S 上拉並聯（1.8 k ∥ 4.7～10 k） | 1.3～1.5 k，SDA 拉低時約 2.5 mA |

這些是**估計**：實際的 i2c-gpio 時序、IMU 被延後多少，要接上螢幕後用邏輯分析儀或在步態 host 記錄 IMU 讀取時間才知道。

## 4. 沒有驗證的

- 實體螢幕：晶片是 SH1106 還是 SSD1306、測試畫面、字在一臂距離看不看得清楚、亮度 40 % 夠不夠。
- Pi 上：部署腳本沒跑過；systemd 的 `DevicePolicy=closed`＋`DeviceAllow` 擋不擋得到 `/dev/i2c-N` 的權限沒驗證；`/dev/vchiq`、`get_throttled` 的 sysfs 在這片 Pi 上哪一個讀得到沒驗證。
- 和 IMU 共用匯流排時的實際影響（§3 都是推算）。
- 無頭瀏覽器檢查本機沒跑。
