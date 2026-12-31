# projector：把畫面投影在地面上

設計與理由見 [ADR-0040](../../docs/adr/ADR-0040-floor-projector.md)，協定見 [protocol/README](../../protocol/README.md#把畫面投影在地面上2026-12-30不升版號)。

**目前狀態：接進 [duckd](../duckd/README.md#地面投影--projector預設關) 了，預設關；沒有上過 Pi，鴨子還不會投影。**

| 部分 | 驗證層級 |
|---|---|
| 卡片、圖片、測試圖、方向與梯形 | 單元測試＋預覽圖；地面的樣子是**模擬** |
| 狀態機（暖機、停留、上限、失敗、關掉） | 單元測試（mock 的畫面、HDMI 與電源） |
| 畫面記憶體 `/dev/fb0`、HDMI 偵測 | 用一般檔案與假的 ioctl 測過，包含暖機中才出現；**沒有在 Pi 上跑過**。沒接 HDMI 時 Pi 上沒有 `/dev/fb0`（ADR-0040 §4.1） |
| 紅外線開關投影機（預設不用） | 單元測試：假的發射器與 ioctl。**沒有接過發射器**，遙控碼是網路上查的，沒有用使用者的投影機試過 |
| 切投影機的供電 | 還沒寫 |

## 預覽

模擬照到地上的樣子，幾何是估計值：

![地面模擬](docs/img/floor-sim.png)

卡片與測試圖：

![卡片](docs/img/cards.png)

送到 HDMI 的畫面：

![HDMI](docs/img/hdmi.png)

## 執行

```bash
pip install -r requirements-dev.txt
python -m pytest -q tests
python -m duck_projector.preview --out docs/img   # 重新產生預覽圖
```

需要中文字型：依序找 Noto Sans CJK、文泉驛、macOS 內建的字型，也可以用 `DUCK_PROJECTOR_FONT` 指定。找不到時 `show` 會回 `font_missing`，不用缺字的字型硬畫；要畫字的測試會略過。

## 畫不出來的字

字型沒有的字會畫成同一個「缺字方框」。每個字都畫出來和它比對，一樣就拒收（`unsupported_char`），不刪字、不畫方框。

- 看不見的字元（組合 emoji 的連接符等）與畫出來是空白的字也拒收；空格與換行照收。
- 這個字型比對不出方框時，當成沒有字型（`font_missing`），不用猜的。
- 試過 macOS 的字型；Pi 上的 Noto Sans CJK **還沒試過**。

## 檔案

| 檔案 | 內容 |
|---|---|
| `content.py` | 檢查 `show` 的參數；錯誤只帶代號與欄位，不帶內容 |
| `render.py`、`icons.py` | 畫三種內容與 8 個圖示 |
| `warp.py` | 方向、縮放、位移、梯形 |
| `output.py` | `SysfsHdmi`、`FbScreen` 與 `MockHdmi`、`MockScreen` |
| `power.py` | 電源的介面、`NoPower`、`MockPower` |
| `ir.py` | 紅外線：遙控碼、NEC 編碼、`LircSender`（`/dev/lirc*`）、`MockSender`、`IrPower` |
| `stage.py` | 畫圖加送出；`ProcessStage` 在子行程做，只有投影時存在 |
| `controller.py` | `Projector`：狀態機、`hello` 與 `state` 的內容、事件 |
| `settings.py` | 設定值、預設與範圍 |
| `floor_sim.py`、`preview.py` | 地面模擬與預覽圖 |

## 使用這個模組時要知道的

- `Projector` 的方法要都在同一個專用執行緒叫，不能放在 50 Hz 迴圈：關掉時會等子行程，最久約 10 秒。`step()` 每 0.1～0.5 秒叫一次。
- 子行程自己結束、被砍掉，或 duckd 整個被強制結束，畫面都會變黑（單元測試，畫面是檔案）。投影機的**電源**不在這個保證裡：duckd 被強制結束時不會有人去關它。
- 每個接受的 `show` 剛好回報一次 `show_result`。讀回的是畫面記憶體，**不是地上的光**。
- 內容只在記憶體。log 只有種類、大小、秒數與代號。

## 自訂的數字

沒有量過，都是起始值：畫一張最多等 15 秒、HDMI 連續 2 秒沒有裝置才算斷線（在 `controller.py`）；結束時最多等 10 秒送完關機鍵（在 `ir.py`）。兩個遙控鍵隔 1.5 秒是別人實測的值。其他都是設定，見 ADR-0040 §7。
