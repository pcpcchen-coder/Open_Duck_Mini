> [繁體中文](f-projector.md) | [English](f-projector.en.md)

# 協定提案（F 線）：`show`、`show_off`——把畫面投影在地面上

狀態：**提案，兩端都還沒實作，schema 還沒改**。日期：2026-12-30。設計與理由見 [ADR-0040](../../docs/adr/ADR-0040-floor-projector.md)。

照[版本規則](../README.md#版本規則什麼時候可以不升版號2026-12-21-寫明)只新增，`protocol_version` 維持 `"0.1"`。

## 1. `hello.projector`（鴨子，可省略）

```json
{"status": "degraded", "reason": "light on the floor cannot be read back", "kinds": ["card", "image", "test"],
 "icons": ["info", "check"], "card": {"title_chars": 16, "lines": 4, "line_chars": 24}}
```

- 有帶，代表認得 `show` 而且設定頁的功能開著。Nous **只送給帶了它的鴨子**。開關改變時重送 `hello`。
- `status` 的意思和 `capabilities` 的一項相同；模擬的畫面或電源是 `mock`。
- `icons` 是可以用的圖示名稱，`card` 是字數上限。以鴨子回報的為準，Nous 不寫死。

## 2. 指令

### `show`

`params` 是封閉物件，依 `kind` 三選一：

| `kind` | 其他欄位 |
|---|---|
| `card` | `title`、`lines`（字串陣列）至少一個；`icon` 可省略 |
| `image` | `jpeg_b64`，最多 44,000 bytes（base64 後 58,668 字元），和 `photo` 相同 |
| `test` | 沒有 |

```json
{"type": "command", "action": "show", "request_id": "r_0123456789", "ttl_ms": 5000,
 "params": {"kind": "card", "title": "晚餐", "lines": ["六點半", "記得洗手"], "icon": "info"}}
```

- 停留多久、方向、亮底暗底都是鴨子的設定，**不在指令裡**：設定對所有內容都一樣。
- 整則訊息要放得進一框 64 KiB，超過會斷掉整條連線。圖片由 Nous 先縮好再送。
- 投影中再送 `show`，直接換畫面。

### `show_off`

沒有參數。已經關著也回 `accepted`。

## 3. `ack`

- `show` 的 `accepted` 只代表**開始做**，帶 `applied.expect_s`：最多幾秒內會有結果（含暖機）。
- 拒絕時：

| `reason` | `cause` | 意思 |
|---|---|---|
| `unsupported` | `projector_disabled` | 設定頁的功能關著 |
| `unsupported` | `projector_closed` | duckd 正在結束 |
| `hardware_fault` | `hdmi_disconnected` | HDMI 沒有偵測到裝置 |
| `hardware_fault` | `hdmi_unknown` | 讀不到 HDMI 狀態 |
| `hardware_fault` | `screen_unavailable` | 畫面輸出打不開 |
| `invalid` | `too_long` | 字數超過 `hello.projector.card` |
| `invalid` | `unknown_icon` | 沒有這個圖示 |
| `invalid` | `bad_image` | 圖片解不開 |

`cause` 是開放的字串：不認得的就說「投影不了，原因不明」。

## 4. 事件（鴨子 → Nous）

事件清單新增兩個名稱。只在 Nous 送過 `show` 時才送；從設定頁投的測試圖不送。

**`show_result`**：每個被接受的 `show` **剛好一則**，帶同一個 `request_id`。

```json
{"type": "event", "event": "show_result", "event_id": "e_1", "request_id": "r_0123456789",
 "data": {"ok": true, "kind": "card", "mock": false, "hdmi": "connected", "power": "unknown"}}
```

`ok: true` 代表畫面記憶體的內容核對過了，而且 HDMI 仍然有裝置。`ok: false` 時 `reason` 是：`superseded`（還沒顯示就被新的取代）、`cancelled`（還沒顯示就被叫關）、`power_failed`、`render_failed`、`screen_write_failed`、`hdmi_disconnected`、`timeout`。

**`show_ended`**：投影關掉時一則，`request_id` 是最後顯示的那一個。`reason` 是 `hold`（停留時間到）、`requested`（Nous 叫關）、`local`（設定頁關的）、`max_on`、`hdmi_disconnected`、`disabled`、`screen_failed`、`shutdown`。電源關不掉時帶 `data.power_off_failed: true`。

斷線時不補送事件，重連後看 `state.projector`。

## 5. `state.projector`（可省略）

```json
{"ready": false, "reason": "hdmi_disconnected", "on": false, "kind": null, "hdmi": "disconnected", "power": "unknown", "mock": false}
```

- `ready`：現在能不能投。`false` 時必帶 `reason`，值和 `ack` 的 `cause` 相同。只供 Nous 說明原因；使用者要求時照樣送 `show`，以 `ack` 為準。
- `on`：鴨子這邊有沒有在投影，包含暖機。`kind`：正在顯示哪一種，沒有就是 `null`。
- `hdmi`：`connected`、`disconnected`、`unknown`。
- `power`：`on`、`off`、`unknown`。鴨子不管電源，或讀不到時，是 `unknown`。

## 6. 給 B 線的工具介面

Nous 端另外一個旗標，預設關。名稱沿用現有工具的格式。

| 工具 | effect | 參數 |
|---|---|---|
| `app.duck.show` | reversible_write | `kind`、`title`、`lines`、`icon`；圖片由程式放進去，**不讓模型自己寫 base64** |
| `app.duck.show_off` | reversible_write | 沒有 |

| 狀態 | 什麼時候 |
|---|---|
| `confirmed` | `show`：收到 `show_result` 的 `ok: true`。`show_off`：`state.projector.on` 變成 `false`，或收到 `show_ended`。`data` 要註明「畫面已送出，光有沒有照到地上不知道」 |
| `refused` | `ack` 是 `rejected`，或鴨子沒帶 `hello.projector` |
| `failed` | `show_result` 的 `ok: false` |
| `unknown` | 沒等到 `ack`，或 `ack` 之後 `expect_s` 加 5 秒沒有結果 |

- `mock: true` 時要說是模擬。
- **可以說**「我把畫面送到投影機了」，**不能說**「已經照在地上了」。
- 圖片從哪裡來（使用者給的、產生的、鴨子拍的）由 B 線決定。鴨子拍的照片有自己的規則（ADR-0039），不能因為多了這條路就放寬。

## 7. 隱私

- 兩端都不把 `title`、`lines`、`jpeg_b64` 寫進檔案、log 或 trace，只記種類、大小、秒數。
- 格式驗證失敗只能記欄位名稱與規則，**不能帶欄位的值**，兩端都要有測試。

## 8. 舊的一端

- 舊的 Nous 忽略 `hello.projector` 和 `state.projector`，不會送指令，所以也收不到兩個新事件。
- 舊的 duckd 對兩個指令回 `rejected`、`invalid`，不會動。
- 沒有放進 `capabilities`：那裡的項目名稱是封閉的，多一項會讓舊的 Nous 丟掉整則 `hello`。
- 安全判斷不讀這些欄位。
