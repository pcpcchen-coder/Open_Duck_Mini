> [繁體中文](d-photo.md) | [English](d-photo.en.md)

# 協定提案（D 線）：`photo`——使用者叫鴨子看東西時拍一張

狀態：**已照 A、B 線的審查寫進 schema**（欄位、原因與時限以[協定 README](../README.md#對話裡拍一張2026-12-26不升版號)為準，這裡留設計理由與鴨子內部介面）；兩端都寫好了，預設關；兩端真的行程在 Mac 上對接；鏡頭畫面、身體、青色環與看圖後端都是 mock（[2026-12-26 紀錄](../../docs/validation/photo-e2e-mac-2026-12-26.md)）。沒上 Pi，沒開過真的鏡頭，真的雲端只送過一張合成圖，沒試過語音，現在還不能用。日期：2026-12-26。提出者：D 線（鴨子端感知）。
決策與隱私見 [ADR-0039](../../docs/adr/ADR-0039-look-and-tell-photo.md)。使用者 2026-12-26 決定：這種照片可以送給對話用的雲端模型看。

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
- 其他拒絕用 `not_allowed` 加 `cause`：`photo_pending`、`photo_limit`、`conversation_too_long`（2026-12-28 起 duckd 不再送）。用說的移動、導航、委託單進行中或履帶在走時也會拒絕。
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
| `reason` | `ok: false` 時必填：`privacy`、`busy`、`mission`、`eyes_down`、`ring_not_shown`、`no_camera`、`timeout`、`too_large`、`cancelled`、`moving`、`internal` |

`want: open` 的 `ok: true` 代表鏡頭開著，**而且青色環已經亮了**，這時才能說「打開了」。

## 3. 為什麼不放在 `ack` 或 `event` 裡

兩個地方都會把照片留下來：

- duckd 會記住最近的 `ack`，重複的 `request_id` 就回同一則。照片放進去就會一直留在記憶體，還會重送。
- Nous 的 hub 會把 `event` 交給所有監聽者，並記下看過的事件。

獨立的類型可以只交給提出請求的那一方，用完就丟。兩端對 `photo` 訊息都要做到：

- 不寫檔、不進 log 與 trace、不進診斷用的觀察紀錄。
- **格式驗證失敗時，錯誤訊息不能帶內容。** A 線試過：`jpeg_b64` 太長時，錯誤訊息前 160 字就是照片資料。只記欄位名稱與規則，兩端各有測試。
- 斷線時丟掉，不補送。

容易漏掉的地方（B 線查的）：

| 地方 | 要求 |
|---|---|
| Nous 的 `nous.log`「收到交辦」前 40 字 | 不能有照片；B 線說 AIOS #191 已把鴨子通話改成只記字數 |
| 雲端失敗時的上游錯誤訊息 | 只回錯誤種類，不帶原文 |
| 逐字稿：會送到鴨子終端頁面，留在記憶體到通話結束，之後的交辦會附最近 8 則給雲端模型 | 只能有文字描述 |
| 工具結果，以及交辦中暫存的輸出 | 只能有文字 |
| Python 的 `JSONDecodeError.doc`、jsonschema 的 `ValidationError`、未攔截的例外進 journal | 攔下來，只記種類與欄位名稱 |

**程式做不到的部分**：當機報告與記憶體置換檔可能留下照片內容，兩端都無法保證沒有。

## 4. 確認的語意

| 情況 | 工具結果 |
|---|---|
| 收到 `ok: true` | `confirmed`；`mock: true` 時說是模擬畫面 |
| `ok: false`，原因是 `timeout`、`too_large`、`internal` | `failed`（試了沒成功） |
| `ok: false`，其他原因（含 `cancelled`、`moving`） | `refused`，說出原因 |
| 從收到 `ack` 起算 15 秒沒有 `photo` 訊息 | `unknown`，說「沒有收到畫面」，**不能讓模型猜** |

duckd 最多 12 秒會有結果（等頭停穩 3 秒、拍照 8 秒，再留 1 秒），多留 3 秒給傳輸。逾時後 Nous 補送 `close`，晚到的照片丟掉。約 59 KB 的實際傳輸時間沒量過。

使用者的話怎麼對應：「打開鏡頭」送 `open`，成功才說打開了；「你看到什麼」送 `photo`。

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
- 判斷對話用 `core.local_conversation()`，另外看 `presence`：它有 30 秒的尾巴，尾巴期間不准拍。對話結束或斷線就立刻拿掉 `photo`。
- **頭停穩由 duckd 負責**：頭停穩後才放進 `status`，到有結果之前頭不動；等超過 3 秒就照拍。

**結果送到同一個插座**：

```json
{"cmd": "photo-result", "session": "ph_7f3a", "req": 3, "want": "photo", "ok": true, "mock": false, "jpeg_b64": "…"}
```

- 欄位和 §2.3 相同，另外有 `quality`（JPEG 品質，不用往外送）。duckd 用 `session`＋`req` 找回 `request_id`。
- duckd 收下就回 `{"ok": true}`，要在 2 秒內（鏡頭服務的 `DELIVER_TIMEOUT_S`）。duckd 用自己的小鎖收，不等控制迴圈的主鎖。對不上的回 `ok: false`，照片丟掉。
- duckd 自己也要有逾時（12 秒）：鏡頭服務沒在跑時，不會有任何回覆，duckd 要補一則 `ok: false`、`timeout`。

**鏡頭服務每 2 秒報一次「可以拍照」**，送到同一個插座（兩邊都照這個格式寫好）：

```json
{"cmd": "photo-ready", "ready": true, "mock": false}
```

```json
{"cmd": "photo-ready", "ready": false, "mock": false, "reason": "privacy"}
```

- 只有加了 `--photo` 才送。`reason` 是 `privacy`、`busy`、`no_camera` 其中一個。
- `ready: true` 只代表服務在、設定准、鏡頭插著。眼睛與青色環要開了鏡頭才查得到，不在這裡報；導航任務 duckd 自己知道，也不報。
- duckd 超過 5 秒沒收到就當成服務不在，馬上回 `no_camera`，不等 12 秒；`ready: false` 時馬上回它的 `reason`。
- 拍不到的 `photo-result` 可以不帶 `mock`，duckd 用最近一次 `photo-ready` 的值；**有照片時一定要帶**，沒帶就當成不合格，Nous 收到 `internal`。

## 7. 各線的回覆

1. **A 線**（2026-12-26，整合線轉達）：§6 可行，贊成一框一張。上面的原因、時限、`cause` 與頭停穩都照 A 線的結論寫。「一段對話最多 20 張」與「對話超過 10 分鐘不拍」是 A 線訂的，不是使用者的決定。2026-12-28：張數改成設定頁可調（預設 20），10 分鐘那一條拿掉了。
2. **B 線**（2026-12-26，整合線轉達）：新的訊息類型可行，同意 A 線的原因、`cause` 與時限。§3 的表與 §4 的對照照 B 線的意見寫。Nous 的工具總時限是 35 秒，含看圖 10 秒。
