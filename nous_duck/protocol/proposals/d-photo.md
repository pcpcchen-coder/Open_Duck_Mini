> [繁體中文](d-photo.md) | [English](d-photo.en.md)

# 協定提案（D 線）：`photo`——使用者叫鴨子看東西時拍一張

狀態：**提案**，沒有改 schema，兩端都沒有實作。日期：2026-12-26。提出者：D 線（鴨子端感知）。
決策與隱私見 [ADR-0039](../../docs/adr/ADR-0039-look-and-tell-photo.md)。**照片可以去哪裡還沒決定**，決定之前不能啟用。

## 1. 為什麼要改協定

[協定 README](../README.md) 現在寫「語音與影像不走 duck-link 的 JSON 訊息」。這份提案替一種情況開例外：使用者在喚醒詞開始的對話裡開口要求的**單張**照片。語音、影片與連續畫面照舊不走 duck-link。

## 2. 新增的東西

照[版本規則](../README.md#版本規則什麼時候可以不升版號2026-12-21-寫明)只新增，`protocol_version` 維持 `"0.1"`。

### 2.1 `hello.photo: true`（鴨子，可省略）

這隻鴨子收得下 `photo` 指令，而且功能開關是開的。Nous **只送給帶了它的鴨子**；沒帶時 Nous 不提供看東西的工具。

### 2.2 指令 `photo`（Nous → 鴨子）

```json
{"type": "command", "action": "photo", "request_id": "r_0123456789", "ttl_ms": 5000, "params": {"want": "photo"}}
```

| `want` | 意思 |
|---|---|
| `open` | 只打開鏡頭 |
| `photo` | 拍一張新的；鏡頭沒開就先開 |
| `close` | 關鏡頭 |

- `ack` 立刻回，只代表**收下請求**，不代表拍到了。不等拍照，是因為要等好幾秒。
- 不是喚醒詞開始的對話：`rejected`、`not_present`。
- 上一個請求還沒有結果：`rejected`、`not_allowed`，加 `cause: photo_pending`（`busy_mission` 不適用）。
- `close` 只有 `ack`，沒有後面的 `photo` 訊息。

### 2.3 新的訊息類型 `photo`（鴨子 → Nous）

`open` 與 `photo` 被接受之後，**最多一則**：

```json
{"type": "photo", "request_id": "r_0123456789", "want": "photo", "ok": true, "mock": false,
 "jpeg_b64": "…", "width": 640, "height": 360, "age_s": 0.05, "luma": 141.2, "chroma": 23.4}
```

```json
{"type": "photo", "request_id": "r_0123456789", "want": "photo", "ok": false, "mock": false, "reason": "eyes_down"}
```

| 欄位 | 意思 |
|---|---|
| `jpeg_b64` | 左眼一張 JPEG，最多 44,000 bytes（base64 後 58,668 字元）。`want: photo` 而且 `ok: true` 時必填，其他時候不能帶 |
| `age_s` | 從曝光到交給 duckd 的秒數，不跨機器比時間 |
| `luma`、`chroma` | 整張的平均亮度與平均色差（0～255）。用來說「太暗」或「看不出顏色」 |
| `reason` | `ok: false` 時必填：`privacy`、`busy`、`mission`、`eyes_down`、`ring_not_shown`、`no_camera`、`timeout`、`too_large`、`internal` |

`want: open` 的 `ok: true` 代表鏡頭開著，**而且青色環已經亮了**，這時才能說「打開了」。

## 3. 為什麼不放在 `ack` 或 `event` 裡

兩個地方都會把照片留下來：

- duckd 會記住最近的 `ack`，重複的 `request_id` 就回同一則。照片放進去就會一直留在記憶體，還會重送。
- Nous 的 hub 會把 `event` 交給所有監聽者，並記下看過的事件。

獨立的類型可以只交給提出請求的那一方，用完就丟。兩端對 `photo` 訊息都要做到：

- 不寫檔、不進 log 與 trace、不進診斷用的觀察紀錄。
- **格式驗證失敗時，錯誤訊息不能帶內容。** 有些驗證工具會把整個欄位印出來。
- 斷線時丟掉，不補送。

## 4. 確認的語意

| 情況 | 工具結果 |
|---|---|
| 收到 `ok: true` | `confirmed` |
| 收到 `ok: false` | `refused`，說出原因 |
| `ack` 之後 12 秒沒有 `photo` 訊息 | `unknown`，說「沒有收到畫面」，**不能讓模型猜** |

鴨子端最多 8 秒會有結果，多留 4 秒給傳輸。

## 5. 舊的一端會怎樣

- 舊的 Nous：不會送 `photo` 指令，所以也收不到 `photo` 訊息。`hello.photo` 會被忽略。
- 舊的鴨子：`hello` 沒有 `photo`，Nous 不會送。萬一送了，duckd 驗不過會回 `rejected`、`invalid`。
- 安全判斷不讀任何新欄位。

## 6. 鴨子裡面：duckd 與鏡頭服務

不屬於 duck-link，寫在這裡給 A 線對。鏡頭服務那一半已經寫好（[`photo.py`](../../robot/perception/duck_perception/photo.py)，單元測試）。

**duckd 的 `status` 多一個 `photo`**；沒有對話或功能關著時不帶：

```json
{"photo": {"session": "ph_7f3a", "req": 3, "want": "photo", "expires_in_s": 4.2}}
```

- `session`：一段對話一個，英數、`_`、`-`，最長 64 字。
- `req`：每收下一個 `open` 或 `photo` 加 1，從 1 開始。同一個號碼鏡頭服務只做一次。
- `expires_in_s`：duckd 在對話期間持續更新，只要大於 0。**對話結束或收到 `close` 就拿掉整個 `photo`**，鏡頭會立刻關。之後同一段對話再開口，要用新的 `session` 或更大的 `req`。
- 判斷對話可以用現有的 `core.local_conversation()`。它有 30 秒的尾巴，對話一結束就要關的話，要另外看 `presence`。

**結果送到同一個插座**：

```json
{"cmd": "photo-result", "session": "ph_7f3a", "req": 3, "want": "photo", "ok": true, "mock": false, "jpeg_b64": "…"}
```

- 欄位和 §2.3 相同，另外有 `quality`（JPEG 品質，不用往外送）。duckd 用 `session`＋`req` 找回 `request_id`。
- duckd 收下就回 `{"ok": true}`，要在 0.5 秒內。對不上的回 `ok: false`，照片丟掉。
- duckd 自己也要有逾時（建議 9 秒）：鏡頭服務沒在跑時，不會有任何回覆，duckd 要補一則 `ok: false`、`timeout`。

## 7. 請各線確認

1. **A 線**：§6 可不可行；一框約 59 KB 會不會影響心跳與控制迴圈；要一框一張還是分段（取捨見 [ADR-0039 §4.2](../../docs/adr/ADR-0039-look-and-tell-photo.md#42-大小)）。
2. **B 線**：新的訊息類型可不可行；§3 列的紀錄位置還有沒有漏；12 秒夠不夠。
3. 同意之後才改 `schemas/`、加合法與不合法的例子，再動兩端。
